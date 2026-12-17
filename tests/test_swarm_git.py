"""Real-git integration tests for Swarm diff validation, trial-rebase, promote, and clean."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import pytest

from rika.adapters import TurnResult
from rika.blackboard import atomic_write_text, init_blackboard
from rika.config import load_config, save_config
from rika.db import Database
from rika.proc import get_process_create_time
from rika.swarm import (
    SwarmCleanSummary,
    SwarmError,
    SwarmPromoteResult,
    clean_swarm,
    parse_porcelain_z_paths,
    promote_swarm,
    reconcile_swarm_git_recovery,
    start_swarm,
    validate_and_commit_worker_diff,
)


def _git(repo: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        env=env,
        check=check,
    )


def _init_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    _git(repo, "add", "src/app.py", "src/other.py")
    _git(repo, "commit", "-m", "initial commit")

    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "add gitignore")
    return repo


def _create_worker_wt(repo: Path, branch: str, wt_path: Path, base_commit: str) -> Path:
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", branch, str(wt_path), base_commit)
    return wt_path


def _write_turn_artifact(staging_dir: Path, agent_name: str, content: str) -> str:
    staging_dir.mkdir(parents=True, exist_ok=True)
    out = staging_dir / f"{agent_name}_turn.md"
    atomic_write_text(out, content)
    return str(out)


def test_swarm_pretest_validation_rejects_symlinks_gitlinks_out_of_scope_and_renames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path, monkeypatch)

    # 1. parse_porcelain_z_paths returns both NEW and OLD for R/C and filters caches/bytecode
    raw = (
        b" M src/app.py\x00"
        b"R  src/new_name.py\x00src/old_name.py\x00"
        b"C  src/copy_name.py\x00src/orig_name.py\x00"
        b"?? .pytest_cache/v/cache/nodeids\x00"
        b"?? src/__pycache__/app.cpython-314.pyc\x00"
        b"?? temp.pyc\x00"
    )
    parsed = parse_porcelain_z_paths(raw)
    assert parsed == [
        "src/app.py",
        "src/new_name.py",
        "src/old_name.py",
        "src/copy_name.py",
        "src/orig_name.py",
    ]

    # Commit a pre-existing tracked 120000 symlink in HEAD so we also prove untouched HEAD symlinks never false-fail!
    blob_sha = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=b"src/app.py",
        capture_output=True,
        check=True,
    ).stdout.decode("ascii").strip()
    _git(repo, "update-index", "--add", "--cacheinfo", "120000", blob_sha, "preexisting_link")
    _git(repo, "commit", "-m", "add preexisting tracked symlink")
    start_commit = _git(repo, "rev-parse", "--verify", "HEAD").stdout.strip()

    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        wt_base = tmp_path / "wt"

        # Case A: Disobedient worker committed directly -> REDO
        wt_commit = _create_worker_wt(repo, "rika/swarm/sw-val/t1_a1", wt_base / "t1_a1", start_commit)
        (wt_commit / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(wt_commit, "add", "src/app.py")
        _git(wt_commit, "commit", "-m", "disobedient worker commit")
        res_commit = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_commit,
            start_commit=start_commit,
            allowed_paths=["src/app.py"],
            run_id="sw-val",
            task_id=1,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_commit.ok is False
        assert "git commit" in (res_commit.error or "").lower()

        # Case B: Cache-only edits (.pytest_cache / __pycache__ / *.pyc) -> empty committable diff -> REDO
        wt_empty = _create_worker_wt(repo, "rika/swarm/sw-val/t2_a1", wt_base / "t2_a1", start_commit)
        (wt_empty / ".pytest_cache").mkdir()
        (wt_empty / ".pytest_cache" / "state").write_text("x", encoding="utf-8")
        (wt_empty / "src" / "__pycache__").mkdir()
        (wt_empty / "src" / "__pycache__" / "app.cpython-314.pyc").write_bytes(b"pyc")
        (wt_empty / "extra.pyc").write_bytes(b"pyc")
        res_empty = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_empty,
            start_commit=start_commit,
            allowed_paths=["*"],
            run_id="sw-val",
            task_id=2,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_empty.ok is False

        # Case C: Rename out of allowed_paths (`R  src/allowed_new.py\0src/other.py\0`) -> rejected
        wt_ren = _create_worker_wt(repo, "rika/swarm/sw-val/t3_a1", wt_base / "t3_a1", start_commit)
        _git(wt_ren, "mv", "src/other.py", "src/allowed_new.py")
        res_ren = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_ren,
            start_commit=start_commit,
            allowed_paths=["src/allowed_new.py"],
            run_id="sw-val",
            task_id=3,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_ren.ok is False
        assert "src/other.py" in (res_ren.error or "")

        # Case D: .rika / .git modification rejected even with allowed_paths=["*"]
        wt_meta = _create_worker_wt(repo, "rika/swarm/sw-val/t4_a1", wt_base / "t4_a1", start_commit)
        (wt_meta / ".rika").mkdir(exist_ok=True)
        (wt_meta / ".rika" / "evil.txt").write_text("tamper", encoding="utf-8")
        res_meta = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_meta,
            start_commit=start_commit,
            allowed_paths=["*"],
            run_id="sw-val",
            task_id=4,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_meta.ok is False

        # Case E: Symlink (disk os.symlink when permitted + real 120000 index entry!) rejected
        wt_sym = _create_worker_wt(repo, "rika/swarm/sw-val/t5_a1", wt_base / "t5_a1", start_commit)
        try:
            os.symlink(wt_sym / "src" / "app.py", wt_sym / "src" / "bad_sym")
        except (OSError, NotImplementedError):
            _git(wt_sym, "update-index", "--add", "--cacheinfo", "120000", blob_sha, "src/bad_sym")
        res_sym = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_sym,
            start_commit=start_commit,
            allowed_paths=["src"],
            run_id="sw-val",
            task_id=5,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_sym.ok is False

        # Also always test explicit 120000 git index entry even if os.symlink succeeded above
        wt_idx_sym = _create_worker_wt(repo, "rika/swarm/sw-val/t5b_a1", wt_base / "t5b_a1", start_commit)
        _git(wt_idx_sym, "update-index", "--add", "--cacheinfo", "120000", blob_sha, "src/idx_sym")
        res_idx_sym = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_idx_sym,
            start_commit=start_commit,
            allowed_paths=["src"],
            run_id="sw-val",
            task_id=5,
            attempt_no=2,
            db=db,
            lease_token=tok,
        )
        assert res_idx_sym.ok is False

        # Case F: Nested git repo / gitlink 160000 rejected
        wt_gitlink = _create_worker_wt(repo, "rika/swarm/sw-val/t6_a1", wt_base / "t6_a1", start_commit)
        nested = wt_gitlink / "src" / "subrepo"
        nested.mkdir()
        _git(nested, "init")
        _git(nested, "config", "user.name", "Sub")
        _git(nested, "config", "user.email", "sub@example.com")
        (nested / "x.py").write_text("X=1\n", encoding="utf-8")
        _git(nested, "add", "x.py")
        _git(nested, "commit", "-m", "sub")
        res_gitlink = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_gitlink,
            start_commit=start_commit,
            allowed_paths=["src"],
            run_id="sw-val",
            task_id=6,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_gitlink.ok is False

        # Case G: Valid edit in scope + untouched HEAD 120000 symlink + secret in diff + .pytest_cache excluded from commit!
        wt_ok = _create_worker_wt(repo, "rika/swarm/sw-val/t7_a1", wt_base / "t7_a1", start_commit)
        (wt_ok / "src" / "app.py").write_text(
            "VALUE = 42\nTOKEN = 'Authorization: Bearer sk-supersecret999'\n", encoding="utf-8"
        )
        (wt_ok / ".pytest_cache").mkdir()
        (wt_ok / ".pytest_cache" / "cached").write_text("noise", encoding="utf-8")
        (wt_ok / "src" / "__pycache__").mkdir()
        (wt_ok / "src" / "__pycache__" / "app.cpython-314.pyc").write_bytes(b"pyc")
        res_ok = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_ok,
            start_commit=start_commit,
            allowed_paths=["src/app.py"],
            run_id="sw-val",
            task_id=7,
            attempt_no=1,
            db=db,
            lease_token=tok,
        )
        assert res_ok.ok is True
        assert res_ok.commit_sha is not None and res_ok.commit_sha != start_commit
        assert res_ok.diff_rel == ".rika/artifacts/swarm_sw-val_t7_a1.diff"
        committed_files = _git(wt_ok, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
        assert committed_files == ["src/app.py"]
        diff_disk = (repo / res_ok.diff_rel).read_text(encoding="utf-8")
        assert "sk-supersecret999" not in diff_disk
        assert "[REDACTED]" in diff_disk
    finally:
        db.release_lease(tok)


def test_swarm_parallel_drift_trial_rebase_conflict_and_promote_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_repo(tmp_path, monkeypatch)
    # Create shared target file that two workers will touch sequentially/conflictingly
    (repo / "src" / "shared.py").write_text("LINE1 = 'a'\nLINE2 = 'b'\n", encoding="utf-8")
    _git(repo, "add", "src/shared.py")
    _git(repo, "commit", "-m", "add shared.py")
    repo_base_commit = _git(repo, "rev-parse", "--verify", "HEAD").stdout.strip()

    check_script = tmp_path / "check_cmd.py"
    check_script.write_text(
        "import pathlib, sys; assert pathlib.Path('src/shared.py').is_file(); print('check ok')\n",
        encoding="utf-8",
    )
    bootstrap_script = tmp_path / "boot_cmd.py"
    bootstrap_script.write_text(
        "import os, pathlib; pathlib.Path('.bootstrapped').write_text(os.environ['RIKA_AGENT_SLOT'], encoding='utf-8')\n",
        encoding="utf-8",
    )

    cfg = load_config(repo / ".rika")
    cfg.swarm.orchestrator_agent = "agy"
    cfg.swarm.verifier_agent = "codex"
    cfg.swarm.max_total_workers = 2
    cfg.bakeoff.bootstrap_cmd = [sys.executable, str(bootstrap_script)]
    cfg.bakeoff.test_cmd = [sys.executable, str(check_script)]
    save_config(repo / ".rika", cfg)

    # Plan two parallel tasks: t1 edits src/shared.py, t2 edits src/app.py (with a deliberate conflict in t2 first attempt?
    # Wait: disjoint allowed_paths forbid parallel editing of the SAME file unless t2 is unlocked OR t2 creates a file
    # that t1 ALSO touched via wider allowed_paths? Let's test BOTH:
    # t1 (`src/shared.py`) and t2 (`src/shared_copy.py`) wouldn't conflict; how does parallel drift conflict occur?
    # t1 (`src/sub_a`, `depends_on=[]`), t2 (`src/shared.py`, `depends_on=["t1"]`) won't drift.
    # Drift occurs when t1 (`src`) runs first? No: if t1 (`src/shared.py`) and t2 (`src/app.py`) run in parallel:
    # t1 finishes and merges onto integration FIRST (`integration` advances!).
    # Wait: if t1 has `allowed_paths=["src/shared.py"]` and t2 has `allowed_paths=["src/app.py"]`, they cleanly trial-rebase!
    # What if t1 edits `src/shared.py` AND we inject a sequential conflict scenario or t1 (`src/pkg`) and t2 (`src/pkg/sub.py`)?
    # Disjointness blocks `src/pkg` and `src/pkg/sub.py` concurrently; however, if `t1` is `FINISHED`? No, if `t1` was already `FINISHED` before `t2` started, `t2` starts from the merged commit!
    # How CAN two workers conflict in real parallel execution?
    # Suppose `t1` (`src/a`) and `t2` (`src/b`) are disjoint, OR `t1` renames/edits `shared.txt` while `t2` edits `shared.txt`? No, allowed_paths prevents simultaneous overlap, UNLESS one task was already running off `base_commit` when another task (e.g. a fast `t1` that ran concurrently or an overridden/sequentially merged change onto integration, or `t2` started off `c0`, `t1` merged onto `integration`, and `t2` edits a file in `allowed_paths` that `t1` touched? Wait: if `t1` had `src/a` and `t2` had `src/b`, they don't overlap! If `t1` had `src/sub` and `t2` had `src/sub/child`... wait: `t1` and `t2` can't run concurrently with overlapping prefixes, EXCEPT:
    # Suppose `t1` runs and finishes? No, if `t1` finished before `t2` started, `t2` gets `t1`'s commit!
    # Wait: What if `t1` (`src/a.py`) and `t2` (`src/b.py`) run concurrently off `c0`, `t1` merges onto `integration` (`c1`), and `t2` cleanly trial-rebases onto `c1` before Tier 2!
    # AND ALSO let's directly test a conflict trial-rebase on `t3` or via `t2` when `integration` gets an external/conflicting commit while `t2` is running (e.g. `t1` had `src/app.py`? Wait: if `t1` finished `c1`, or a helper task advances `integration` on `src/app.py` while `t2` is running)!
    # Even better: inside `_ConflictAdapter`'s worker turn for `t2` (when `t2` is running off `c0` with `allowed_paths=["src/app.py"]`), `t1` (or a simulated concurrent merge on `integration` touching `src/app.py` — OR `t1` with `src/shared.py` merging cleanly while `t2` hits a conflict because `integration` advanced with a conflicting `src/app.py` line!) causes `t2`'s trial-rebase to conflict, spend `0` Tier 2 LLM calls, bounce `REDO`, and on attempt 2 (starting from the new `integration` HEAD!) `t2` succeeds!)
    tier2_calls_t2_attempt1 = 0
    orch_calls = 0

    class _GitSwarmAdapter:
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
            nonlocal tier2_calls_t2_attempt1, orch_calls
            del prompt, session_id, timeout_sec, on_event, on_spawn, stream_log_path
            if role == "orchestrator":
                orch_calls += 1
                if orch_calls == 1:
                    plan = {
                        "action": "PLAN",
                        "summary": "Parallel git tasks",
                        "tasks": [
                            {"key": "t1", "title": "Update shared", "allowed_paths": ["src/shared.py"]},
                            {"key": "t2", "title": "Update app", "allowed_paths": ["src/app.py"]},
                        ],
                    }
                else:
                    plan = {"action": "FINISH", "summary": "All git tasks done"}
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="og", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )

            if mode == "WORKTREE_WRITE":
                # Verify RIKA_AGENT_SLOT & RIKA_PORT_OFFSET + .bootstrapped from bootstrap_cmd!
                assert env is not None and "RIKA_AGENT_SLOT" in env and "RIKA_PORT_OFFSET" in env
                assert (cwd / ".bootstrapped").read_text(encoding="utf-8") == env["RIKA_AGENT_SLOT"]
                # Clean .bootstrapped? No, wait: if .bootstrapped is untracked, validate_and_commit_worker_diff
                # will check allowed_paths on .bootstrapped! Wait — real bootstrap_cmd shouldn't leave dirty untracked
                # files outside allowed_paths, OR .gitignore should ignore it! Let's remove .bootstrapped or test env via temp dir outside worktree!
                (cwd / ".bootstrapped").unlink()

                if task_id == 1:
                    (cwd / "src" / "shared.py").write_text("LINE1 = 't1'\nLINE2 = 'b'\n", encoding="utf-8")
                    await asyncio.sleep(0.02)
                else:
                    # Wait slightly so t1 merges first and advances integration_branch!
                    await asyncio.sleep(0.10)
                    current_app = (cwd / "src" / "app.py").read_text(encoding="utf-8")
                    if "CONFLICT_BASE" not in current_app:
                        # Inject a conflicting commit on integration_worktree simulating integration drift on src/app.py!
                        db = Database(repo / ".rika" / "state.sqlite")
                        run = db.get_latest_swarm_run()
                        int_wt = Path(run["integration_worktree"])
                        (int_wt / "src" / "app.py").write_text("VALUE = 'CONFLICT_BASE'\n", encoding="utf-8")
                        _git(int_wt, "add", "src/app.py")
                        _git(int_wt, "commit", "-m", "integration drift on app.py")
                        (cwd / "src" / "app.py").write_text("VALUE = 'WORKER_CONFLICT'\n", encoding="utf-8")
                    else:
                        (cwd / "src" / "app.py").write_text("VALUE = 'CONFLICT_BASE_RESOLVED'\n", encoding="utf-8")
                return TurnResult(
                    status="OK", cli_session_id=None, artifact_path=None, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )

            # Tier 2 Verifier
            if task_id == 2:
                # Must ONLY be called AFTER conflict bounce & retry (when app.py has CONFLICT_BASE_RESOLVED)!
                app_text = (cwd / "src" / "app.py").read_text(encoding="utf-8")
                if "CONFLICT_BASE_RESOLVED" not in app_text:
                    tier2_calls_t2_attempt1 += 1
            art = _write_turn_artifact(
                staging_dir,
                self.agent_name,
                '```rika-verdict\n{"verdict": "FINISHED", "summary": "Verified cleanly"}\n```',
            )
            return TurnResult(
                status="OK", cli_session_id=None, artifact_path=art, exit_code=0,
                stderr_snippet="", cooldown_sec=None, duration_ms=5,
            )

    monkeypatch.setattr(
        swarm_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_GitSwarmAdapter(n), n) for n in ready},
    )

    summary = start_swarm(repo, goal="Parallel git drift and conflict")
    assert summary.status == "COMPLETED"
    assert summary.finished_tasks == 2
    assert tier2_calls_t2_attempt1 == 0  # Conflict bounced to REDO spending 0 Tier 2 LLM calls!

    db = Database(repo / ".rika" / "state.sqlite")
    tasks = {t["task_key"]: t for t in db.list_swarm_tasks(summary.run_id)}
    assert tasks["t2"]["retry_count"] == 1
    attempts_t2 = db.list_swarm_task_attempts(summary.run_id, tasks["t2"]["id"])
    assert attempts_t2[0]["outcome"] == "CONFLICT"
    assert attempts_t2[1]["outcome"] == "OK"

    # User's repo_root checkout MUST still be untouched at repo_base_commit!
    assert _git(repo, "rev-parse", "--verify", "HEAD").stdout.strip() == repo_base_commit
    assert _git(repo, "branch", "--show-current").stdout.strip() == "main"

    # Dirty repo_root rejection on promote_swarm
    (repo / "uncommitted.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(SwarmError, match="(?i)dirty"):
        promote_swarm(repo)
    (repo / "uncommitted.txt").unlink()

    # Promote with --ff-only succeeds when main hasn't diverged
    prom_ff = promote_swarm(repo)
    assert isinstance(prom_ff, SwarmPromoteResult)
    assert prom_ff.strategy == "ff-only"
    assert prom_ff.target_branch == "main"
    assert "CONFLICT_BASE_RESOLVED" in (repo / "src" / "app.py").read_text(encoding="utf-8")
    assert db.get_swarm_run(summary.run_id)["promoted_at"] is not None

    # Test --ff-only failure + --merge success when main diverges from integration branch
    _git(repo, "reset", "--hard", repo_base_commit)
    (repo / "diverged.txt").write_text("ahead on main\n", encoding="utf-8")
    _git(repo, "add", "diverged.txt")
    _git(repo, "commit", "-m", "main moved ahead")

    with pytest.raises(SwarmError) as exc_div:
        promote_swarm(repo, merge=False)
    assert exc_div.value.status_code == 409
    assert "--merge" in str(exc_div.value)

    prom_merge = promote_swarm(repo, merge=True)
    assert prom_merge.strategy == "merge"
    assert "CONFLICT_BASE_RESOLVED" in (repo / "src" / "app.py").read_text(encoding="utf-8")
    assert (repo / "diverged.txt").is_file()

    # Test reconcile_swarm_git_recovery + clean_swarm
    run_row = db.get_swarm_run(summary.run_id)
    int_wt = Path(run_row["integration_worktree"])
    (int_wt / "leftover.txt").write_text("dirty", encoding="utf-8")
    leftover_wt = int_wt.parent / "t99_a1"
    _create_worker_wt(repo, f"rika/swarm/{summary.run_id}/t99_a1", leftover_wt, repo_base_commit)
    with db._write_tx() as conn:
        conn.execute("UPDATE swarm_runs SET status = 'INTERRUPTED' WHERE id = ?", (summary.run_id,))
    reconcile_swarm_git_recovery(repo, cfg, db)
    assert not (int_wt / "leftover.txt").exists()
    assert not leftover_wt.exists()

    cleaned = clean_swarm(repo)
    assert isinstance(cleaned, SwarmCleanSummary)
    assert cleaned.cleaned_runs >= 1
    assert not int_wt.exists()
    assert _git(repo, "branch", "--list", "rika/swarm/*").stdout.strip() == ""
    assert db.get_swarm_run(summary.run_id)["cleaned_at"] is not None


def test_swarm_clean_preserves_bakeoff_branches_and_promote_conflict_keeps_untracked_rika(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.swarm as swarm_mod

    repo = _init_repo(tmp_path, monkeypatch)
    # Remove `.rika` from `.gitignore` so `.rika/` is untracked & unignored in `repo_root`:
    # `promote_swarm` conflict recovery must NEVER wipe `.rika/state.sqlite` or untracked files via `git clean -fd`.
    (repo / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "drop .rika from gitignore")
    (repo / ".rika" / "keep_me.txt").write_text("do not wipe\n", encoding="utf-8")

    # Create a non-swarm Bake-Off branch (`rika/bk1/agy`) that clean_swarm MUST preserve!
    _git(repo, "branch", "rika/bk1/agy")

    orch_calls = 0

    class _ConflictPromoteAdapter:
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
                plan = (
                    {
                        "action": "PLAN",
                        "summary": "Modify app.py",
                        "tasks": [{"key": "t1", "title": "Update app", "allowed_paths": ["src/app.py"]}],
                    }
                    if orch_calls == 1
                    else {"action": "FINISH", "summary": "Done"}
                )
                art = _write_turn_artifact(
                    staging_dir, self.agent_name, f"```rika-swarm-plan\n{json.dumps(plan)}\n```"
                )
                return TurnResult(
                    status="OK", cli_session_id="o1", artifact_path=art, exit_code=0,
                    stderr_snippet="", cooldown_sec=None, duration_ms=5,
                )
            if mode == "WORKTREE_WRITE":
                (cwd / "src" / "app.py").write_text("VALUE = 'SWARM_CHANGE'\n", encoding="utf-8")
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
        lambda cfg, ready, **kw: {n: (_ConflictPromoteAdapter(n), n) for n in ready},
    )

    summary = start_swarm(repo, goal="Conflict promote and branch isolation")
    assert summary.status == "COMPLETED"

    # Conflicting commit on `main` touching `src/app.py`
    (repo / "src" / "app.py").write_text("VALUE = 'MAIN_CONFLICT'\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", "conflicting main change")

    with pytest.raises(SwarmError) as exc_prom:
        promote_swarm(repo, merge=True)
    assert exc_prom.value.status_code == 409
    assert "Merge conflict" in str(exc_prom.value)

    # `repo_root` merge was aborted cleanly without `git clean -fd`: untracked `.rika/` MUST survive intact!
    assert (repo / ".rika" / "state.sqlite").is_file()
    assert (repo / ".rika" / "keep_me.txt").read_text(encoding="utf-8") == "do not wipe\n"
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 'MAIN_CONFLICT'\n"
    assert "UU " not in _git(repo, "status", "--porcelain").stdout

    # `clean_swarm` deletes `rika/swarm/*` while leaving Bake-Off `rika/bk1/agy` untouched!
    cleaned = clean_swarm(repo)
    assert cleaned.cleaned_runs >= 1
    assert _git(repo, "branch", "--list", "rika/swarm/*").stdout.strip() == ""
    assert "rika/bk1/agy" in _git(repo, "branch", "--list", "rika/bk1/agy").stdout


def test_two_phase_merge_rollback_and_post_commit_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod
    from rika.blackboard import get_worktree_root
    from rika.swarm_schemas import SwarmVerdictBlock

    repo = _init_repo(tmp_path, monkeypatch)
    cfg = load_config(repo / ".rika")
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    wt_base = get_worktree_root(repo, cfg.bakeoff.worktree_root)
    int_wt = wt_base / "swarm_swm" / "integration"
    worker_wt = wt_base / "swarm_swm" / "t1_a1"
    int_wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", "rika/swarm/swm/integration", str(int_wt), base_sha)
    _git(repo, "worktree", "add", "-b", "rika/swarm/swm/t1_a1", str(worker_wt), base_sha)
    (worker_wt / "src" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    _git(worker_wt, "commit", "-a", "-m", "worker edit")

    db.create_swarm_run(
        run_id="swm", goal_md="g", base_branch="main", base_commit=base_sha,
        integration_branch="rika/swarm/swm/integration", integration_worktree=str(int_wt),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1,
        review_plan=False, lease_token=token,
    )
    t1 = db.upsert_swarm_tasks("swm", new_tasks=[{
        "task_key": "t1", "title": "T1", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["src/app.py"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    tid = int(t1["id"])
    db.update_swarm_task(tid, status="VERIFYING", lease_token=token)
    att_id = db.create_swarm_attempt(tid, "swm", 1, "codex", start_commit=base_sha, worktree_path=str(worker_wt), lease_token=token)

    runtime = swarm_mod._SwarmRuntime(
        repo_root=repo, rika_dir=repo / ".rika", real_rika=Path(os.path.realpath(repo / ".rika")),
        cfg=cfg, db=db, run_id="swm", lease_token=token, wake_event=asyncio.Event(), on_event=None,
    )
    verdict = SwarmVerdictBlock(verdict="FINISHED", summary="good")

    # Precondition finalize=False rolls integration worktree HEAD back to base_sha
    with monkeypatch.context() as mp:
        mp.setattr(db, "finalize_swarm_task_merge", lambda **kw: False)
        ok = asyncio.run(runtime._atomic_merge_under_lock(
            task_id=tid, attempt_id=att_id, attempt_no=1, retry_count=0,
            worker_wt=worker_wt, worker_branch="rika/swarm/swm/t1_a1",
            verifier_agent="agy", is_cross_cli=True, verdict=verdict,
            last_seen_int_head=base_sha, tier1_status="PASSED", tier1_summary="ok",
            diff_rel=".rika/artifacts/d.diff", slot_env={}, ver_log_path=tmp_path / "ver.log",
            diff_text="+VALUE = 99\n",
        ))
        assert ok is False
        assert _git(int_wt, "rev-parse", "HEAD").stdout.strip() == base_sha

    # Post-commit non-fatal memory error keeps merge committed and returns True
    with monkeypatch.context() as mp:
        mp.setattr(swarm_mod, "sync_memory_md", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk hiccup")))
        ok2 = asyncio.run(runtime._atomic_merge_under_lock(
            task_id=tid, attempt_id=att_id, attempt_no=1, retry_count=0,
            worker_wt=worker_wt, worker_branch="rika/swarm/swm/t1_a1",
            verifier_agent="agy", is_cross_cli=True, verdict=verdict,
            last_seen_int_head=base_sha, tier1_status="PASSED", tier1_summary="ok",
            diff_rel=".rika/artifacts/d.diff", slot_env={}, ver_log_path=tmp_path / "ver.log",
            diff_text="+VALUE = 99\n",
        ))
        assert ok2 is True
        assert db.get_swarm_task(tid)["status"] == "FINISHED"
    db.release_lease(token)


def test_validate_staged_index_checks_security_before_oos_and_exempts_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.swarm import parse_porcelain_z_paths, validate_and_commit_worker_diff

    repo = _init_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        c0 = _git(repo, "rev-parse", "HEAD").stdout.strip()

        # Pre-staged out-of-scope symlink (120000) MUST trigger security rejection even when working tree also has OOS changes
        (repo / "src" / "other.py").write_text("OTHER = 2\n", encoding="utf-8")
        blob = subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input="/etc/passwd",
            text=True,
            check=True,
            capture_output=True,
        ).stdout.strip()
        _git(repo, "update-index", "--add", "--cacheinfo", "120000", blob, "outside_link")

        res = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=repo,
            start_commit=c0,
            allowed_paths=["src/app.py"],
            run_id="r1",
            task_id=1,
            attempt_no=1,
            db=db,
            lease_token=token,
        )
        assert res.ok is False
        assert "120000" in (res.error or "") or "symlink" in (res.error or "").lower()
        assert res.violating_paths == ()
        assert res.empty_diff is False
        assert parse_porcelain_z_paths(b"?? src/__pycache__/x.pyc\x00", include_ignored=True) == [
            "src/__pycache__/x.pyc"
        ]

        # Ignored artifacts in working tree are exempt from OOS when valid in-scope edit exists,
        # while non-ignored OOS paths populate violating_paths and empty_diff=False.
        wt_base = tmp_path / "wt_exempt"
        wt_oos = _create_worker_wt(repo, "rika/swarm/r1/t2_a1", wt_base / "t2_a1", c0)
        (wt_oos / "src" / "other.py").write_text("OTHER = 3\n", encoding="utf-8")
        res_oos = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_oos,
            start_commit=c0,
            allowed_paths=["src/app.py"],
            run_id="r1",
            task_id=2,
            attempt_no=1,
            db=db,
            lease_token=token,
        )
        assert res_oos.ok is False
        assert res_oos.empty_diff is False
        assert res_oos.violating_paths == ("src/other.py",)

        wt_empty = _create_worker_wt(repo, "rika/swarm/r1/t3_a1", wt_base / "t3_a1", c0)
        (wt_empty / "src" / "__pycache__").mkdir(exist_ok=True)
        (wt_empty / "src" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
        res_empty = validate_and_commit_worker_diff(
            repo_root=repo,
            worktree_path=wt_empty,
            start_commit=c0,
            allowed_paths=["src/app.py"],
            run_id="r1",
            task_id=3,
            attempt_no=1,
            db=db,
            lease_token=token,
        )
        assert res_empty.ok is False
        assert res_empty.empty_diff is True
        assert res_empty.violating_paths == ()
    finally:
        db.release_lease(token)


