"""Tests for Autonomous Swarm Coordinator, Two-Tier Verifier Gate, and Human Controls."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal

import pytest

from rika.adapters import StreamEvent, TurnResult, append_stream_event
from rika.adapters.base import utc_now_iso
from rika.blackboard import atomic_write_text, get_staging_root, init_blackboard
from rika.config import RikaConfig, load_config, save_config
from rika.db import Database
from rika.proc import get_process_create_time
from rika.swarm import (
    SwarmError,
    SwarmRunSummary,
    cancel_swarm,
    clean_swarm,
    edit_swarm_task,
    execute_swarm_coordinator,
    inject_swarm_task,
    override_swarm_task,
    pause_swarm,
    prepare_swarm_resume,
    prepare_swarm_start,
    resume_swarm,
    start_swarm,
    update_swarm_config,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return proc.stdout


def _init_swarm_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))

    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Rika Test")
    _git(repo, "config", "user.email", "rika-test@example.com")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "base.py").write_text("BASE = 1\n", encoding="utf-8")
    _git(repo, "add", "src/base.py")
    _git(repo, "commit", "-m", "initial commit")

    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "add gitignore")
    return repo


def _update_toml(repo: Path, mutator: Any) -> RikaConfig:
    rika_dir = repo / ".rika"
    cfg = load_config(rika_dir)
    mutator(cfg)
    save_config(rika_dir, cfg)
    return cfg


def _write_turn_artifact(staging_dir: Path, agent_name: str, content: str) -> str:
    staging_dir.mkdir(parents=True, exist_ok=True)
    out = staging_dir / f"{agent_name}_turn.md"
    atomic_write_text(out, content)
    return str(out)


def test_swarm_global_cli_semaphore_and_429_worker_verifier_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)

    def _cfg_mut(cfg: RikaConfig) -> None:
        cfg.swarm.orchestrator_agent = "agy"
        cfg.swarm.verifier_agent = "codex"
        cfg.swarm.max_concurrent_per_cli = 1
        cfg.swarm.max_total_workers = 3
        cfg.room.default_cooldown_sec = 300

    _update_toml(repo, _cfg_mut)

    active_per_cli: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    max_per_cli: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    call_log: list[dict[str, Any]] = []
    emitted_events: list[StreamEvent] = []
    orch_cycles = 0
    worker_calls_for_t1 = 0
    verifier_calls_for_t1 = 0
    verifier_calls_for_t2 = 0

    class _ScriptedAdapter:
        def __init__(self, agent_name: str, omit_task_role_sig: bool = False) -> None:
            self.agent_name = agent_name
            self._omit_sig = omit_task_role_sig

        async def check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> Any:
            raise NotImplementedError

        async def discover_models(self) -> Any:
            raise NotImplementedError

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_cycles, worker_calls_for_t1, verifier_calls_for_t1, verifier_calls_for_t2
            del prompt, session_id, timeout_sec, env, on_spawn
            active_per_cli[self.agent_name] += 1
            max_per_cli[self.agent_name] = max(
                max_per_cli[self.agent_name], active_per_cli[self.agent_name]
            )
            assert active_per_cli[self.agent_name] <= 1, (
                f"Global semaphore breached for {self.agent_name}!"
            )
            call_log.append(
                {"agent": self.agent_name, "mode": mode, "role": role, "task_id": task_id}
            )
            try:
                eff_task_id = task_id
                if eff_task_id is None and cwd.name.startswith("t") and "_a" in cwd.name:
                    head_part = cwd.name[1:].split("_a", 1)[0]
                    if head_part.isdigit():
                        eff_task_id = int(head_part)
                eff_role = role
                if eff_role is None:
                    if mode == "READ_ONLY" and cwd.name == "integration":
                        eff_role = "orchestrator"
                    elif mode == "WORKTREE_WRITE":
                        eff_role = "worker"
                    else:
                        eff_role = "verifier"

                ev = StreamEvent(
                    agent_name=self.agent_name,
                    kind="status",
                    text=f"{eff_role} turn",
                    timestamp=utc_now_iso(),
                    activity="thinking" if mode == "READ_ONLY" else "coding",
                    task_id=None if self._omit_sig else eff_task_id,
                    role=None if self._omit_sig else eff_role,
                )
                append_stream_event(stream_log_path, ev, on_event=on_event)
                await asyncio.sleep(0.03)

                if eff_role == "orchestrator":
                    if orch_cycles == 0:
                        orch_cycles += 1
                        plan_json = {
                            "action": "PLAN",
                            "summary": "Two parallel tasks",
                            "tasks": [
                                {
                                    "key": "t1",
                                    "title": "Add mod_a",
                                    "allowed_paths": ["src/a.py"],
                                    "preferred_agent": "codex",
                                },
                                {
                                    "key": "t2",
                                    "title": "Add mod_b",
                                    "allowed_paths": ["src/b.py"],
                                    "preferred_agent": "agy",
                                },
                            ],
                        }
                    else:
                        orch_cycles += 1
                        plan_json = {"action": "FINISH", "summary": "Both merged"}
                    art = _write_turn_artifact(
                        staging_dir,
                        self.agent_name,
                        f"```rika-swarm-plan\n{json.dumps(plan_json)}\n```\n",
                    )
                    return TurnResult(
                        status="OK",
                        cli_session_id=f"orch-sess-{orch_cycles}",
                        artifact_path=art,
                        exit_code=0,
                        stderr_snippet="",
                        cooldown_sec=None,
                        duration_ms=20,
                    )

                if eff_role == "worker":
                    # T1: first worker hits 429; second healthy worker succeeds immediately!
                    if eff_task_id == 1 and self.agent_name == "codex" and worker_calls_for_t1 == 0:
                        worker_calls_for_t1 += 1
                        return TurnResult(
                            status="RATE_LIMITED",
                            cli_session_id=None,
                            artifact_path=None,
                            exit_code=1,
                            stderr_snippet="429 Too Many Requests",
                            cooldown_sec=1,
                            duration_ms=10,
                        )
                    target = "src/a.py" if eff_task_id == 1 else "src/b.py"
                    (cwd / target).write_text(f"VAL = '{self.agent_name}'\n", encoding="utf-8")
                    return TurnResult(
                        status="OK",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=0,
                        stderr_snippet="",
                        cooldown_sec=None,
                        duration_ms=15,
                    )

                # Tier 2 Verifier (`mode == "READ_ONLY"` and `role == "verifier"`)
                if eff_task_id == 1:
                    verifier_calls_for_t1 += 1
                    # First verifier (claude or codex) returns malformed JSON twice (1 parse retry), then fails over in-place!
                    if verifier_calls_for_t1 <= 2:
                        # On 1st call also test cleanliness drift reset!
                        if verifier_calls_for_t1 == 1:
                            (cwd / "dirty_verifier_file.txt").write_text("oops", encoding="utf-8")
                        art = _write_turn_artifact(staging_dir, self.agent_name, "not valid json")
                        return TurnResult(
                            status="OK",
                            cli_session_id=None,
                            artifact_path=art,
                            exit_code=0,
                            stderr_snippet="",
                            cooldown_sec=None,
                            duration_ms=10,
                        )
                    art = _write_turn_artifact(
                        staging_dir,
                        self.agent_name,
                        '```rika-verdict\n{"verdict": "FINISHED", "summary": "Verified T1"}\n```',
                    )
                    return TurnResult(
                        status="OK",
                        cli_session_id=None,
                        artifact_path=art,
                        exit_code=0,
                        stderr_snippet="",
                        cooldown_sec=None,
                        duration_ms=15,
                    )

                # Task 2 verifier: first peer hits TIMEOUT/ERROR, fails over in-place to other peer!
                verifier_calls_for_t2 += 1
                if verifier_calls_for_t2 == 1:
                    return TurnResult(
                        status="TIMEOUT",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=None,
                        stderr_snippet="Timed out",
                        cooldown_sec=None,
                        duration_ms=50,
                    )
                if verifier_calls_for_t2 == 2:
                    # Also simulate concurrent SWARM_BOARD.md update in repo_root during Tier 2:
                    # Must NOT false-fail Tier 2 cleanliness (repo_root uses include_rika=False)!
                    atomic_write_text(repo / ".rika" / "SWARM_BOARD.md", "# Concurrent Board Update\n")
                    art = _write_turn_artifact(
                        staging_dir,
                        self.agent_name,
                        '```rika-verdict\n{"verdict": "FINISHED", "summary": "Verified T2"}\n```',
                    )
                    return TurnResult(
                        status="OK",
                        cli_session_id=None,
                        artifact_path=art,
                        exit_code=0,
                        stderr_snippet="",
                        cooldown_sec=None,
                        duration_ms=15,
                    )
                raise AssertionError("Unexpected verifier call")
            finally:
                active_per_cli[self.agent_name] -= 1

    # Also define a legacy-signature adapter without task_id/role kwargs for backfill check on agy!
    class _LegacySigAdapter:
        def __init__(self, inner: _ScriptedAdapter) -> None:
            self._inner = inner

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
        ) -> TurnResult:
            return await self._inner.run_turn(
                prompt=prompt,
                cwd=cwd,
                staging_dir=staging_dir,
                stream_log_path=stream_log_path,
                mode=mode,
                session_id=session_id,
                timeout_sec=timeout_sec,
                env=env,
                on_event=on_event,
                on_spawn=on_spawn,
                task_id=None,
                role=None,
            )

    def _fake_prepare_adapters(cfg: RikaConfig, ready: list[str], **kwargs: Any) -> dict[str, tuple[Any, str]]:
        out: dict[str, tuple[Any, str]] = {}
        for name in ready:
            if name == "agy":
                out[name] = (_LegacySigAdapter(_ScriptedAdapter(name, omit_task_role_sig=True)), name)
            else:
                out[name] = (_ScriptedAdapter(name), name)
        return out

    monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", _fake_prepare_adapters)

    summary = start_swarm(repo, goal="Implement mod_a and mod_b", on_event=emitted_events.append)
    assert isinstance(summary, SwarmRunSummary)
    assert summary.status == "COMPLETED"
    assert summary.finished_tasks == 2
    assert summary.unfinished_tasks == 0
    assert max(max_per_cli.values()) <= 1

    db = Database(repo / ".rika" / "state.sqlite")
    tasks = {t["task_key"]: t for t in db.list_swarm_tasks(summary.run_id)}
    assert tasks["t1"]["rate_limit_count"] == 1
    assert tasks["t1"]["retry_count"] == 0  # 429 NEVER burns retry_count!
    assert tasks["t1"]["cross_cli_verified"] == 1
    assert tasks["t2"]["cross_cli_verified"] == 1
    attempts_t1 = db.list_swarm_task_attempts(summary.run_id, tasks["t1"]["id"])
    assert any(a["outcome"] == "RATE_LIMITED" for a in attempts_t1)
    assert any(a["tier1_status"] == "NONE_CONFIGURED" for a in attempts_t1)

    # Verify StreamEvent task_id & role backfill + expected NDJSON filenames
    assert any(e.role == "orchestrator" for e in emitted_events)
    assert any(e.role == "worker" and e.task_id in (1, 2) for e in emitted_events)
    assert any(e.role == "verifier" and e.task_id in (1, 2) for e in emitted_events)
    streams_dir = get_staging_root(repo) / "streams"
    ndjson_names = {p.name for p in streams_dir.glob("swarm_*.ndjson")}
    assert any(n.startswith(f"swarm_{summary.run_id}_c0_orch_") for n in ndjson_names)
    assert any(f"_t{tasks['t1']['id']}_a" in n and "_worker_" in n for n in ndjson_names)

    # Board shows NONE_CONFIGURED explicitly
    board_text = (repo / ".rika" / "SWARM_BOARD.md").read_text(encoding="utf-8")
    assert "NONE_CONFIGURED" in board_text

    # Now test single-CLI SELF_VERIFIED badge on a fresh repo
    clean_swarm(repo)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.agents["codex"], "enabled", False),
            setattr(c.agents["claude"], "enabled", False),
        ),
    )
    orch_cycles = 0

    class _SingleCliAdapter:
        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_cycles
            del prompt, session_id, timeout_sec, env, on_event, on_spawn, stream_log_path
            if role == "orchestrator":
                if orch_cycles == 0:
                    orch_cycles += 1
                    payload = {
                        "action": "PLAN",
                        "summary": "Solo task",
                        "tasks": [{"key": "solo", "title": "Solo", "allowed_paths": ["src/solo.py"]}],
                    }
                else:
                    payload = {"action": "FINISH", "summary": "Solo done"}
                art = _write_turn_artifact(
                    staging_dir, "agy", f"```rika-swarm-plan\n{json.dumps(payload)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="s1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "solo.py").write_text("SOLO = True\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                "agy",
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "Self verified"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {"agy": (_SingleCliAdapter(), "agy")},
    )
    solo_sum = start_swarm(repo, goal="Solo run")
    assert solo_sum.status == "COMPLETED"
    solo_tasks = db.list_swarm_tasks(solo_sum.run_id)
    assert solo_tasks[0]["cross_cli_verified"] == 0
    solo_board = (repo / ".rika" / "SWARM_BOARD.md").read_text(encoding="utf-8")
    assert "SELF_VERIFIED" in solo_board


def test_swarm_redo_bounds_no_progress_and_max_total_llm_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)

    def _cfg_mut(cfg: RikaConfig) -> None:
        cfg.swarm.max_retries_per_task = 2
        cfg.swarm.no_progress_cycle_limit = 2
        cfg.swarm.max_total_llm_turns = 20

    _update_toml(repo, _cfg_mut)

    cycle_idx = 0
    verifier_verdict_mode = "REDO"

    class _RedoLoopAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal cycle_idx
            del prompt, session_id, timeout_sec, env, on_event, on_spawn, stream_log_path
            if role == "orchestrator":
                if cycle_idx == 0:
                    cycle_idx += 1
                    plan = {
                        "action": "PLAN",
                        "summary": "Initial",
                        "tasks": [{"key": "t1", "title": "Task 1", "allowed_paths": ["src/f.py"]}],
                    }
                else:
                    cycle_idx += 1
                    # Re-queue UNFINISHED task without progress -> triggers no_progress_cycle_limit!
                    plan = {
                        "action": "CONTINUE",
                        "summary": "Retry t1",
                        "task_updates": [{"task_key": "t1", "status": "QUEUED", "notes": "Try again"}],
                    }
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "f.py").write_text(f"ATTEMPT = '{time.monotonic_ns()}'\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                f'```rika-verdict\n{{"verdict": "{verifier_verdict_mode}", "summary": "Still broken", "fix_instructions": "Fix it"}}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_RedoLoopAdapter(n), n) for n in ready},
    )

    # Set max_retries_per_task = 1 for faster cycle verification, and cap max_total_llm_turns=7 to hit it OR no_progress=2
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "max_retries_per_task", 2),
            setattr(c.swarm, "no_progress_cycle_limit", 1),
            setattr(c.swarm, "max_total_llm_turns", 50),
        ),
    )
    sum1 = start_swarm(repo, goal="Test REDO bounds and no_progress")
    db = Database(repo / ".rika" / "state.sqlite")
    t1 = db.list_swarm_tasks(sum1.run_id)[0]
    # max_retries_per_task = 2 -> 3 attempts (0 -> 1 -> 2 -> UNFINISHED), then no_progress_cycle_limit=1 interrupts!
    assert sum1.status == "INTERRUPTED"
    assert "no_progress_cycle_limit" in (sum1.stop_reason or "")
    assert t1["status"] == "UNFINISHED"
    assert t1["retry_count"] == 2
    assert len(db.list_swarm_task_attempts(sum1.run_id, t1["id"])) == 3

    # edit_swarm_task MUST NOT reset no_progress_count!
    edit_res = edit_swarm_task(
        repo,
        t1["id"],
        title="Edited Task 1",
        preferred_agent=None,
    )
    assert edit_res["task"]["title"] == "Edited Task 1"
    assert edit_res["task"]["preferred_agent"] is None
    assert db.get_swarm_run(sum1.run_id)["no_progress_count"] == 1

    # Explicit resume resets no_progress_count when halted at limit; now cap max_total_llm_turns!
    _update_toml(repo, lambda c: setattr(c.swarm, "max_total_llm_turns", 8))
    # Run already spent 1 (orch) + 3*(worker+verifier) = 7 turns; resume wakes orch (turn 8), then worker hits turn 8 cap -> INTERRUPTED!
    sum2 = resume_swarm(repo)
    assert sum2.status == "INTERRUPTED"
    assert "max_total_llm_turns" in (sum2.stop_reason or "")
    assert db.get_swarm_run(sum2.run_id)["total_llm_turns"] <= 8


def test_swarm_controls_atomic_exit_fence_and_graceful_vs_immediate_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
        ),
    )

    # 1. Input validation on prepare_swarm_start
    with pytest.raises(SwarmError) as exc_both:
        prepare_swarm_start(repo, goal="Valid", from_brief=True)
    assert exc_both.value.status_code == 400
    with pytest.raises(SwarmError):
        prepare_swarm_start(repo, goal="# Brief\n")
    with pytest.raises(SwarmError):
        prepare_swarm_start(repo, from_brief=True)  # BRIEF.md is still starter

    # 2. --review-plan stops at Cycle 0 (cycle_count == 0) in PAUSED and releases lease;
    #    resume_swarm does NOT re-plan Cycle 0!
    orch_calls = 0

    class _ControlTestAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_calls
            del prompt, session_id, timeout_sec, env, on_event, on_spawn, stream_log_path
            if role == "orchestrator":
                orch_calls += 1
                if orch_calls == 1:
                    plan = {
                        "action": "PLAN",
                        "summary": "Review plan cycle 0",
                        "tasks": [{"key": "t1", "title": "First", "allowed_paths": ["src/t1.py"]}],
                    }
                else:
                    # Wait briefly on FINISH orchestrator call so test can race an INJECT right before exit!
                    await asyncio.sleep(0.30)
                    plan = {"action": "FINISH", "summary": "Done"}
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                await asyncio.sleep(0.12)
                fname = f"src/task_{task_id}.py"
                (cwd / fname).write_text("OK = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "LGTM"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_ControlTestAdapter(n), n) for n in ready},
    )

    review_sum = start_swarm(repo, goal="Review plan test", review_plan=True)
    db = Database(repo / ".rika" / "state.sqlite")
    assert review_sum.status == "PAUSED"
    assert review_sum.cycle_count == 0
    assert not db.is_lease_active()
    assert orch_calls == 1
    t1_row = db.list_swarm_tasks(review_sum.run_id)[0]

    # Edit t1 allowed_paths to match task_1.py + test OVERRIDE rules while PAUSED
    edit_swarm_task(repo, t1_row["id"], allowed_paths=["src/task_1.py"])
    with pytest.raises(SwarmError) as exc_fin:
        override_swarm_task(repo, t1_row["id"], to_status="FINISHED", approve_external=False)
    assert exc_fin.value.status_code == 400

    # Test update_swarm_config works when PAUSED
    updated_sw_cfg = update_swarm_config(repo, max_concurrent_per_cli=1)
    assert updated_sw_cfg["max_concurrent_per_cli"] == 1

    # Resume with wake_event & inject a task right as FINISH orchestrator turn is running (exit-window fence!)
    async def _run_exit_fence_and_pause_tests() -> None:
        run_id, tok, _, woke = prepare_swarm_resume(repo, hold_lease=True)
        assert not woke
        wake = asyncio.Event()
        coord_task = asyncio.create_task(
            execute_swarm_coordinator(repo, run_id, lease_token=tok, wake_event=wake)
        )
        # Wait until t1 finishes and orch_calls reaches 2 (FINISH turn in flight), then INJECT!
        deadline = time.monotonic() + 30.0
        while orch_calls < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert orch_calls == 2
        inj = inject_swarm_task(
            repo,
            title="Late injected task",
            task_key="t-late",
            allowed_paths=["src/task_2.py"],
        )
        assert inj["queued"] is True and inj["status"] == "PENDING"
        wake.set()
        final_sum = await coord_task
        # Exit fence caught PENDING INJECT -> ran t-late -> COMPLETED with 2 finished tasks!
        assert final_sum.status == "COMPLETED"
        assert final_sum.finished_tasks == 2
        assert db.list_pending_swarm_controls(run_id) == []
        assert not db.is_lease_active()

    asyncio.run(_run_exit_fence_and_pause_tests())

    # 3. Graceful PAUSE -> PAUSING -> RESUME, then PAUSE -> PAUSED, then PAUSE_IMMEDIATE (< 2s reap!)
    clean_swarm(repo)

    class _SlowWorkerAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            del prompt, session_id, timeout_sec, env, on_event, stream_log_path
            if role == "orchestrator":
                plan = {
                    "action": "PLAN",
                    "summary": "Slow task",
                    "tasks": [{"key": "slow1", "title": "Slow", "allowed_paths": ["src/slow.py"]}],
                }
                if db.list_swarm_tasks(db.get_latest_swarm_run()["id"]):
                    plan = {"action": "FINISH", "summary": "Done"}
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                # Spawn a real sleeper subprocess and report via on_spawn so PAUSE_IMMEDIATE reaps it!
                from rika.proc import run_subprocess

                out = await run_subprocess(
                    [sys.executable, "-c", "import time; time.sleep(0.25)"],
                    stdin_text="",
                    cwd=cwd,
                    timeout_sec=10.0,
                    on_spawn=on_spawn,
                )
                (cwd / "src" / "slow.py").write_text(f"DONE = {out.exit_code}\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=250,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_SlowWorkerAdapter(n), n) for n in ready},
    )

    async def _test_pause_resume_and_immediate_pause() -> None:
        run_id, tok, _ = prepare_swarm_start(repo, goal="Pause mechanics", hold_lease=True)
        wake = asyncio.Event()
        coord_task = asyncio.create_task(
            execute_swarm_coordinator(repo, run_id, lease_token=tok, wake_event=wake)
        )
        # Wait until worker task enters RUNNING
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            tasks = db.list_swarm_tasks(run_id)
            if tasks and tasks[0]["status"] == "RUNNING":
                break
            await asyncio.sleep(0.02)
        assert tasks and tasks[0]["status"] == "RUNNING"

        # update_swarm_config must block 409 while RUNNING
        with pytest.raises(SwarmError) as exc_cfg:
            update_swarm_config(repo, max_concurrent_per_cli=2)
        assert exc_cfg.value.status_code == 409

        # Graceful PAUSE -> PAUSING -> RESUME -> PAUSING -> PAUSED
        p_res = pause_swarm(repo, immediate=False)
        assert p_res["status"] == "PAUSING"
        _, _, _, woke = prepare_swarm_resume(repo)
        assert woke is True
        assert db.get_swarm_run(run_id)["status"] == "RUNNING"

        pause_swarm(repo, immediate=False)
        wake.set()
        paused_sum = await coord_task
        assert paused_sum.status == "PAUSED"
        assert paused_sum.finished_tasks == 1
        assert not db.is_lease_active()

        # Now inject a long-running task and test < 2s PAUSE_IMMEDIATE + process reaping + OVERRIDE FINISHED
        inj = inject_swarm_task(repo, title="Long sleep", task_key="long1", allowed_paths=["src/long.py"])
        assert inj["queued"] is False
        long_id = inj["task"]["id"]

        # Test OVERRIDE on queued/idle task
        override_swarm_task(repo, long_id, to_status="UNFINISHED", reason="Test override")
        assert db.get_swarm_task(long_id)["status"] == "UNFINISHED"
        override_swarm_task(repo, long_id, to_status="QUEUED", reason="Back to queue")
        assert db.get_swarm_task(long_id)["status"] == "QUEUED"

        # Override FINISHED rejection check on already FINISHED task
        t_finished = db.list_swarm_tasks(run_id)[0]
        with pytest.raises(SwarmError) as exc_ov:
            override_swarm_task(repo, t_finished["id"], to_status="QUEUED")
        assert exc_ov.value.status_code == 409

        # Also test OVERRIDE -> FINISHED with approve_external=True records MANUAL & keeps merged_commit=None
        override_swarm_task(
            repo, long_id, to_status="FINISHED", reason="Verified externally", approve_external=True
        )
        ov_row = db.get_swarm_task(long_id)
        assert ov_row["status"] == "FINISHED"
        assert ov_row["merged_commit"] is None
        assert ov_row["cross_cli_verified"] == 0
        assert "[MANUAL: Verified externally]" in (ov_row["last_feedback"] or "")

        # Now inject another task that sleeps 30s and test < 2s PAUSE_IMMEDIATE!
        inj2 = inject_swarm_task(repo, title="Very long", task_key="vlong", allowed_paths=["src/vlong.py"])
        vlong_id = inj2["task"]["id"]

        class _VeryLongAdapter(_SlowWorkerAdapter):
            async def run_turn(self, *args: Any, **kwargs: Any) -> TurnResult:
                mode = kwargs.get("mode")
                cwd = kwargs.get("cwd")
                on_spawn = kwargs.get("on_spawn")
                if mode == "WORKTREE_WRITE":
                    from rika.proc import run_subprocess

                    await run_subprocess(
                        [sys.executable, "-c", "import time; time.sleep(30)"],
                        stdin_text="",
                        cwd=cwd,
                        timeout_sec=35.0,
                        on_spawn=on_spawn,
                    )
                    return TurnResult(
                        status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                        stderr_snippet="", cooldown_sec=None, duration_ms=0,
                    )
                return await super().run_turn(*args, **kwargs)

        monkeypatch.setattr(
            swarm_mod.worktrees,
            "prepare_ready_adapters",
            lambda cfg, ready, **kw: {n: (_VeryLongAdapter(n), n) for n in ready},
        )

        run_id2, tok2, _, woke2 = prepare_swarm_resume(repo, hold_lease=True)
        assert not woke2 and run_id2 == run_id
        wake2 = asyncio.Event()
        coord2 = asyncio.create_task(
            execute_swarm_coordinator(repo, run_id2, lease_token=tok2, wake_event=wake2)
        )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            t_cur = db.get_swarm_task(vlong_id)
            if t_cur and t_cur["status"] == "RUNNING" and db.list_active_processes():
                break
            await asyncio.sleep(0.02)
        assert db.get_swarm_task(vlong_id)["status"] == "RUNNING"

        t0 = time.monotonic()
        pause_swarm(repo, immediate=True)
        wake2.set()
        imm_sum = await coord2
        elapsed = time.monotonic() - t0
        assert elapsed < 4.5
        assert imm_sum.status == "INTERRUPTED"
        assert db.get_swarm_task(vlong_id)["status"] == "INTERRUPTED"
        assert db.list_active_processes() == []
        assert not db.is_lease_active()

        # Simulate crash: force run & task into RUNNING without a live lease,
        # then verify control entry guard runs reconcile_startup_recovery BEFORE inspecting status!
        with db._write_tx() as conn:
            conn.execute("UPDATE swarm_runs SET status = 'RUNNING' WHERE id = ?", (run_id2,))
            conn.execute("UPDATE swarm_tasks SET status = 'RUNNING' WHERE id = ?", (vlong_id,))
        cancel_res = cancel_swarm(repo)
        assert cancel_res["status"] == "CANCELLED"
        assert cancel_res["queued"] is False
        assert db.get_swarm_task(vlong_id)["status"] == "CANCELLED"
        assert db.get_swarm_task(t_finished["id"])["status"] == "FINISHED"

    asyncio.run(_test_pause_resume_and_immediate_pause())


def test_swarm_blocked_multihop_dag_and_pre_attempt_failure_do_not_spin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "max_retries_per_task", 0),
            setattr(c.swarm, "no_progress_cycle_limit", 5),
        ),
    )

    # 1. Multi-hop blocked DAG: t0 -> t1 -> t2 where t0 ends UNFINISHED.
    orch_calls = 0

    class _BlockedDagAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_calls
            del prompt, cwd, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                orch_calls += 1
                if orch_calls == 1:
                    plan: dict[str, Any] = {
                        "action": "PLAN",
                        "summary": "Three-hop chain",
                        "tasks": [
                            {"key": "t0", "title": "Root", "allowed_paths": ["src/t0.py"]},
                            {
                                "key": "t1",
                                "title": "Hop 1",
                                "allowed_paths": ["src/t1.py"],
                                "depends_on": ["t0"],
                            },
                            {
                                "key": "t2",
                                "title": "Hop 2",
                                "allowed_paths": ["src/t2.py"],
                                "depends_on": ["t1"],
                            },
                        ],
                    }
                else:
                    plan = {
                        "action": "FINISH",
                        "summary": "Cancel blocked chain cleanly",
                        "task_updates": [
                            {"key": "t0", "status": "CANCELLED", "notes": "Root failed"},
                            {"key": "t1", "status": "CANCELLED", "notes": "Upstream blocked"},
                            {"key": "t2", "status": "CANCELLED", "notes": "Upstream blocked"},
                        ],
                    }
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                return TurnResult(
                    status="ERROR", cli_session_id=None, artifact_path=None, exit_code=1,
                    stderr_snippet="Worker failure on t0", cooldown_sec=None, duration_ms=5,
                )
            raise AssertionError("Verifier should not run when worker errored")

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_BlockedDagAdapter(n), n) for n in ready},
    )

    dag_sum = start_swarm(repo, goal="Blocked multi-hop DAG")
    assert dag_sum.status == "COMPLETED"
    assert orch_calls == 2
    db = Database(repo / ".rika" / "state.sqlite")
    dag_tasks = {t["task_key"]: t for t in db.list_swarm_tasks(dag_sum.run_id)}
    assert dag_tasks["t0"]["status"] == "CANCELLED"
    assert dag_tasks["t1"]["status"] == "CANCELLED"
    assert dag_tasks["t2"]["status"] == "CANCELLED"

    # 2. Pre-attempt setup exception (`attempt_id is None`) transitions task out of RUNNING cleanly.
    clean_swarm(repo)
    _update_toml(repo, lambda c: setattr(c.swarm, "max_retries_per_task", 1))
    pre_orch_calls = 0

    class _PreAttemptAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal pre_orch_calls
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                pre_orch_calls += 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Single task",
                        "tasks": [{"key": "tp", "title": "Pre-fail task", "allowed_paths": ["src/tp.py"]}],
                    }
                    if pre_orch_calls == 1
                    else {"action": "FINISH", "summary": "Done after recovery"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "tp.py").write_text("TP = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_PreAttemptAdapter(n), n) for n in ready},
    )

    orig_run_git_async = swarm_mod.worktrees.run_git_async
    worker_add_calls = 0

    async def _fail_first_worker_worktree_add(cwd: Path, args: list[str], **kwargs: Any) -> Any:
        nonlocal worker_add_calls
        if (
            len(args) >= 5
            and args[:3] == ["worktree", "add", "-b"]
            and "/t" in args[3]
            and args[3].endswith("_a1")
            and worker_add_calls == 0
        ):
            worker_add_calls += 1
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=1, stdout="", stderr="simulated worktree add failure"
            )
        return await orig_run_git_async(cwd, args, **kwargs)

    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _fail_first_worker_worktree_add)
    pre_sum = start_swarm(repo, goal="Pre-attempt worktree failure requeue test")
    assert pre_sum.status == "COMPLETED"
    assert pre_sum.finished_tasks == 1
    assert worker_add_calls == 1
    tp_row = db.list_swarm_tasks(pre_sum.run_id)[0]
    assert tp_row["status"] == "FINISHED"
    assert tp_row["retry_count"] == 1
    tp_atts = db.list_swarm_task_attempts(pre_sum.run_id, tp_row["id"])
    assert len(tp_atts) == 2
    assert tp_atts[0]["outcome"] == "ERROR"
    assert tp_atts[0]["worktree_path"] is None
    assert "Pre-attempt worker setup failed" in (tp_atts[0]["error_detail"] or "")
    assert tp_atts[1]["outcome"] == "OK"
    assert tp_atts[1]["error_detail"] is None

    # Also verify pre-attempt failure at retry cap transitions directly to UNFINISHED without spinning!
    clean_swarm(repo)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "max_retries_per_task", 0),
            setattr(c.swarm, "no_progress_cycle_limit", 1),
        ),
    )
    pre_orch_calls = 0

    async def _always_fail_worker_worktree_add(cwd: Path, args: list[str], **kwargs: Any) -> Any:
        if len(args) >= 5 and args[:3] == ["worktree", "add", "-b"] and "/t" in args[3]:
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=1, stdout="", stderr="permanent worktree add failure"
            )
        return await orig_run_git_async(cwd, args, **kwargs)

    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _always_fail_worker_worktree_add)
    pre_unfin = start_swarm(repo, goal="Pre-attempt worktree failure terminal test")
    assert pre_unfin.status == "INTERRUPTED"
    assert "no_progress_cycle_limit" in (pre_unfin.stop_reason or "")
    tp_unfin = db.list_swarm_tasks(pre_unfin.run_id)[0]
    assert tp_unfin["status"] == "UNFINISHED"
    assert "Pre-attempt worker setup failed" in (tp_unfin["last_feedback"] or "")
    tp_unfin_atts = db.list_swarm_task_attempts(pre_unfin.run_id, tp_unfin["id"])
    assert len(tp_unfin_atts) == 1
    assert tp_unfin_atts[0]["outcome"] == "ERROR"
    assert tp_unfin_atts[0]["worktree_path"] is None
    assert "Pre-attempt worker setup failed" in (tp_unfin_atts[0]["error_detail"] or "")
    assert not db.is_lease_active()
    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", orig_run_git_async)


def test_swarm_pause_immediate_and_cancel_interrupt_inflight_orchestrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)

    class _SlowOrchAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            del prompt, staging_dir, stream_log_path, session_id, timeout_sec, env, on_event, task_id
            if role == "orchestrator":
                from rika.proc import run_subprocess

                await run_subprocess(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    stdin_text="",
                    cwd=cwd,
                    timeout_sec=35.0,
                    on_spawn=on_spawn,
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=0,
                )
            raise AssertionError(f"Unexpected non-orchestrator call: {role} / {mode}")

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_SlowOrchAdapter(n), n) for n in ready},
    )

    db = Database(repo / ".rika" / "state.sqlite")

    async def _run_orch_interrupts() -> None:
        # 1. PAUSE_IMMEDIATE interrupts & reaps in-flight Orchestrator turn in < 2.0s
        run_id, tok, _ = prepare_swarm_start(
            repo, goal="Interrupt slow orchestrator", hold_lease=True
        )
        wake1 = asyncio.Event()
        coord1 = asyncio.create_task(
            execute_swarm_coordinator(repo, run_id, lease_token=tok, wake_event=wake1)
        )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not db.list_active_processes():
            await asyncio.sleep(0.02)
        assert db.list_active_processes(), "Expected active orchestrator subprocess"

        t0 = time.monotonic()
        pause_swarm(repo, immediate=True)
        wake1.set()
        imm_sum = await coord1
        assert time.monotonic() - t0 < 4.5
        assert imm_sum.status == "INTERRUPTED"
        assert db.list_active_processes() == []
        assert not db.is_lease_active()

        # 2. CANCEL interrupts & reaps resumed in-flight Orchestrator turn in < 2.0s
        run_id2, tok2, _, woke2 = prepare_swarm_resume(repo, hold_lease=True)
        assert not woke2 and run_id2 == run_id
        wake2 = asyncio.Event()
        coord2 = asyncio.create_task(
            execute_swarm_coordinator(repo, run_id2, lease_token=tok2, wake_event=wake2)
        )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not db.list_active_processes():
            await asyncio.sleep(0.02)
        assert db.list_active_processes(), "Expected active resumed orchestrator subprocess"

        t1 = time.monotonic()
        cancel_swarm(repo)
        wake2.set()
        can_sum = await coord2
        assert time.monotonic() - t1 < 4.5
        assert can_sum.status == "CANCELLED"
        assert db.list_active_processes() == []
        assert not db.is_lease_active()

    asyncio.run(_run_orch_interrupts())


def test_swarm_crash_cancel_start_rollback_and_pausing_resume_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.db import LeaseError
    from rika.proc import get_process_create_time

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Critical 1b: prepare_swarm_start marks newly inserted run FAILED + rolls back worktree on board failure
    orig_write_board = swarm_mod._write_swarm_board

    def _fail_board(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("disk full during board write")

    monkeypatch.setattr(swarm_mod, "_write_swarm_board", _fail_board)
    with pytest.raises(RuntimeError, match="disk full"):
        prepare_swarm_start(repo, goal="Fail board write")
    monkeypatch.setattr(swarm_mod, "_write_swarm_board", orig_write_board)

    failed_run = db.get_latest_swarm_run()
    assert failed_run is not None
    assert failed_run["status"] == "FAILED"
    assert "disk full" in (failed_run["stop_reason"] or "")
    assert not Path(failed_run["integration_worktree"]).exists()
    assert not db.is_lease_active()

    # Subsequent prepare_swarm_start must NOT be blocked by the rolled-back FAILED row!
    run_id, tok, _ = prepare_swarm_start(repo, goal="Recover after start rollback", hold_lease=True)
    assert tok is not None

    # 2) Critical 1a: execute_swarm_coordinator crash marks RUNNING -> INTERRUPTED, active task/attempt -> INTERRUPTED
    class _CrashDuringWorkerAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            del prompt, cwd, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                plan = {
                    "action": "PLAN",
                    "summary": "One task",
                    "tasks": [{"key": "tc", "title": "Crash task", "allowed_paths": ["src/tc.py"]}],
                }
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            raise RuntimeError("unexpected adapter explosion sk-crash1234")

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_CrashDuringWorkerAdapter(n), n) for n in ready},
    )

    orig_wait = swarm_mod._SwarmRuntime._wait_for_active_or_control

    async def _boom_in_runtime(self: Any) -> None:
        await orig_wait(self)
        raise RuntimeError("coordinator runtime boom sk-boom9999")

    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_wait_for_active_or_control", _boom_in_runtime)
    with pytest.raises(RuntimeError, match="coordinator runtime boom"):
        asyncio.run(execute_swarm_coordinator(repo, run_id, lease_token=tok))
    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_wait_for_active_or_control", orig_wait)

    crashed_row = db.get_swarm_run(run_id)
    assert crashed_row is not None
    assert crashed_row["status"] == "INTERRUPTED"
    assert "coordinator runtime boom" in (crashed_row["stop_reason"] or "")
    assert "sk-boom9999" not in (crashed_row["stop_reason"] or "")
    assert not db.is_lease_active()
    board_txt = (repo / ".rika" / "SWARM_BOARD.md").read_text(encoding="utf-8")
    assert "INTERRUPTED" in board_txt

    # 3) Critical 1a (cancellation + lost-lease fallback): external coord_task.cancel() recovers cleanly
    class _HangWorkerAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            del prompt, staging_dir, stream_log_path, session_id, timeout_sec, env, on_event, role, task_id
            from rika.proc import run_subprocess

            await run_subprocess(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdin_text="",
                cwd=cwd,
                timeout_sec=35.0,
                on_spawn=on_spawn,
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_HangWorkerAdapter(n), n) for n in ready},
    )

    async def _cancel_coordinator_test() -> None:
        rid2, tok2, _, _ = prepare_swarm_resume(repo, hold_lease=True)
        assert tok2 is not None
        coord_task = asyncio.create_task(execute_swarm_coordinator(repo, rid2, lease_token=tok2))
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and not db.list_active_processes():
            await asyncio.sleep(0.02)
        assert db.list_active_processes()
        # Also drop lease prematurely to exercise non-leased fallback path during cancellation!
        db.release_lease(tok2)
        coord_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await coord_task
        r2 = db.get_swarm_run(rid2)
        assert r2 is not None and r2["status"] == "INTERRUPTED"
        assert "cancelled" in (r2["stop_reason"] or "").lower()
        t2 = db.list_swarm_tasks(rid2)[0]
        assert t2["status"] == "INTERRUPTED"
        atts2 = db.list_swarm_task_attempts(rid2, t2["id"])
        assert len(atts2) >= 1
        assert atts2[-1]["outcome"] == "INTERRUPTED"
        assert all(a["outcome"] != "RUNNING" for a in atts2)
        assert db.list_active_processes() == []
        assert not db.is_lease_active()

    asyncio.run(_cancel_coordinator_test())

    # 4) Important 2: prepare_swarm_resume PAUSING -> PAUSED race (ValueError & LeaseError)
    tok_p = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(run_id, status="PAUSING", lease_token=tok_p)
    db.release_lease(tok_p)

    orig_submit = Database.submit_swarm_control
    race_mode = "value_err"

    def _racy_submit(self_db: Database, r_id: str, command: str, **kwargs: Any) -> Any:
        if command == "RESUME":
            t_tmp = self_db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
            self_db.update_swarm_run(r_id, status="PAUSED", stop_reason="Drained", lease_token=t_tmp)
            if race_mode == "value_err":
                self_db.release_lease(t_tmp)
                raise ValueError("Use resume_swarm when coordinator is paused/interrupted")
            self_db.release_lease(t_tmp)
            raise LeaseError("Swarm run is shutting down to PAUSED; retry once idle")
        return orig_submit(self_db, r_id, command, **kwargs)

    monkeypatch.setattr(Database, "submit_swarm_control", _racy_submit)

    res_id, res_tok, res_row, woke = prepare_swarm_resume(repo, hold_lease=True)
    assert res_id == run_id and res_tok is not None and woke is False
    assert res_row["status"] == "RUNNING"
    db.release_lease(res_tok)

    tok_p2 = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(run_id, status="PAUSING", lease_token=tok_p2)
    db.release_lease(tok_p2)
    race_mode = "lease_err"
    res_id2, res_tok2, res_row2, woke2 = prepare_swarm_resume(repo, hold_lease=True)
    assert res_id2 == run_id and res_tok2 is not None and woke2 is False
    assert res_row2["status"] == "RUNNING"
    db.release_lease(res_tok2)


def test_swarm_sleep_interruptibly_heartbeat_abort_during_tier2_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.db import LeaseError

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
            setattr(c.agents["claude"], "enabled", False),
            setattr(c.swarm, "max_cooldown_wait_sec", 10),
        ),
    )

    orch_calls = 0
    tier2_sleeping = asyncio.Event()

    class _Tier2CooldownAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_calls
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                orch_calls += 1
                plan = {
                    "action": "PLAN",
                    "summary": "One task",
                    "tasks": [{"key": "t1", "title": "Task", "allowed_paths": ["src/t1.py"], "preferred_agent": "agy"}],
                }
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "t1.py").write_text("X = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            # Peer verifier (codex) returns 429 with 3s cooldown so worker enters _sleep_interruptibly!
            return TurnResult(
                status="RATE_LIMITED",
                cli_session_id=None,
                artifact_path=None,
                exit_code=1,
                stderr_snippet="429 cooldown",
                cooldown_sec=3,
                duration_ms=5,
            )

    orig_sleep = swarm_mod._SwarmRuntime._sleep_interruptibly

    async def _wrapped_sleep(self: Any, seconds: float) -> None:
        tier2_sleeping.set()
        await orig_sleep(self, seconds)

    async def _failing_heartbeat(db: Database, lease_token: str, **kwargs: Any) -> None:
        del db, lease_token, kwargs
        await tier2_sleeping.wait()
        await asyncio.sleep(0.05)
        raise LeaseError("simulated heartbeat failure during tier2 sleep")

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_Tier2CooldownAdapter(n), n) for n in ready},
    )
    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_sleep_interruptibly", _wrapped_sleep)
    monkeypatch.setattr(swarm_mod.worktrees, "heartbeat_loop", _failing_heartbeat)

    run_id, tok, _ = prepare_swarm_start(repo, goal="Tier 2 heartbeat abort", hold_lease=True)
    with pytest.raises(SwarmError, match="Domain lease lost during swarm execution") as exc_info:
        asyncio.run(execute_swarm_coordinator(repo, run_id, lease_token=tok))
    assert not isinstance(exc_info.value, RuntimeError) or "cannot await" not in str(exc_info.value).lower()

    db = Database(repo / ".rika" / "state.sqlite")
    row = db.get_swarm_run(run_id)
    assert row is not None and row["status"] == "INTERRUPTED"
    t1 = db.list_swarm_tasks(run_id)[0]
    assert t1["status"] == "INTERRUPTED"
    assert not db.is_lease_active()


def test_swarm_pause_in_finish_exit_window_and_post_semaphore_turn_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.adapters.base import utc_now_iso

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
            setattr(c.agents["claude"], "enabled", False),
            setattr(c.swarm, "max_cooldown_wait_sec", 0),
        ),
    )
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Important 3: DB guard + _run_orchestrator_cycle PAUSE arriving right in FINISH window
    run_id, tok, _ = prepare_swarm_start(repo, goal="Pause vs FINISH race", hold_lease=True)
    db.release_lease(tok)

    orch_turns = 0

    class _FinishRaceAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_turns
            del prompt, cwd, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id, mode
            assert role == "orchestrator"
            orch_turns += 1
            plan = {"action": "FINISH", "summary": "All done"}
            art = _write_turn_artifact(
                staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_FinishRaceAdapter(n), n) for n in ready},
    )

    orig_list_pending = Database.list_pending_swarm_controls
    injected_pause = False

    def _race_list_pending(self_db: Database, r_id: str) -> list[dict[str, Any]]:
        nonlocal injected_pause
        res = orig_list_pending(self_db, r_id)
        # Trigger PAUSE right after Cycle 0 FINISH turn sees empty initial pending_controls!
        if orch_turns == 1 and not injected_pause:
            injected_pause = True
            self_db.submit_swarm_control(r_id, "PAUSE")
            return []
        return res

    monkeypatch.setattr(Database, "list_pending_swarm_controls", _race_list_pending)
    tok_f = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(run_id, status="RUNNING", lease_token=tok_f)
    summary_pause = asyncio.run(execute_swarm_coordinator(repo, run_id, lease_token=tok_f))
    monkeypatch.setattr(Database, "list_pending_swarm_controls", orig_list_pending)

    assert summary_pause.status == "PAUSED"
    assert db.get_swarm_run(run_id)["status"] == "PAUSED"
    assert db.list_pending_swarm_controls(run_id) == []

    # Direct DB finalize check: PAUSING blocks COMPLETED even with zero PENDING controls!
    tok_db = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(run_id, status="PAUSING", lease_token=tok_db)
    assert (
        db.finalize_swarm_run_if_no_pending_controls(
            run_id, status="COMPLETED", stop_reason="done", lease_token=tok_db
        )
        is False
    )
    assert db.get_swarm_run(run_id)["status"] == "PAUSING"
    db.update_swarm_run(run_id, status="PAUSED", lease_token=tok_db)
    db.release_lease(tok_db)
    clean_swarm(repo)

    # 2) Important 4: _reserve_llm_turn does NOT charge max_total_llm_turns when post-semaphore cooldown skips turn
    _update_toml(
        repo,
        lambda c: (
            setattr(c.agents["claude"], "enabled", True),
            setattr(c.swarm, "max_total_llm_turns", 4),
        ),
    )
    orch2_turns = 0
    cooldown_injected = False

    class _TurnBudgetAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch2_turns
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                orch2_turns += 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Budget test",
                        "tasks": [{"key": "tb", "title": "Budget task", "allowed_paths": ["src/tb.py"], "preferred_agent": "codex"}],
                    }
                    if orch2_turns == 1
                    else {"action": "FINISH", "summary": "Budget OK"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "tb.py").write_text("TB = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_TurnBudgetAdapter(n), n) for n in ready},
    )

    # Simulate agy entering cooldown right after verifier selected agy, before semaphore releases turn
    orig_get_adapter = swarm_mod._SwarmRuntime._get_adapter_tuple

    def _cool_agy_on_verifier(self: Any, agent_name: str) -> Any:
        nonlocal cooldown_injected
        if agent_name == "agy" and orch2_turns == 1 and self.total_llm_turns >= 2 and not cooldown_injected:
            cooldown_injected = True
            from datetime import datetime, timedelta, timezone

            cd = (datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.db.set_agent_health("agy", "RATE_LIMITED", cooldown_until=cd, lease_token=self.lease_token)
        return orig_get_adapter(self, agent_name)

    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_get_adapter_tuple", _cool_agy_on_verifier)
    budget_sum = start_swarm(repo, goal="Cooldown skip must not burn LLM turn budget")
    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_get_adapter_tuple", orig_get_adapter)

    assert cooldown_injected is True
    assert budget_sum.status == "COMPLETED"
    # 4 turns total: cycle 0 orch (1) + worker (2) + failover verifier codex (3) + cycle 1 FINISH orch (4)
    assert db.get_swarm_run(budget_sum.run_id)["total_llm_turns"] == 4


def test_swarm_step_b_debris_slot_parallel_and_safety_minors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    slot_probe_dir = tmp_path / "slot_locks"
    slot_probe_dir.mkdir(parents=True, exist_ok=True)
    tier1_script = tmp_path / "tier1_slot_debris.py"
    tier1_script.write_text(
        f"""
