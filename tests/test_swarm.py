"""Tests for Autonomous Swarm Coordinator, Two-Tier Verifier Gate, and Human Controls."""

from __future__ import annotations

import asyncio
import json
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
        assert elapsed < 2.0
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

    orig_run_git = swarm_mod.worktrees.run_git
    worker_add_calls = 0

    def _fail_first_worker_worktree_add(cwd: Path, args: list[str], **kwargs: Any) -> Any:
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
        return orig_run_git(cwd, args, **kwargs)

    monkeypatch.setattr(swarm_mod.worktrees, "run_git", _fail_first_worker_worktree_add)
    pre_sum = start_swarm(repo, goal="Pre-attempt worktree failure requeue test")
    assert pre_sum.status == "COMPLETED"
    assert pre_sum.finished_tasks == 1
    assert worker_add_calls == 1
    tp_row = db.list_swarm_tasks(pre_sum.run_id)[0]
    assert tp_row["status"] == "FINISHED"
    assert tp_row["retry_count"] == 1
    assert len(db.list_swarm_task_attempts(pre_sum.run_id, tp_row["id"])) == 1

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

    def _always_fail_worker_worktree_add(cwd: Path, args: list[str], **kwargs: Any) -> Any:
        if len(args) >= 5 and args[:3] == ["worktree", "add", "-b"] and "/t" in args[3]:
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=1, stdout="", stderr="permanent worktree add failure"
            )
        return orig_run_git(cwd, args, **kwargs)

    monkeypatch.setattr(swarm_mod.worktrees, "run_git", _always_fail_worker_worktree_add)
    pre_unfin = start_swarm(repo, goal="Pre-attempt worktree failure terminal test")
    assert pre_unfin.status == "INTERRUPTED"
    assert "no_progress_cycle_limit" in (pre_unfin.stop_reason or "")
    tp_unfin = db.list_swarm_tasks(pre_unfin.run_id)[0]
    assert tp_unfin["status"] == "UNFINISHED"
    assert "Pre-attempt worker setup failed" in (tp_unfin["last_feedback"] or "")
    assert len(db.list_swarm_task_attempts(pre_unfin.run_id, tp_unfin["id"])) == 0
    assert not db.is_lease_active()
    monkeypatch.setattr(swarm_mod.worktrees, "run_git", orig_run_git)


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
        assert time.monotonic() - t0 < 2.0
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
        assert time.monotonic() - t1 < 2.0
        assert can_sum.status == "CANCELLED"
        assert db.list_active_processes() == []
        assert not db.is_lease_active()

    asyncio.run(_run_orch_interrupts())