import os, pathlib, sys, time

# Leave untracked Tier 1 debris inside worker_wt!
cache = pathlib.Path(".pytest_cache")
cache.mkdir(exist_ok=True)
(cache / "debris.txt").write_text("tier1 debris", encoding="utf-8")

# Verify slot exclusivity under test_parallel=True across Step B AND drift re-test!
slot = os.environ["RIKA_AGENT_SLOT"]
offset = os.environ["RIKA_PORT_OFFSET"]
assert int(offset) == int(slot) * 100
lock_file = pathlib.Path({repr(str(slot_probe_dir))}) / f"slot_{{slot}}.lock"
try:
    with lock_file.open("x", encoding="utf-8") as fh:
        fh.write(slot)
except FileExistsError:
    print(f"COLLISION on slot {{slot}}", file=sys.stderr)
    sys.exit(2)
try:
    time.sleep(0.08)
finally:
    lock_file.unlink(missing_ok=True)
print(f"slot {{slot}} clean")
""",
        encoding="utf-8",
    )

    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
            setattr(c.swarm, "max_total_workers", 2),
            setattr(c.swarm, "max_concurrent_per_cli", 2),
            setattr(c.bakeoff, "test_parallel", True),
            setattr(c.bakeoff, "test_cmd", [sys.executable, str(tier1_script)]),
        ),
    )

    orch_calls = 0
    t1_merged = asyncio.Event()
    t2_entered_ver = asyncio.Event()

    class _ParallelDriftAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_calls
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn
            if role == "orchestrator":
                orch_calls += 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Three tasks on 2 slots",
                        "tasks": [
                            {"key": "t1", "title": "Fast merge", "allowed_paths": ["src/f1.py"]},
                            {"key": "t2", "title": "Drift retest", "allowed_paths": ["src/f2.py"]},
                            {"key": "t3", "title": "Wait slot", "allowed_paths": ["src/f3.py"]},
                        ],
                    }
                    if orch_calls == 1
                    else {"action": "FINISH", "summary": "All parallel slots clean"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                # Also create an ignored .pytest_cache file during worker turn to test Step B debris!
                (cwd / ".pytest_cache").mkdir(exist_ok=True)
                (cwd / ".pytest_cache" / "worker.txt").write_text("w", encoding="utf-8")
                fname = f"src/f{task_id}.py"
                (cwd / fname).write_text(f"T = {task_id}\n", encoding="utf-8")
                if task_id == 2:
                    await asyncio.sleep(0.02)
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            # Verifier: task 2 waits briefly until task 1 finishes merging so task 2 MUST drift-rebase + re-test!
            if task_id == 2:
                t2_entered_ver.set()
                await asyncio.wait_for(t1_merged.wait(), timeout=5.0)
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    orig_merge = swarm_mod._SwarmRuntime._atomic_merge_under_lock

    async def _track_merge(self: Any, **kwargs: Any) -> bool:
        res = await orig_merge(self, **kwargs)
        if kwargs.get("task_id") == 1 and res:
            t1_merged.set()
        return res

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_ParallelDriftAdapter(n), n) for n in ready},
    )
    monkeypatch.setattr(swarm_mod._SwarmRuntime, "_atomic_merge_under_lock", _track_merge)

    par_sum = start_swarm(repo, goal="Drift debris + slot isolation under test_parallel=True")
    assert par_sum.status == "COMPLETED"
    assert par_sum.finished_tasks == 3
    assert t2_entered_ver.is_set() and t1_merged.is_set()
    db = Database(repo / ".rika" / "state.sqlite")
    t2_id = next(t["id"] for t in db.list_swarm_tasks(par_sum.run_id) if t["task_key"] == "t2")
    t2_atts = db.list_swarm_task_attempts(par_sum.run_id, t2_id)
    assert len(t2_atts) == 1 and t2_atts[0]["outcome"] == "OK"

    # Safety minors:
    # 1) upsert_swarm_tasks handles explicit None priority/description/status cleanly
    tok_m = db.acquire_lease("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        rows = db.upsert_swarm_tasks(
            par_sum.run_id,
            new_tasks=[
                {
                    "task_key": "none-defaults",
                    "title": "None fields",
                    "priority": None,
                    "description": None,
                    "status": None,
                    "allowed_paths": None,
                }
            ],
            updates=[],
            lease_token=tok_m,
        )
        assert rows[0]["priority"] == 100
        assert rows[0]["description"] == ""
        assert rows[0]["status"] == "QUEUED"
    finally:
        db.release_lease(tok_m)

    # 2) clean_swarm deletes staging dirs safely and ignores "not found" branches
    clean_res = clean_swarm(repo)
    assert clean_res.warnings == []

    # 3) _run_task_pipeline deletes orphan worker_branch if create_swarm_attempt fails before attempt_id
    clean_swarm(repo)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.bakeoff, "test_cmd", []),
            setattr(c.swarm, "max_retries_per_task", 1),
        ),
    )
    orch_b_calls = 0

    class _OrphanBranchAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_b_calls
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                orch_b_calls += 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Orphan branch retry",
                        "tasks": [{"key": "tb", "title": "Branch cleanup", "allowed_paths": ["src/tb.py"]}],
                    }
                    if orch_b_calls == 1
                    else {"action": "FINISH", "summary": "Done"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "tb.py").write_text("TB = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    orig_create_attempt = Database.create_swarm_attempt
    failed_once = False

    def _fail_first_create_attempt(self_db: Database, *args: Any, **kwargs: Any) -> int:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RuntimeError("simulated DB failure right after worktree add")
        return orig_create_attempt(self_db, *args, **kwargs)

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_OrphanBranchAdapter(n), n) for n in ready},
    )
    monkeypatch.setattr(Database, "create_swarm_attempt", _fail_first_create_attempt)
    orphan_sum = start_swarm(repo, goal="Orphan worker branch cleanup on attempt insert fail")
    monkeypatch.setattr(Database, "create_swarm_attempt", orig_create_attempt)
    assert failed_once is True
    assert orphan_sum.status == "COMPLETED"
    assert orphan_sum.finished_tasks == 1


def test_abort_teardown_sla_cancel_db_first_and_handoff_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(repo, lambda c: setattr(c.bakeoff, "test_cmd", []))

    # 1) DB-first cancel persists CANCELLED before git recovery fails, and allow_cancelled enables subsequent recovery
    db = Database(repo / ".rika" / "state.sqlite")
    cancel_run_id, _, _ = prepare_swarm_start(repo, goal="Cancel SLA")
    token = db.acquire_lease("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(cancel_run_id, status="PAUSED", lease_token=token)
    db.release_lease(token)

    orig_recover = swarm_mod.reconcile_swarm_git_recovery
    with monkeypatch.context() as mp:
        mp.setattr(swarm_mod, "reconcile_swarm_git_recovery", lambda *a, **kw: (_ for _ in ()).throw(swarm_mod.SwarmError("git glitch")))
        res = cancel_swarm(repo)
        assert res["status"] == "CANCELLED"
        assert db.get_swarm_run(cancel_run_id)["status"] == "CANCELLED"
    tok_c = db.acquire_lease("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        orig_recover(repo, load_config(repo / ".rika"), db, lease_token=tok_c, allow_cancelled=True, fast_teardown=True)
    finally:
        db.release_lease(tok_c)

    # 2) Live coordinator cancellation obeys 0.25s drain + 0.40s deadline cushion and sets skip_git_recovery when exceeded
    async def _run_abort_and_handoff() -> None:
        worker_started = asyncio.Event()
        recovery_flags: list[bool] = []
        orig_abort_recover = swarm_mod._recover_aborted_coordinator_state

        def _spy_abort_recover(*args: Any, **kwargs: Any) -> None:
            recovery_flags.append(bool(kwargs.get("skip_git_recovery", False)))
            return orig_abort_recover(*args, **kwargs)

        class _SlowWorkerAdapter:
            def __init__(self, name: str) -> None:
                self.agent_name = name

            async def run_turn(self, *args: Any, role: Any = None, staging_dir: Any = None, **kwargs: Any) -> TurnResult:
                if role == "orchestrator":
                    art = Path(staging_dir) / "plan.md"
                    art.parent.mkdir(parents=True, exist_ok=True)
                    art.write_text('```rika-swarm-plan\n{"action":"PLAN","summary":"S","tasks":[{"key":"t1","title":"Slow","allowed_paths":["src/s.py"]}]}\n```', encoding="utf-8")
                    return TurnResult(status="OK", cli_session_id=None, artifact_path=str(art), exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
                worker_started.set()
                try:
                    await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.32)
                    raise
                return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

        clean_swarm(repo)
        abort_run_id, _, _ = prepare_swarm_start(repo, goal="Abort SLA")
        with monkeypatch.context() as mp:
            mp.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, ready, **kw: {n: (_SlowWorkerAdapter(n), n) for n in ready})
            mp.setattr(swarm_mod, "_recover_aborted_coordinator_state", _spy_abort_recover)
            coord_task = asyncio.create_task(execute_swarm_coordinator(repo, abort_run_id))
            await asyncio.wait_for(worker_started.wait(), timeout=5.0)
            coord_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await coord_task
            assert db.get_swarm_run(abort_run_id)["status"] == "INTERRUPTED"
            assert recovery_flags and recovery_flags[-1] is True

        # 3) Downstream handoff replay passes bounded handoff_md into dependent worker prompt
        seen_worker_prompts: list[str] = []
        orch_calls = 0

        class _HandoffAdapter:
            def __init__(self, name: str) -> None:
                self.agent_name = name

            async def run_turn(self, prompt: str, cwd: Path, staging_dir: Path, stream_log_path: Path, mode: Literal["READ_ONLY", "WORKTREE_WRITE"], session_id: Any = None, timeout_sec: int = 300, env: Any = None, on_event: Any = None, on_spawn: Any = None, task_id: Any = None, role: Any = None) -> TurnResult:
                nonlocal orch_calls
                if role == "orchestrator":
                    orch_calls += 1
                    payload = {"action": "PLAN", "summary": "DAG", "tasks": [
                        {"key": "t1", "title": "Base", "allowed_paths": ["src/m1.py"]},
                        {"key": "t2", "title": "Dependent", "allowed_paths": ["src/m2.py"], "depends_on": ["t1"]},
                    ]} if orch_calls == 1 else {"action": "FINISH", "summary": "Done"}
                    art = staging_dir / f"r_{orch_calls}.md"
                    art.parent.mkdir(parents=True, exist_ok=True)
                    art.write_text(f"```rika-swarm-plan\n{json.dumps(payload)}\n```", encoding="utf-8")
                    return TurnResult(status="OK", cli_session_id=None, artifact_path=str(art), exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
                if role == "worker":
                    seen_worker_prompts.append(prompt)
                    mod_name = "m1.py" if "(`t1`)" in prompt else "m2.py"
                    (cwd / "src").mkdir(parents=True, exist_ok=True)
                    (cwd / "src" / mod_name).write_text(f"def fn_{mod_name[:-3]}(): return 1\n", encoding="utf-8")
                    return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
                art = staging_dir / f"v_{task_id}.md"
                art.parent.mkdir(parents=True, exist_ok=True)
                art.write_text('```rika-verdict\n{"verdict": "FINISHED", "summary": "Clean"}\n```', encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=str(art), exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

        clean_swarm(repo)
        crashed_run_id, _, _ = prepare_swarm_start(repo, goal="Crashed recovery check")
        swarm_mod._recover_and_open_domain(repo)
        assert db.get_swarm_run(crashed_run_id)["status"] == "INTERRUPTED"

        clean_swarm(repo)
        monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, ready, **kw: {n: (_HandoffAdapter(n), n) for n in ready})
        dag_run_id, _, _ = prepare_swarm_start(repo, goal="Handoff DAG")
        summary = await execute_swarm_coordinator(repo, dag_run_id)
        assert summary.finished_tasks == 2
        assert len(seen_worker_prompts) == 2
        assert 'role="task_handoff"' in seen_worker_prompts[1]
        assert "src/m1.py" in seen_worker_prompts[1]
        assert not (repo / ".rika" / "MEMORY.md").exists()

    asyncio.run(_run_abort_and_handoff())


def test_step_a_step_b_scope_escalation_grace_cycle_and_live_verifier_agent_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_lex.py").write_text("assert False\n", encoding="utf-8")
    _git(repo, "add", "tests/test_lex.py")
    _git(repo, "commit", "-m", "add test_lex")

    # Configure real failing pytest command emitting > 2500 chars before FAILED tests/test_lex.py::test_care
    test_script = tmp_path / "run_check.py"
    test_script.write_text(
        "import sys\nprint('ok ' * 900)\nprint('FAILED tests/test_lex.py::test_care')\nsys.exit(1)\n",
        encoding="utf-8",
    )
    _update_toml(
        repo,
        lambda c: (
            setattr(c.bakeoff, "test_cmd", [sys.executable, str(test_script)]),
            setattr(c.swarm, "max_retries_per_task", 2),
            setattr(c.swarm, "no_progress_cycle_limit", 1),
        ),
    )

    orch_cycle = 0
    saw_grace_used: list[int] = []
    seen_ver_statuses: list[tuple[str, str | None]] = []
    scope_run_id = ""

    class _ScopeAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: Any = None,
            timeout_sec: int = 300,
            env: Any = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: Any = None,
            role: Any = None,
        ) -> TurnResult:
            nonlocal orch_cycle
            staging_dir.mkdir(parents=True, exist_ok=True)
            if role == "orchestrator":
                orch_cycle += 1
                if orch_cycle == 1:
                    payload: dict[str, Any] = {
                        "action": "PLAN",
                        "summary": "Start",
                        "tasks": [{"key": "t1", "title": "Lex", "allowed_paths": ["src/lex.py"]}],
                    }
                elif orch_cycle == 2 and "SCOPE_ESCALATION paths=" in prompt:
                    run_now = Database(repo / ".rika" / "state.sqlite").get_swarm_run(scope_run_id)
                    assert run_now is not None
                    saw_grace_used.append(int(run_now["scope_grace_used"]))
                    payload = {
                        "action": "CONTINUE",
                        "summary": "Widen",
                        "task_updates": [
                            {
                                "task_key": "t1",
                                "status": "QUEUED",
                                "allowed_paths": ["src/lex.py", "tests/test_lex.py"],
                            }
                        ],
                    }
                else:
                    payload = {"action": "FINISH", "summary": "Done"}
                art = staging_dir / f"o_{orch_cycle}.md"
                art.write_text(f"```rika-swarm-plan\n{json.dumps(payload)}\n```", encoding="utf-8")
                return TurnResult(
                    status="OK",
                    cli_session_id=None,
                    artifact_path=str(art),
                    exit_code=0,
                    stderr_snippet="",
                    cooldown_sec=None,
                    duration_ms=5,
                )
            if role == "worker":
                if orch_cycle == 1 and "Attempt Feedback" not in prompt:
                    (cwd / "src" / "lex.py").write_text("X = 1\n", encoding="utf-8")
                elif orch_cycle == 1:
                    pass  # Attempt 2 empty diff -> immediate UNFINISHED [SCOPE_ESCALATION]
                else:
                    (cwd / "tests" / "test_lex.py").write_text("assert True\n", encoding="utf-8")
                    test_script.write_text("print('PASS')\n", encoding="utf-8")
                return TurnResult(
                    status="OK",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=0,
                    stderr_snippet="",
                    cooldown_sec=None,
                    duration_ms=5,
                )
            row = Database(repo / ".rika" / "state.sqlite").get_swarm_task(int(task_id))
            assert row is not None
            seen_ver_statuses.append((str(row["status"]), row.get("verifier_agent")))
            art = staging_dir / f"v_{task_id}.md"
            art.write_text('```rika-verdict\n{"verdict": "FINISHED", "summary": "Verified"}\n```', encoding="utf-8")
            return TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=str(art),
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=5,
            )

    async def _run() -> None:
        nonlocal scope_run_id
        monkeypatch.setattr(
            swarm_mod.worktrees,
            "prepare_ready_adapters",
            lambda cfg, ready, **kw: {n: (_ScopeAdapter(n), n) for n in ready},
        )
        scope_run_id, _, _ = prepare_swarm_start(repo, goal="Escalate OOS test")
        summary = await execute_swarm_coordinator(repo, scope_run_id)
        assert summary.status == "COMPLETED" and summary.finished_tasks == 1
        assert any(st == "VERIFYING" and va is not None for st, va in seen_ver_statuses)
        assert saw_grace_used == [1]
        final_run = Database(repo / ".rika" / "state.sqlite").get_swarm_run(summary.run_id)
        assert final_run is not None and final_run["scope_grace_used"] == 0
        # Diff-less Attempt 2 preserved Attempt 1's last_diff_path until Attempt 3 overwrote it
        atts = Database(repo / ".rika" / "state.sqlite").list_swarm_task_attempts(summary.run_id)
        assert len(atts) == 3
        assert atts[0]["tier1_status"] == "FAILED" and atts[0]["tier1_failures_json"] is not None
        assert atts[1]["outcome"] == "UNFINISHED" and atts[1]["diff_path"] is None
        assert atts[2]["outcome"] == "OK"

    asyncio.run(_run())


def test_parse_tier1_failures_and_prepare_swarm_start_phase_and_error_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.swarm import filter_oos_failures, parse_tier1_failures

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("def test_1(): pass\n", encoding="utf-8")
    (repo / "tests" / "test_b.py").write_text("def test_2(): pass\n", encoding="utf-8")
    (repo / ".VENV").mkdir()
    (repo / ".VENV" / "ignored.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "app.py").write_text("X = 1\n", encoding="utf-8")

    wt_posix = str(repo).replace("\\", "/")
    raw = (
        "\x1b[31mFAILED tests\\test_a.py::test_1 - assert 1 == 2\x1b[0m\n"
        f'  File "{wt_posix}/tests/test_a.py", line 1, in test_1\n'
        f"ERROR collecting {wt_posix}/tests/test_b.py\n"
        "tests/test_b.py:1:5: E999 syntax error\n"
        "src/app.py:1: error: bad\n"
        ".VENV/ignored.py:1: skip\n"
        "tests/missing.py:1: skip\n"
    )
    pairs = parse_tier1_failures(raw, repo)
    # line_error suppressed for test_a.py (has ::node) and test_b.py (has collect), kept for src/app.py
    assert pairs == [
        ("src/app.py", "line_error"),
        ("tests/test_a.py", "test_1"),
        ("tests/test_b.py", "collect"),
    ]
    assert filter_oos_failures(pairs, ["src"]) == [
        ("tests/test_a.py", "test_1"),
        ("tests/test_b.py", "collect"),
    ]

    # prepare_swarm_start rejects uncleaned PAUSED run (409) and room ERROR (400) BEFORE goal resolution
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.create_swarm_run(
        run_id="r_paused",
        goal_md="g",
        base_branch="main",
        base_commit="c0",
        integration_branch="rika/swarm/r_paused/integration",
        integration_worktree=str(repo),
        orchestrator_agent="agy",
        verifier_agent="codex",
        max_total_workers=1,
        review_plan=False,
        lease_token=tok,
    )
    db.update_swarm_run("r_paused", status="PAUSED", lease_token=tok)
    db.release_lease(tok)
    with pytest.raises(SwarmError) as exc_phase:
        prepare_swarm_start(repo, goal=None, from_brief=False)  # missing goal should NOT mask 409!
    assert exc_phase.value.status_code == 409

    tok2 = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run("r_paused", cleaned_at="2026-12-17T00:00:00Z", lease_token=tok2)
    db.release_lease(tok2)
    with db.connect() as conn:
        conn.execute("UPDATE rooms SET status = 'ERROR'")
        conn.commit()
    with pytest.raises(SwarmError) as exc_err:
        prepare_swarm_start(repo, goal=None, from_brief=False)
    assert exc_err.value.status_code == 400
    assert "ERROR" in str(exc_err.value)


def test_step_b_canonical_overlap_post_rebase_and_verifier_failover_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod
    from rika.blackboard import get_worktree_root
    from rika.swarm_schemas import SwarmVerdictBlock

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_lex.py").write_text("assert False\n", encoding="utf-8")
    _git(repo, "add", "tests/test_lex.py")
    _git(repo, "commit", "-m", "add test_lex")

    test_script = tmp_path / "check_overlap.py"
    test_script.write_text(
        "import sys\nprint('FAILED tests/test_lex.py::test_care')\nsys.exit(1)\n",
        encoding="utf-8",
    )
    _update_toml(
        repo,
        lambda c: (
            setattr(c.bakeoff, "test_cmd", [sys.executable, str(test_script)]),
            setattr(c.swarm, "max_retries_per_task", 5),
            setattr(c.swarm, "no_progress_cycle_limit", 2),
        ),
    )

    orch_cycle = 0
    worker_calls = 0
    ver_calls = 0
    captured_diff_paths: list[str | None] = []

    class _OverlapAndFailoverAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: Any = None,
            timeout_sec: int = 300,
            env: Any = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: Any = None,
            role: Any = None,
        ) -> TurnResult:
            nonlocal orch_cycle, worker_calls, ver_calls
            staging_dir.mkdir(parents=True, exist_ok=True)
            if role == "orchestrator":
                orch_cycle += 1
                if orch_cycle == 1:
                    payload = {
                        "action": "PLAN",
                        "summary": "Start",
                        "tasks": [{"key": "t1", "title": "Lex", "allowed_paths": ["src/lex.py"]}],
                    }
                elif orch_cycle == 2:
                    t_row = Database(repo / ".rika" / "state.sqlite").list_swarm_tasks(run_id)[0]
                    captured_diff_paths.append(t_row.get("last_diff_path"))
                    payload = {
                        "action": "CONTINUE",
                        "summary": "Widen",
                        "task_updates": [
                            {
                                "task_key": "t1",
                                "status": "QUEUED",
                                "allowed_paths": ["src/lex.py", "tests/test_lex.py"],
                            }
                        ],
                    }
                else:
                    payload = {"action": "FINISH", "summary": "Done"}
                art = staging_dir / f"o_{orch_cycle}.md"
                art.write_text(f"```rika-swarm-plan\n{json.dumps(payload)}\n```", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=str(art),
                    exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if role == "worker":
                worker_calls += 1
                if worker_calls in (1, 2):
                    # Both attempts edit src/lex.py and hit exact same OOS failure -> Attempt 2 triggers immediate UNFINISHED!
                    (cwd / "src" / "lex.py").write_text(f"X = {worker_calls}\n", encoding="utf-8")
                else:
                    (cwd / "tests" / "test_lex.py").write_text("assert True\n", encoding="utf-8")
                    test_script.write_text("print('PASS')\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None,
                    exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            # First verifier fails (429 / ERROR) -> failover to next verifier -> must reset and overwrite verifier_agent
            ver_calls += 1
            if ver_calls == 1:
                return TurnResult(
                    status="ERROR", cli_session_id=None, artifact_path=None,
                    exit_code=1, stderr_snippet="boom", cooldown_sec=None, duration_ms=5,
                )
            art = staging_dir / f"v_{task_id}.md"
            art.write_text('```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```', encoding="utf-8")
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=str(art),
                exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    async def _run() -> None:
        nonlocal run_id
        monkeypatch.setattr(
            swarm_mod.worktrees,
            "prepare_ready_adapters",
            lambda cfg, ready, **kw: {n: (_OverlapAndFailoverAdapter(n), n) for n in ready},
        )
        run_id, _, _ = prepare_swarm_start(repo, goal="Canonical overlap + verifier reset")
        summary = await execute_swarm_coordinator(repo, run_id)
        assert summary.status == "COMPLETED" and summary.finished_tasks == 1
        # max_retries_per_task=5, yet Attempt 2 stopped immediately on canonical OOS overlap -> only 3 worker calls total!
        assert worker_calls == 3
        assert ver_calls == 2
        assert captured_diff_paths and captured_diff_paths[0] is not None

        # Verify [POST_REBASE_RETEST] forces tier1_failures_json="[]" and never emits [SCOPE_ESCALATION]
        db = Database(repo / ".rika" / "state.sqlite")
        cfg = load_config(repo / ".rika")
        tok = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
        try:
            wt_base = get_worktree_root(repo, cfg.bakeoff.worktree_root)
            int_wt = wt_base / f"swarm_{run_id}" / "integration"
            base_sha = _git(int_wt, "rev-parse", "HEAD").strip()
            # Advance integration HEAD so _atomic_merge_under_lock enters Phase 1 drift rebase + retest
            (int_wt / "src" / "drift.py").write_text("D = 1\n", encoding="utf-8")
            _git(int_wt, "add", "src/drift.py")
            _git(int_wt, "commit", "-m", "drift")
            worker_wt = wt_base / f"swarm_{run_id}" / "t_post"
            _git(repo, "worktree", "add", "-b", f"rika/swarm/{run_id}/t_post", str(worker_wt), base_sha)
            (worker_wt / "src" / "app2.py").write_text("A = 1\n", encoding="utf-8")
            _git(worker_wt, "add", "src/app2.py")
            _git(worker_wt, "commit", "-m", "worker")
            t_post = db.upsert_swarm_tasks(
                run_id,
                new_tasks=[{
                    "task_key": "t_post", "title": "Post", "description": "",
                    "acceptance_criteria": [], "allowed_paths": ["src/app2.py"],
                    "depends_on": [], "preferred_agent": None, "priority": 100,
                }],
                updates=[],
                lease_token=tok,
            )[0]
            tid_p = int(t_post["id"])
            db.update_swarm_task(tid_p, status="VERIFYING", lease_token=tok)
            att_p = db.create_swarm_attempt(tid_p, run_id, 1, "codex", start_commit=base_sha, worktree_path=str(worker_wt), lease_token=tok)
            test_script.write_text(
                "import sys\nprint('FAILED tests/test_lex.py::test_care')\nsys.exit(1)\n",
                encoding="utf-8",
            )
            rt = swarm_mod._SwarmRuntime(
                repo_root=repo, rika_dir=repo / ".rika", real_rika=Path(os.path.realpath(repo / ".rika")),
                cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
            )
            merged = await rt._atomic_merge_under_lock(
                task_id=tid_p, attempt_id=att_p, attempt_no=1, retry_count=0,
                worker_wt=worker_wt, worker_branch=f"rika/swarm/{run_id}/t_post",
                verifier_agent="agy", is_cross_cli=True,
                verdict=SwarmVerdictBlock(verdict="FINISHED", summary="ok"),
                last_seen_int_head=base_sha, tier1_status="PASSED", tier1_summary="ok",
                diff_rel=".rika/artifacts/d.diff", slot_env={}, ver_log_path=tmp_path / "v.log",
            )
            assert merged is False
            post_att = db.list_swarm_task_attempts(run_id, tid_p)[0]
            assert post_att["tier1_failures_json"] == "[]"
            post_task = db.get_swarm_task(tid_p)
            assert post_task is not None
            assert "[POST_REBASE_RETEST]" in (post_task["last_feedback"] or "")
            assert "SCOPE_ESCALATION" not in (post_task["last_feedback"] or "")
        finally:
            db.release_lease(tok)

    run_id = ""
    asyncio.run(_run())


def test_update_swarm_config_extended_fields_and_caps(tmp_path: Path) -> None:
    init_blackboard(tmp_path)
    out = update_swarm_config(
        tmp_path,
        max_concurrent_per_cli=3,
        max_total_workers=5,
        test_parallel=True,
    )
    assert out["max_concurrent_per_cli"] == 3
    assert out["max_total_workers"] == 5
    assert out["test_parallel"] is True

    reloaded = load_config(tmp_path / ".rika")
    assert reloaded.swarm.max_concurrent_per_cli == 3
    assert reloaded.swarm.max_total_workers == 5
    assert reloaded.bakeoff.test_parallel is True

    with pytest.raises(SwarmError, match="max_concurrent_per_cli"):
        update_swarm_config(tmp_path, max_concurrent_per_cli=5)
    with pytest.raises(SwarmError, match="max_concurrent_per_cli"):
        update_swarm_config(tmp_path, max_concurrent_per_cli=0)
    with pytest.raises(SwarmError, match="max_concurrent_per_cli"):
        update_swarm_config(tmp_path, max_concurrent_per_cli=True)  # type: ignore[arg-type]
    with pytest.raises(SwarmError, match="max_total_workers"):
        update_swarm_config(tmp_path, max_total_workers=7)
    with pytest.raises(SwarmError, match="max_total_workers"):
        update_swarm_config(tmp_path, max_total_workers=0)
    with pytest.raises(SwarmError, match="max_total_workers"):
        update_swarm_config(tmp_path, max_total_workers=False)  # type: ignore[arg-type]
    with pytest.raises(SwarmError, match="test_parallel"):
        update_swarm_config(tmp_path, test_parallel="yes")  # type: ignore[arg-type]
    with pytest.raises(SwarmError, match="reserved"):
        update_swarm_config(tmp_path, orchestrator_agent="HEALTH-CHECK")
    with pytest.raises(SwarmError, match="reserved"):
        update_swarm_config(tmp_path, verifier_agent="health-check")


def test_fair_worker_selection_and_seeded_resume_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import worktrees
    from rika.swarm import _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (object(), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="Goal", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    try:
        tasks = db.upsert_swarm_tasks(
            run_id,
            [
                {"task_key": "t1", "title": "T1", "allowed_paths": ["a"]},
                {"task_key": "t2", "title": "T2", "allowed_paths": ["b"]},
                {"task_key": "t3", "title": "T3", "allowed_paths": ["c"]},
            ],
            [],
            lease_token=tok,
        )
        att = db.create_swarm_attempt(
            task_id=tasks[0]["id"],
            run_id=run_id,
            attempt_no=1,
            worker_agent="agy",
            start_commit="HEAD",
            worktree_path=".",
            lease_token=tok,
        )
        db.finish_swarm_attempt(att, lease_token=tok, outcome="RATE_LIMITED")
        # Also test historical non-RATE_LIMITED attempt from removed/non-active agent + active attempt from agy
        att2 = db.create_swarm_attempt(
            task_id=tasks[0]["id"],
            run_id=run_id,
            attempt_no=2,
            worker_agent="removed-cli",
            start_commit="HEAD",
            worktree_path=".",
            lease_token=tok,
        )
        db.finish_swarm_attempt(att2, lease_token=tok, outcome="OK")
        db.set_agent_health("codex", "ERROR", last_error="boom", lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        assert rt.cli_dispatch_counts["agy"] == 0  # RATE_LIMITED skipped
        assert rt.cli_dispatch_counts["removed-cli"] == 1
        assert rt._select_worker_agent({**tasks[1], "preferred_agent": "codex"}) in ("agy", "claude")
        rt._record_worker_dispatch("agy")
        assert rt._select_worker_agent(tasks[2]) == "claude"
    finally:
        db.release_lease(tok)


def test_runtime_clamps_legacy_caps_symmetrically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import worktrees
    from rika.config import MAX_CONCURRENT_PER_CLI_CAP, MAX_TOTAL_WORKERS_CAP
    from rika.swarm import _resolve_swarm_roles_and_workers, _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (object(), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    try:
        (rika_dir / "config.toml").write_text(
            "[swarm]\nmax_concurrent_per_cli = 8\nmax_total_workers = 12\n",
            encoding="utf-8",
        )
        cfg = load_config(rika_dir)
        _, _, clamped = _resolve_swarm_roles_and_workers(
            cfg, orchestrator_agent=None, verifier_agent=None, max_workers=None
        )
        assert clamped == MAX_TOTAL_WORKERS_CAP
        with pytest.raises(SwarmError, match="max_workers"):
            _resolve_swarm_roles_and_workers(
                cfg, orchestrator_agent=None, verifier_agent=None, max_workers=7
            )

        db.update_swarm_run(run_id, max_total_workers=12, lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        assert rt.effective_per_cli_cap == MAX_CONCURRENT_PER_CLI_CAP
        assert rt.slot_queue.qsize() == MAX_TOTAL_WORKERS_CAP
    finally:
        db.release_lease(tok)


def test_worker_circuit_breaker_no_busy_spin_and_2cli_verifier_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone
    from rika import worktrees
    from rika.swarm import _SwarmRuntime, select_verifier_agent

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (object(), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    cfg.agents["claude"].enabled = False  # 2-CLI room: agy, codex
    future = (datetime.now(timezone.utc) + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        db.upsert_swarm_tasks(
            run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["a"]}], [], lease_token=tok
        )
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=future, lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        rt.run_excluded_workers.add("agy")
        dispatched, all_cooled = rt._dispatch_ready_tasks()
        assert dispatched == 0 and all_cooled is True
        db.clear_cooldown("codex", lease_token=tok)
        ver, is_cross = select_verifier_agent(
            cfg,
            db,
            worker_agent="codex",
            active_cli_counts={"agy": 0, "codex": 1},
            max_concurrent_per_cli=1,
        )
        assert (ver, is_cross) == ("agy", True)
        cfg.agents["claude"].enabled = True
        ver2, is_cross2 = select_verifier_agent(
            cfg,
            db,
            worker_agent="agy",
            active_cli_counts={"codex": 1, "claude": 0},
            max_concurrent_per_cli=1,
        )
        assert (ver2, is_cross2) == ("claude", True)

        # Role-scoped circuit breakers: 2 errors exclude only if another enabled CLI remains; success resets to 0
        rt.run_excluded_workers.clear()
        rt._record_role_turn_error("worker", "agy")
        assert "agy" not in rt.run_excluded_workers
        rt._record_role_turn_success("worker", "agy")
        assert rt.cli_consecutive_worker_errors["agy"] == 0
        rt._record_role_turn_error("verifier", "codex")
        rt._record_role_turn_error("verifier", "codex")
        assert "codex" in rt.run_excluded_verifiers and "codex" not in rt.run_excluded_workers
    finally:
        db.release_lease(tok)


def test_startup_auto_heal_late_binding_verifier_and_concurrent_per_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.adapters import AdapterHealth

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    update_swarm_config(
        repo,
        orchestrator_agent="agy",
        verifier_agent="codex",
        max_concurrent_per_cli=2,
        max_total_workers=4,
    )

    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("seed", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("claude", "ERROR", last_error="stale timeout", lease_token=tok)

    max_active: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    cur_active: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    overlap_ev = asyncio.Event()
    heal_calls: list[tuple[str, bool]] = []

    class _FakeAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            heal_calls.append((self.name, smoke))
            if self.name == "claude":
                return AdapterHealth(
                    agent_name="claude",
                    found=True,
                    binary_path="/bin/claude",
                    version="1",
                    authenticated=True,
                    detail="ok",
                )
            raise OSError("probe failed")

        async def run_turn(
            self, *, prompt: str, cwd: Path, staging_dir: Path, mode: str, **kwargs: Any
        ) -> TurnResult:
            del kwargs
            if mode == "READ_ONLY" and "Swarm Orchestrator" in prompt:
                cycle = 0 if "## Cycle 0 Instructions" in prompt else 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "4 parallel tasks",
                        "tasks": [
                            {
                                "key": "a",
                                "title": "A",
                                "description": "A",
                                "acceptance_criteria": ["ok"],
                                "allowed_paths": ["src/a.py"],
                                "depends_on": [],
                                "priority": 1,
                            },
                            {
                                "key": "b",
                                "title": "B",
                                "description": "B",
                                "acceptance_criteria": ["ok"],
                                "allowed_paths": ["src/b.py"],
                                "depends_on": [],
                                "priority": 2,
                            },
                            {
                                "key": "c",
                                "title": "C",
                                "description": "C",
                                "acceptance_criteria": ["ok"],
                                "allowed_paths": ["src/c.py"],
                                "depends_on": [],
                                "priority": 3,
                            },
                            {
                                "key": "d",
                                "title": "D",
                                "description": "D",
                                "acceptance_criteria": ["ok"],
                                "allowed_paths": ["src/d.py"],
                                "depends_on": [],
                                "priority": 4,
                            },
                        ],
                        "task_updates": [],
                    }
                    if cycle == 0
                    else {"action": "FINISH", "summary": "Done", "tasks": [], "task_updates": []}
                )
                p = _write_turn_artifact(
                    staging_dir, self.name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK",
                    cli_session_id=None,
                    artifact_path=p,
                    exit_code=0,
                    stderr_snippet="",
                    cooldown_sec=None,
                    duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                cur_active[self.name] = cur_active.get(self.name, 0) + 1
                max_active[self.name] = max(max_active.get(self.name, 0), cur_active[self.name])
                if cur_active[self.name] >= 2:
                    overlap_ev.set()
                try:
                    try:
                        await asyncio.wait_for(overlap_ev.wait(), timeout=5.0)
                    except TimeoutError:
                        pass
                    mod = (
                        "a"
                        if "src/a.py" in prompt
                        else ("b" if "src/b.py" in prompt else ("c" if "src/c.py" in prompt else "d"))
                    )
                    target = cwd / f"src/{mod}.py"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("X = 1\n", encoding="utf-8")
                finally:
                    cur_active[self.name] -= 1
                return TurnResult(
                    status="OK",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=0,
                    stderr_snippet="",
                    cooldown_sec=None,
                    duration_ms=5,
                )
            p = _write_turn_artifact(
                staging_dir,
                self.name,
                '```rika-verdict\n{"verdict":"FINISHED","summary":"ok","fix_instructions":""}\n```',
            )
            return TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=p,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (_FakeAdapter(n), n) for n in names},
    )
    summary = start_swarm(repo, goal="Parallel A, B, C, D")
    assert summary.status == "COMPLETED" and summary.finished_tasks == 4
    assert ("claude", False) in heal_calls
    assert db.get_agent_health("claude")["status"] == "READY"
    assert max(max_active.values()) == 2  # 4 concurrent tasks across 3 CLIs proves max_concurrent_per_cli=2


def test_late_binding_verifier_waits_on_cli_avail_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.swarm import _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    captured_verifiers: list[str] = []

    class _VerAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def run_turn(self, *, staging_dir: Path, **kwargs: Any) -> TurnResult:
            del kwargs
            captured_verifiers.append(self.name)
            p = _write_turn_artifact(
                staging_dir,
                self.name,
                '```rika-verdict\n{"verdict":"FINISHED","summary":"ok","fix_instructions":""}\n```',
            )
            return TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=p,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (_VerAdapter(n), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)

    async def _run() -> None:
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        task = db.upsert_swarm_tasks(
            run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["src/"]}], [], lease_token=tok
        )[0]
        att_id = db.create_swarm_attempt(
            task_id=task["id"],
            run_id=run_id,
            attempt_no=1,
            worker_agent="agy",
            start_commit="HEAD",
            worktree_path=str(rt.integration_wt),
            lease_token=tok,
        )
        # Saturate both cross-CLI peers (codex and claude) while agy was the worker
        rt.active_cli_counts["codex"] = 1
        rt.active_cli_counts["claude"] = 1

        async def _free_claude() -> None:
            await asyncio.sleep(0.03)
            rt.active_cli_counts["claude"] = 0
            rt.cli_avail_event.set()

        waker = asyncio.create_task(_free_claude())
        res = await rt._run_tier2_verifier_loop(
            task=task,
            attempt_id=att_id,
            attempt_no=1,
            worker_agent="agy",
            worker_wt=rt.integration_wt,
            tier1_summary="Tier 1: PASSED",
            diff_text="diff",
        )
        await waker
        assert res is not None and res[0] == "claude" and captured_verifiers == ["claude"]

    try:
        asyncio.run(_run())
    finally:
        db.release_lease(tok)


def test_runtime_run_sleeps_instead_of_busy_spin_when_excluded_and_cooled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import worktrees
    from rika.swarm import _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (object(), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    sleep_calls: list[float] = []

    async def _run() -> None:
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        db.upsert_swarm_tasks(
            run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["a"]}], [], lease_token=tok
        )
        rt.cycle_count = 1
        # Simulate ready task + no active_worker_tasks + dispatched=0, all_cooled=False (saturated/unavailable slots)
        rt.active_cli_counts.update({"agy": 1, "codex": 1, "claude": 1})
        orig_sleep = rt._sleep_interruptibly

        async def _spy_sleep(delay: float) -> None:
            sleep_calls.append(delay)
            rt.abort_mode = "CANCEL"
            await orig_sleep(0.01)

        monkeypatch.setattr(rt, "_sleep_interruptibly", _spy_sleep)
        summary = await rt.run()
        assert summary.status == "CANCELLED"
        assert sleep_calls and sleep_calls[0] == 0.5

    try:
        asyncio.run(_run())
    finally:
        db.release_lease(tok)


def test_auto_heal_skips_unauthenticated_failed_or_cooled_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone
    from rika import worktrees
    from rika.adapters import AdapterHealth
    from rika.swarm import _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    probed: list[str] = []

    class _ProbeAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def check_health(
            self, smoke: bool = False, smoke_timeout_sec: int = 90
        ) -> AdapterHealth:
            del smoke, smoke_timeout_sec
            probed.append(self.name)
            if self.name == "agy":
                return AdapterHealth(
                    agent_name="agy",
                    found=True,
                    binary_path="/bin/agy",
                    version="1",
                    authenticated=False,
                    detail="login required",
                )
            raise ValueError("bad config")

    monkeypatch.setattr(
        worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (_ProbeAdapter(n), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    future = (datetime.now(timezone.utc) + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        db.set_agent_health("agy", "ERROR", last_error="auth lost", lease_token=tok)
        db.set_agent_health("codex", "ERROR", last_error="broken", lease_token=tok)
        db.set_agent_health(
            "claude", "RATE_LIMITED", cooldown_until=future, last_error="429", lease_token=tok
        )
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        asyncio.run(rt._auto_heal_stale_error_agents())
        assert sorted(probed) == ["agy", "codex"]
        assert db.get_agent_health("agy")["status"] == "ERROR"
        assert db.get_agent_health("codex")["status"] == "ERROR"
        assert db.get_agent_health("claude")["status"] == "RATE_LIMITED"
        assert db.get_agent_health("claude")["cooldown_until"] is not None
    finally:
        db.release_lease(tok)


def test_late_binding_verifier_no_busy_spin_when_ready_peer_saturated_and_error_peer_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod
    from rika.swarm import _SwarmRuntime

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    captured_verifiers: list[str] = []

    class _VerAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def run_turn(self, *, staging_dir: Path, **kwargs: Any) -> TurnResult:
            del kwargs
            captured_verifiers.append(self.name)
            p = _write_turn_artifact(
                staging_dir,
                self.name,
                '```rika-verdict\n{"verdict":"FINISHED","summary":"ok","fix_instructions":""}\n```',
            )
            return TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=p,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, names, error_cls=RuntimeError: {n: (_VerAdapter(n), n) for n in names},
    )
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)

    async def _run() -> None:
        db.set_agent_health("claude", "ERROR", last_error="stale failure", lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo,
            rika_dir=rika_dir,
            real_rika=rika_dir.resolve(),
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=tok,
            wake_event=asyncio.Event(),
            on_event=None,
        )
        task = db.upsert_swarm_tasks(
            run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["src/"]}], [], lease_token=tok
        )[0]
        att_id = db.create_swarm_attempt(
            task_id=task["id"],
            run_id=run_id,
            attempt_no=1,
            worker_agent="agy",
            start_commit="HEAD",
            worktree_path=str(rt.integration_wt),
            lease_token=tok,
        )
        # 3-CLI room: worker=agy, READY peer codex saturated, ERROR peer claude idle (cooldown_until=None)
        rt.active_cli_counts["codex"] = 1
        rt.active_cli_counts["claude"] = 0

        orig_select = swarm_mod.select_verifier_agent
        select_calls = 0

        def _guarded_select(*args: Any, **kwargs: Any) -> tuple[str | None, bool]:
            nonlocal select_calls
            select_calls += 1
            if select_calls > 20:
                raise AssertionError("Busy-spin detected in _run_tier2_verifier_loop")
            return orig_select(*args, **kwargs)

        monkeypatch.setattr(swarm_mod, "select_verifier_agent", _guarded_select)

        orig_wait = rt.cli_avail_event.wait
        wait_calls = 0

        async def _spy_wait() -> bool:
            nonlocal wait_calls
            wait_calls += 1
            return await orig_wait()

        monkeypatch.setattr(rt.cli_avail_event, "wait", _spy_wait)

        async def _free_codex() -> None:
            await asyncio.sleep(0.03)
            rt.active_cli_counts["codex"] = 0
            rt.cli_avail_event.set()

        waker = asyncio.create_task(_free_codex())
        res = await asyncio.wait_for(
            rt._run_tier2_verifier_loop(
                task=task,
                attempt_id=att_id,
                attempt_no=1,
                worker_agent="agy",
                worker_wt=rt.integration_wt,
                tier1_summary="Tier 1: PASSED",
                diff_text="diff",
            ),
            timeout=2.0,
        )
        await waker
        assert res is not None and res[0] == "codex" and captured_verifiers == ["codex"]
        assert wait_calls >= 1
        assert select_calls <= 3

    try:
        asyncio.run(_run())
    finally:
        db.release_lease(tok)


def test_format_attempt_trail_and_board_orchestrator_visibility(tmp_path: Path) -> None:
    from rika import worktrees
    from rika.swarm import render_swarm_board_md

    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    # OK / RUNNING-only attempts -> has_non_ok=False, chronological order
    ok_has_non_ok, ok_trail, ok_errors = worktrees.format_attempt_trail(
        [
            {"id": 2, "attempt_no": 2, "worker_agent": "codex", "outcome": "RUNNING", "error_detail": None},
            {"id": 1, "attempt_no": 1, "worker_agent": "agy", "outcome": "OK", "error_detail": None},
        ]
    )
    assert ok_has_non_ok is False
    assert ok_trail == "#1 agy=OK -> #2 codex=RUNNING"
    assert ok_errors == []

    # Unsorted failed attempts: cap trail to max_attempts with "... -> ", redact/normalize/truncate errors, cap max_errors=3
    long_secret_err = "line1   line2\n\t" + ("e" * 180) + " sk-trailsecret999"
    has_non_ok, trail, errors = worktrees.format_attempt_trail(
        [
            {"id": 5, "attempt_no": 5, "worker_agent": "codex", "outcome": "OK", "error_detail": None},
            {"id": 1, "attempt_no": 1, "worker_agent": "agy", "outcome": "ERROR", "error_detail": "first err"},
            {"id": 4, "attempt_no": 4, "worker_agent": "claude", "outcome": "TIMEOUT", "error_detail": long_secret_err},
            {"id": 2, "attempt_no": 2, "worker_agent": "codex", "outcome": "CONFLICT", "error_detail": "second err"},
            {"id": 3, "attempt_no": 3, "worker_agent": "agy", "outcome": "REDO", "error_detail": "third err sk-abc1234"},
        ],
        max_attempts=4,
        max_error_chars=160,
        max_errors=3,
    )
    assert has_non_ok is True
    assert trail.startswith("... -> ")
    assert trail == "... -> #2 codex=CONFLICT -> #3 agy=REDO -> #4 claude=TIMEOUT -> #5 codex=OK"
    assert [e[0] for e in errors] == [2, 3, 4]
    assert errors[0] == (2, "codex", "CONFLICT", "second err")
    assert "sk-abc1234" not in errors[1][3]
    assert "[REDACTED]" in errors[1][3]
    assert "\n" not in errors[2][3] and "   " not in errors[2][3]
    assert len(errors[2][3]) <= 160
    assert errors[2][3].endswith("...")
    assert "sk-trailsecret999" not in errors[2][3]

    # Backward compatibility with attempts=None
    run = {
        "id": "r-board",
        "status": "RUNNING",
        "base_branch": "main",
        "integration_branch": "rika/swarm/r-board/integration",
        "cycle_count": 1,
        "no_progress_count": 0,
        "total_llm_turns": 2,
        "orchestrator_agent": "agy",
        "verifier_agent": "codex",
        "max_total_workers": 2,
        "review_plan": False,
    }
    full_err = "Worker 'agy' ERROR: " + ("z" * 220) + " sk-boardsecret"
    redacted_full_err = " ".join(worktrees.redact_secrets(full_err).split())
    task = {
        "id": 1,
        "task_key": "t1",
        "title": "Fix widget",
        "status": "QUEUED",
        "priority": 100,
        "allowed_paths": ["src/a.py"],
        "depends_on": [],
        "assigned_agent": "agy",
        "verifier_agent": None,
        "cross_cli_verified": None,
        "retry_count": 1,
        "rate_limit_count": 0,
        "last_feedback": full_err,
    }
    compat_md = render_swarm_board_md(repo, run, [task])
    assert "attempts:" not in compat_md
    assert "last_error:" not in compat_md

    # Deduplicate last_error against full normalized task.last_feedback BEFORE truncation
    failed_att = {
        "id": 10,
        "task_id": 1,
        "attempt_no": 1,
        "worker_agent": "agy",
        "outcome": "ERROR",
        "error_detail": redacted_full_err,
    }
    dedup_md = render_swarm_board_md(repo, run, [task], attempts=[failed_att])
    assert "  - attempts: #1 agy=ERROR" in dedup_md
    assert "  - last_error:" not in dedup_md
    assert "sk-boardsecret" not in dedup_md

    # Once a later retry succeeds and replaces last_feedback, last_error MUST appear!
    task_after_ok = {**task, "status": "FINISHED", "last_feedback": "Verified cleanly"}
    ok_att = {
        "id": 11,
        "task_id": 1,
        "attempt_no": 2,
        "worker_agent": "codex",
        "outcome": "OK",
        "error_detail": None,
    }
    after_md = render_swarm_board_md(repo, run, [task_after_ok], attempts=[failed_att, ok_att])
    assert "  - attempts: #1 agy=ERROR -> #2 codex=OK" in after_md
    assert "  - last_error: #1 (agy): Worker 'agy' ERROR:" in after_md
    assert "sk-boardsecret" not in after_md

    # Strictly bounded to max_chars
    bounded_md = render_swarm_board_md(
        repo, run, [task_after_ok], attempts=[failed_att, ok_att], max_chars=260
    )
    assert len(bounded_md) <= 260


def test_swarm_error_detail_persistence_pre_attempt_failure_and_abort_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
            setattr(c.swarm, "max_retries_per_task", 2),
            setattr(c.bakeoff, "test_cmd", []),
        ),
    )
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Attempt #1 ERROR (with secret) -> Attempt #2 OK preserves #1 error_detail, clears #2,
    #    and Cycle 1 _run_orchestrator_cycle receives attempt trail in board_md.
    orch_boards: list[str] = []
    worker_calls = 0
    orch_calls = 0

    class _RetryDiagAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal worker_calls, orch_calls
            del stream_log_path, session_id, timeout_sec, env, on_event, on_spawn, task_id
            if role == "orchestrator":
                orch_calls += 1
                orch_boards.append(prompt)
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Diag task",
                        "tasks": [{"key": "td", "title": "Diag task", "allowed_paths": ["src/td.py"]}],
                    }
                    if orch_calls == 1
                    else {"action": "FINISH", "summary": "Done"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                worker_calls += 1
                if worker_calls == 1:
                    return TurnResult(
                        status="ERROR", cli_session_id=None, artifact_path=None, exit_code=1,
                        stderr_snippet="crash with sk-secret555", cooldown_sec=None, duration_ms=5,
                    )
                (cwd / "src" / "td.py").write_text("TD = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "Looks good"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_RetryDiagAdapter(n), n) for n in ready},
    )
    sum1 = start_swarm(repo, goal="Persist error_detail across retry")
    assert sum1.status == "COMPLETED"
    t1 = db.list_swarm_tasks(sum1.run_id)[0]
    atts1 = db.list_swarm_task_attempts(sum1.run_id, t1["id"])
    assert len(atts1) == 2
    assert atts1[0]["outcome"] == "ERROR"
    assert atts1[0]["error_detail"] is not None
    assert "sk-secret555" not in atts1[0]["error_detail"]
    assert "[REDACTED]" in atts1[0]["error_detail"]
    assert atts1[1]["outcome"] == "OK"
    assert atts1[1]["error_detail"] is None
    assert len(orch_boards) >= 2
    assert "attempts:" in orch_boards[1]
    assert "ERROR" in orch_boards[1]
    assert "OK" in orch_boards[1]
    assert "last_error:" in orch_boards[1]
    assert "sk-secret555" not in orch_boards[1]

    # 2) Pre-attempt git worktree add failure creates synthetic ERROR row with worktree_path=None,
    #    atomic attempt_no, cleans partial branch, and requeues cleanly.
    clean_swarm(repo)
    worker_calls = 1  # Next real worker call succeeds immediately
    orch_calls = 0
    orig_run_git_async = swarm_mod.worktrees.run_git_async
    partial_branch_name: str | None = None
    failed_add_once = False

    async def _partial_fail_wt_add(cwd: Path, args: list[str], **kwargs: Any) -> Any:
        nonlocal partial_branch_name, failed_add_once
        if (
            not failed_add_once
            and len(args) >= 6
            and args[:3] == ["worktree", "add", "-b"]
            and "/t" in args[3]
        ):
            failed_add_once = True
            partial_branch_name = args[3]
            _git(cwd, "branch", partial_branch_name, args[5])
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=1, stdout="", stderr="disk hiccup sk-wtsecret"
            )
        return await orig_run_git_async(cwd, args, **kwargs)

    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _partial_fail_wt_add)
    sum2 = start_swarm(repo, goal="Pre-attempt failure synthetic row")
    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", orig_run_git_async)
    assert sum2.status == "COMPLETED"
    assert failed_add_once and partial_branch_name is not None
    t2 = db.list_swarm_tasks(sum2.run_id)[0]
    atts2 = db.list_swarm_task_attempts(sum2.run_id, t2["id"])
    assert len(atts2) == 2
    assert atts2[0]["attempt_no"] == 1
    assert atts2[0]["outcome"] == "ERROR"
    assert atts2[0]["worktree_path"] is None
    assert "Pre-attempt worker setup failed" in (atts2[0]["error_detail"] or "")
    assert "sk-wtsecret" not in (atts2[0]["error_detail"] or "")
    assert atts2[1]["attempt_no"] == 2
    assert atts2[1]["outcome"] == "OK"
    assert atts2[1]["error_detail"] is None
    branch_check = subprocess.run(
        ["git", "-C", str(repo), "show-ref", "--verify", f"refs/heads/{partial_branch_name}"],
        capture_output=True, text=True, check=False,
    )
    assert branch_check.returncode != 0, f"Partial branch {partial_branch_name} should be cleaned"

    # 3) _abort_and_finalize, _finalize_interrupted, _apply_cancel_to_db, _recover_aborted_coordinator_state
    async def _test_abort_paths() -> None:
        cfg = load_config(repo / ".rika")
        rika_dir = repo / ".rika"

        def _seed_running_attempt(label: str) -> tuple[str, str, int, int]:
            clean_swarm(repo)
            rid, tok, _ = prepare_swarm_start(repo, goal=label, hold_lease=True)
            assert tok is not None
            created = db.upsert_swarm_tasks(
                rid, [{"task_key": "ta", "title": label, "allowed_paths": ["src/ta.py"]}], [], lease_token=tok
            )
            tid = int(created[0]["id"])
            db.update_swarm_task(tid, status="RUNNING", assigned_agent="agy", lease_token=tok)
            aid = db.create_swarm_attempt(tid, rid, 1, "agy", "0" * 40, lease_token=tok)
            return rid, tok, tid, aid

        # 3a) _abort_and_finalize (PAUSE_IMMEDIATE)
        rid, tok, _, aid = _seed_running_attempt("abort pause immediate")
        try:
            rt = swarm_mod._SwarmRuntime(
                repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
                cfg=cfg, db=db, run_id=rid, lease_token=tok,
                wake_event=asyncio.Event(), on_event=None,
            )
            rt.abort_mode = "PAUSE_IMMEDIATE"
            await rt._abort_and_finalize()
            att = [a for a in db.list_swarm_task_attempts(rid) if a["id"] == aid][0]
            assert att["outcome"] == "INTERRUPTED"
            assert att["error_detail"] == "Paused immediately by user"
        finally:
            db.release_lease(tok)

        # 3b) _apply_cancel_to_db
        rid, tok, _, aid = _seed_running_attempt("apply cancel")
        try:
            swarm_mod._apply_cancel_to_db(repo, cfg, db, rid, tok)
            att = [a for a in db.list_swarm_task_attempts(rid) if a["id"] == aid][0]
            assert att["outcome"] == "INTERRUPTED"
            assert att["error_detail"] == "Cancelled by user"
        finally:
            db.release_lease(tok)

        # 3c) _finalize_interrupted
        rid, tok, _, aid = _seed_running_attempt("finalize interrupted")
        try:
            rt = swarm_mod._SwarmRuntime(
                repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
                cfg=cfg, db=db, run_id=rid, lease_token=tok,
                wake_event=asyncio.Event(), on_event=None,
            )
            await rt._finalize_interrupted("Hit wall limit sk-wall999")
            att = [a for a in db.list_swarm_task_attempts(rid) if a["id"] == aid][0]
            assert att["outcome"] == "INTERRUPTED"
            assert att["error_detail"] is not None
            assert "Hit wall limit" in att["error_detail"]
            assert "sk-wall999" not in att["error_detail"]
        finally:
            db.release_lease(tok)

        # 3d) _recover_aborted_coordinator_state (lease-held path)
        rid, tok, _, aid = _seed_running_attempt("recover aborted")
        try:
            swarm_mod._recover_aborted_coordinator_state(
                repo_root=repo, rika_dir=rika_dir, db=db, cfg=cfg, run_id=rid,
                lease_token=tok, exc=RuntimeError("boom sk-recov999"), skip_git_recovery=True,
            )
            att = [a for a in db.list_swarm_task_attempts(rid) if a["id"] == aid][0]
            assert att["outcome"] == "INTERRUPTED"
            assert att["error_detail"] is not None
            assert "boom" in att["error_detail"]
            assert "sk-recov999" not in att["error_detail"]
        finally:
            db.release_lease(tok)

    asyncio.run(_test_abort_paths())


def test_swarm_worktree_lock_serialization_teardown_sla_and_orphan_branch_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(
        repo,
        lambda c: (
            setattr(c.swarm, "orchestrator_agent", "agy"),
            setattr(c.swarm, "verifier_agent", "codex"),
            setattr(c.swarm, "max_total_workers", 2),
            setattr(c.swarm, "max_concurrent_per_cli", 2),
            setattr(c.bakeoff, "test_cmd", []),
        ),
    )
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Parallel workers serialize worktree add/remove under worktree_lock (never overlapping, never under merge_lock)
    orig_run_git_async = swarm_mod.worktrees.run_git_async
    active_wt_ops = 0
    max_wt_ops = 0
    wt_ops_seen = 0
    merge_lock_held_during_wt: list[bool] = []
    runtime_ref: list[Any] = []
    orig_init = swarm_mod._SwarmRuntime.__init__

    def _capture_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_init(self, *args, **kwargs)
        runtime_ref.append(self)

    monkeypatch.setattr(swarm_mod._SwarmRuntime, "__init__", _capture_init)

    async def _spy_git_async(cwd: Path, args: list[str], **kwargs: Any) -> Any:
        nonlocal active_wt_ops, max_wt_ops, wt_ops_seen
        is_wt_op = bool(args) and args[0] == "worktree" and len(args) >= 2 and args[1] in ("add", "remove")
        if is_wt_op:
            wt_ops_seen += 1
            active_wt_ops += 1
            max_wt_ops = max(max_wt_ops, active_wt_ops)
            if runtime_ref:
                merge_lock_held_during_wt.append(runtime_ref[-1].merge_lock.locked())
            try:
                await asyncio.sleep(0.05)
                return await orig_run_git_async(cwd, args, **kwargs)
            finally:
                active_wt_ops -= 1
        return await orig_run_git_async(cwd, args, **kwargs)

    orch_calls = 0

    class _ParallelWtAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(
            self,
            prompt: str,
            cwd: Path,
            staging_dir: Path,
            stream_log_path: Path,
            mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
            session_id: str | None = None,
            timeout_sec: int = 300,
            env: dict[str, str] | None = None,
            on_event: Any = None,
            on_spawn: Any = None,
            task_id: int | None = None,
            role: Literal["orchestrator", "worker", "verifier"] | None = None,
        ) -> TurnResult:
            nonlocal orch_calls
            del prompt, stream_log_path, session_id, timeout_sec, env, on_event, on_spawn
            if role == "orchestrator":
                orch_calls += 1
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Two parallel tasks",
                        "tasks": [
                            {"key": "p1", "title": "Task P1", "allowed_paths": ["src/p1.py"]},
                            {"key": "p2", "title": "Task P2", "allowed_paths": ["src/p2.py"]},
                        ],
                    }
                    if orch_calls == 1
                    else {"action": "FINISH", "summary": "Both merged"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                await asyncio.sleep(0.05)
                assert task_id is not None
                task_row = db.get_swarm_task(task_id)
                assert task_row is not None
                rel_path = str(task_row["allowed_paths"][0])
                (cwd / rel_path).write_text("VAL = 1\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "OK"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _spy_git_async)
    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_ParallelWtAdapter(n), n) for n in ready},
    )
    par_sum = start_swarm(repo, goal="Serialize worktree ops")
    monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", orig_run_git_async)
    monkeypatch.setattr(swarm_mod._SwarmRuntime, "__init__", orig_init)
    assert par_sum.status == "COMPLETED"
    assert par_sum.finished_tasks == 2
    assert isinstance(runtime_ref[-1].worktree_lock, asyncio.Lock)
    assert runtime_ref[-1].worktree_lock is not runtime_ref[-1].merge_lock
    assert wt_ops_seen >= 4
    assert max_wt_ops <= 1
    assert merge_lock_held_during_wt and not any(merge_lock_held_during_wt)

    # 2) Teardown skip does not block _run_task_pipeline() finally: & releases cli_count/slot synchronously
    # 3) reconcile_swarm_git_recovery() prunes orphaned t*_a* branches while preserving integration
    # 4) _effective_worker_agents() honors run_excluded_workers with fallback
    async def _test_teardown_orphan_and_effective_workers() -> None:
        clean_swarm(repo)
        cfg = load_config(repo / ".rika")
        rika_dir = repo / ".rika"
        rid, tok, _ = prepare_swarm_start(repo, goal="Teardown & orphan branches", hold_lease=True)
        assert tok is not None
        try:
            rt = swarm_mod._SwarmRuntime(
                repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
                cfg=cfg, db=db, run_id=rid, lease_token=tok,
                wake_event=asyncio.Event(), on_event=None,
            )
            # _effective_worker_agents() unit assertions
            assert rt._effective_worker_agents() == ["agy", "codex", "claude"]
            rt.run_excluded_workers = {"agy", "codex"}
            assert rt._effective_worker_agents() == ["claude"]
            rt.run_excluded_workers = {"agy", "codex", "claude"}
            assert rt._effective_worker_agents() == ["agy", "codex", "claude"]
            orig_enabled = {k: v.enabled for k, v in rt.cfg.agents.items()}
            for prof in rt.cfg.agents.values():
                prof.enabled = False
            assert rt._effective_worker_agents() == []
            for k, v in orig_enabled.items():
                rt.cfg.agents[k].enabled = v
            rt.run_excluded_workers = set()

            # Teardown skip test: acquire worktree_lock and trigger abort after worktree add,
            # verifying finally: releases cli_count/slot synchronously without blocking on the
            # contended lock and makes zero cleanup git calls.
            created = db.upsert_swarm_tasks(
                rid, [{"task_key": "ts", "title": "Skip cleanup", "allowed_paths": ["src/ts.py"]}], [], lease_token=tok
            )
            tid = int(created[0]["id"])
            db.update_swarm_task(tid, status="RUNNING", assigned_agent="agy", lease_token=tok)
            slot = rt.slot_queue.get_nowait()
            rt.active_cli_counts["agy"] = 1
            git_cleanup_calls: list[list[str]] = []
            abort_ts: list[float] = []

            class _AbortAfterStartAdapter:
                def __init__(self, name: str) -> None:
                    self.agent_name = name

                async def run_turn(self, *args: Any, **kwargs: Any) -> TurnResult:
                    del args, kwargs
                    await rt.worktree_lock.acquire()
                    rt.abort_mode = "PAUSE_IMMEDIATE"
                    abort_ts.append(time.monotonic())
                    return TurnResult(
                        status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                        stderr_snippet="", cooldown_sec=None, duration_ms=5,
                    )

            rt.adapters = {n: (_AbortAfterStartAdapter(n), n) for n in rt.adapters}

            async def _spy_cleanup(cwd: Path, args: list[str], **kwargs: Any) -> Any:
                if args and args[0] in ("worktree", "branch"):
                    git_cleanup_calls.append(list(args))
                return await orig_run_git_async(cwd, args, **kwargs)

            monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _spy_cleanup)
            try:
                await asyncio.wait_for(rt._run_task_pipeline(tid, "agy", slot), timeout=5.0)
                assert abort_ts and rt.worktree_lock.locked()
                assert time.monotonic() - abort_ts[0] < 0.25
            finally:
                if rt.worktree_lock.locked():
                    rt.worktree_lock.release()
                monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", orig_run_git_async)
            assert rt.active_cli_counts["agy"] == 0
            assert not rt.slot_queue.empty()
            # Only the initial worktree add ran; remove/prune/branch -D were skipped!
            assert [c[:2] for c in git_cleanup_calls] == [["worktree", "add"]]

            # Junction cleanup regression test: finally: delegates to worktrees._unlink_symlink_or_junction()
            # (never calling shutil.rmtree() on a junction), and _unlink_symlink_or_junction() falls back
            # to rmdir() when Path.unlink() raises PermissionError on a Windows NTFS directory junction.
            rt.abort_mode = None
            rt._aborted_cleanup = False
            junc_dir = tmp_path / "fake_junction"
            junc_dir.mkdir(parents=True, exist_ok=True)
            unlinked_paths: list[Path] = []
            orig_unlink_helper = swarm_mod.worktrees._unlink_symlink_or_junction
            orig_path_unlink = Path.unlink
            orig_rmtree = swarm_mod.shutil.rmtree
            rmtree_calls: list[Any] = []

            def _deny_dir_unlink(self: Path, missing_ok: bool = False) -> None:
                if self == junc_dir:
                    raise PermissionError("Windows junction unlink denied")
                orig_path_unlink(self, missing_ok=missing_ok)

            monkeypatch.setattr(Path, "unlink", _deny_dir_unlink)
            orig_unlink_helper(junc_dir)
            monkeypatch.setattr(Path, "unlink", orig_path_unlink)
            assert not junc_dir.exists()

            created_j = db.upsert_swarm_tasks(
                rid, [{"task_key": "tj", "title": "Junction cleanup", "allowed_paths": ["src/tj.py"]}], [], lease_token=tok
            )
            tid_j = int(created_j[0]["id"])
            db.update_swarm_task(tid_j, status="RUNNING", assigned_agent="agy", lease_token=tok)
            slot_j = rt.slot_queue.get_nowait()
            rt.active_cli_counts["agy"] = 1
            junc_created_path: list[Path] = []

            async def _plant_junction_and_fail(cwd: Path, args: list[str], **kwargs: Any) -> Any:
                if len(args) >= 5 and args[:3] == ["worktree", "add", "-b"]:
                    wt_dest = Path(args[4])
                    junc_created_path.append(wt_dest)
                    return subprocess.CompletedProcess(
                        args=["git", *args], returncode=1, stdout="", stderr="junction test fail"
                    )
                return await orig_run_git_async(cwd, args, **kwargs)

            orig_is_link = swarm_mod.is_link_or_junction
            monkeypatch.setattr(
                swarm_mod,
                "is_link_or_junction",
                lambda p: True if junc_created_path and Path(p) == junc_created_path[0] else orig_is_link(p),
            )
            monkeypatch.setattr(
                swarm_mod.worktrees,
                "_unlink_symlink_or_junction",
                lambda p: unlinked_paths.append(Path(p)),
            )
            monkeypatch.setattr(
                swarm_mod.shutil,
                "rmtree",
                lambda p, *a, **kw: (rmtree_calls.append(Path(p)), orig_rmtree(p, *a, **kw))[1],
            )
            monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", _plant_junction_and_fail)
            try:
                await asyncio.wait_for(rt._run_task_pipeline(tid_j, "agy", slot_j), timeout=5.0)
            finally:
                monkeypatch.setattr(swarm_mod.worktrees, "run_git_async", orig_run_git_async)
                monkeypatch.setattr(swarm_mod, "is_link_or_junction", orig_is_link)
                monkeypatch.setattr(swarm_mod.worktrees, "_unlink_symlink_or_junction", orig_unlink_helper)
                monkeypatch.setattr(swarm_mod.shutil, "rmtree", orig_rmtree)
            assert len(junc_created_path) == 1
            assert unlinked_paths == [junc_created_path[0]]
            assert rmtree_calls == []
            assert rt.active_cli_counts["agy"] == 0

            # Orphan branch recovery: prune t1_a1 while preserving integration
            orphan_branch = f"rika/swarm/{rid}/t1_a1"
            int_branch = f"rika/swarm/{rid}/integration"
            _git(repo, "branch", orphan_branch, rt.run_base_commit)
            assert (
                subprocess.run(
                    ["git", "-C", str(repo), "show-ref", "--verify", f"refs/heads/{orphan_branch}"],
                    capture_output=True, check=False,
                ).returncode
                == 0
            )
            swarm_mod.reconcile_swarm_git_recovery(repo, cfg, db, lease_token=tok)
            assert (
                subprocess.run(
                    ["git", "-C", str(repo), "show-ref", "--verify", f"refs/heads/{orphan_branch}"],
                    capture_output=True, check=False,
                ).returncode
                != 0
            )
            assert (
                subprocess.run(
                    ["git", "-C", str(repo), "show-ref", "--verify", f"refs/heads/{int_branch}"],
                    capture_output=True, check=False,
                ).returncode
                == 0
            )
        finally:
            db.release_lease(tok)

    asyncio.run(_test_teardown_orphan_and_effective_workers())



