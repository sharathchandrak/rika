"""Tests for shared git, worktree, verification check, and process-tracker primitives."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from rika.adapters import StreamEvent
from rika.blackboard import get_staging_root, init_blackboard
from rika.db import Database, LeaseError
from rika.proc import get_process_create_time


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


def _init_git_repo_with_commit(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Rika Test")
    _git(repo, "config", "user.email", "rika-test@example.com")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "--verify", "HEAD").strip()


def _setup_cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    return cache_dir


def test_worktrees_cleanup_excludes_swarm_branches_and_retries_windows_ebusy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.worktrees import cleanup_rika_branches, remove_worktree_entry

    deleted: list[str] = []

    def _fake_git(cwd: Path, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args == ["branch", "--show-current"]:
            return subprocess.CompletedProcess(["git", *args], 0, "main\n", "")
        if args[:2] == ["branch", "--list"]:
            return subprocess.CompletedProcess(
                ["git", *args],
                0,
                "  rika/run1/agy\n  rika/swarm/sw1/integration\n  rika/swarm/sw1/t1_a1\n",
                "",
            )
        if args[:2] == ["branch", "-D"]:
            deleted.append(args[2])
            return subprocess.CompletedProcess(["git", *args], 0, "", "")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    warnings: list[str] = []
    removed = cleanup_rika_branches(
        tmp_path,
        ["rika/run1/agy", "rika/swarm/sw1/integration", "rika/swarm/sw1/t1_a1"],
        warnings,
        run_git_fn=_fake_git,
    )
    assert removed == 1
    assert deleted == ["rika/run1/agy"]
    assert warnings == []

    # Windows EBUSY/PermissionError retry removes worktree once transient lock clears
    wt_dir = tmp_path / "wt_run" / "agy"
    wt_dir.mkdir(parents=True)
    attempts = 0
    orig_rmtree = shutil.rmtree

    def _flaky_rmtree(path: Path, *args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError(32, "EBUSY")
        orig_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _flaky_rmtree)
    warn_rm: list[str] = []
    assert (
        remove_worktree_entry(
            tmp_path,
            wt_dir,
            "wt_run",
            warn_rm,
            run_git_fn=lambda *a, **kw: subprocess.CompletedProcess(["git"], 1, "", "locked"),
            retries=3,
            retry_delay_sec=0.01,
        )
        is True
    )
    assert attempts == 2
    assert not wt_dir.exists()
    assert warn_rm == []


def test_worktrees_open_and_lease_room_detects_live_swarm_lease_and_preserves_cause(
    tmp_path: Path,
) -> None:
    from rika.worktrees import WorktreeOpError, open_and_lease_room

    class CustomOpError(RuntimeError):
        pass

    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(WorktreeOpError, match="not initialized"):
        open_and_lease_room(repo, "clean")

    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    pid = os.getpid()
    ct = get_process_create_time(pid)

    swarm_tok = db.acquire_lease("swarm", pid, ct, ttl_sec=60)
    with pytest.raises(WorktreeOpError, match="(?i)swarm") as exc_swarm:
        open_and_lease_room(repo, "clean")
    assert "Cannot run 'clean' while a swarm run is active" in str(exc_swarm.value)
    assert isinstance(exc_swarm.value.__cause__, LeaseError)

    with pytest.raises(CustomOpError, match="Busy swarm on bakeoff") as exc_custom:
        open_and_lease_room(
            repo,
            "bakeoff",
            error_cls=CustomOpError,
            on_live_swarm_lease="Busy swarm on {cmd}",
        )
    assert isinstance(exc_custom.value.__cause__, LeaseError)
    db.release_lease(swarm_tok)

    council_tok = db.acquire_lease("council", pid, ct, ttl_sec=60)
    with pytest.raises(WorktreeOpError, match="Could not acquire domain lease") as exc_council:
        open_and_lease_room(repo, "bakeoff")
    assert "swarm" not in str(exc_council.value).lower()
    assert isinstance(exc_council.value.__cause__, LeaseError)
    db.release_lease(council_tok)

    opened_repo, rika_dir, opened_db, leased_tok = open_and_lease_room(repo, "bakeoff")
    try:
        assert opened_repo == repo
        assert rika_dir == repo / ".rika"
        assert opened_db.is_lease_active()
    finally:
        opened_db.release_lease(leased_tok)


def test_worktrees_run_verification_checks_parallel_no_lock_and_unsets_rika_nested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.worktrees import run_verification_checks

    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)

    monkeypatch.setenv("RIKA_NESTED", "1")
    barrier_dir = tmp_path / "barrier"
    barrier_dir.mkdir()
    parallel_check = tmp_path / "parallel_check.py"
    parallel_check.write_text(
        f"""
import os, sys, time
from pathlib import Path

assert "RIKA_NESTED" not in os.environ, "RIKA_NESTED should be unset"
bdir = Path({repr(str(barrier_dir))})
slot = os.environ["SLOT"]
(bdir / f"started_{{slot}}").write_text("1", encoding="utf-8")
other = "1" if slot == "0" else "0"
deadline = time.monotonic() + 5.0
while time.monotonic() < deadline:
    if (bdir / f"started_{{other}}").exists():
        print(f"slot {{slot}} ok")
        sys.exit(0)
    time.sleep(0.02)
print("checks serialized instead of parallel!", file=sys.stderr)
sys.exit(1)
""",
        encoding="utf-8",
    )

    events_slot0: list[StreamEvent] = []

    async def _run_both() -> tuple[Any, Any]:
        return await asyncio.gather(
            run_verification_checks(
                cwd=repo,
                agent_name="worker-1",
                stream_log_path=None,
                lint_cmd=None,
                test_cmd=[sys.executable, str(parallel_check)],
                check_timeout_sec=10.0,
                slot_env={"SLOT": "0"},
                check_lock=None,
                db=db,
                lease_token=tok,
                command="swarm",
                unset_env=("RIKA_NESTED",),
                on_event=events_slot0.append,
            ),
            run_verification_checks(
                cwd=repo,
                agent_name="worker-2",
                stream_log_path=None,
                lint_cmd=None,
                test_cmd=[sys.executable, str(parallel_check)],
                check_timeout_sec=10.0,
                slot_env={"SLOT": "1"},
                check_lock=None,
                db=db,
                lease_token=tok,
                command="swarm",
                unset_env=("RIKA_NESTED",),
            ),
        )

    try:
        res0, res1 = asyncio.run(_run_both())
    finally:
        db.release_lease(tok)

    assert res0[0] == "PASSED" and res0[1] == 0
    assert res1[0] == "PASSED" and res1[1] == 0
    assert [(ev.activity, ev.sub_activity) for ev in events_slot0] == [("testing", "test")]


def test_worktrees_create_and_rollback_candidate_worktrees_and_run_git_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.worktrees import (
        WorktreeOpError,
        create_candidate_worktrees,
        rollback_created_worktrees,
        run_git,
    )

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    base_commit = _init_git_repo_with_commit(repo)
    wt_base = tmp_path / "wt_base"
    wt_base.mkdir(parents=True)

    # Path containment rejects traversal before invoking git worktree add
    with pytest.raises(WorktreeOpError, match="escapes"):
        create_candidate_worktrees(
            repo,
            wt_base,
            ["../../escape"],
            run_id="run-escape",
            base_commit=base_commit,
        )
    assert not (wt_base.parent / "escape").exists()

    # Partial git worktree add failure rolls back first worktree & branch cleanly
    add_count = 0

    def _fail_second(cwd: Path, args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        nonlocal add_count
        if args[:2] == ["worktree", "add"]:
            add_count += 1
            if add_count == 2:
                return subprocess.CompletedProcess(["git", *args], 128, "", "boom")
        return run_git(cwd, args, env=env)

    with pytest.raises(WorktreeOpError, match="git worktree add failed"):
        create_candidate_worktrees(
            repo,
            wt_base,
            ["agy", "codex"],
            run_id="run-partial",
            base_commit=base_commit,
            run_git_fn=_fail_second,
        )

    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert _git(repo, "branch", "--list", "rika/*").strip() == ""
    assert not (wt_base / "run-partial").exists()

    # Successful create + explicit rollback_created_worktrees
    created = create_candidate_worktrees(
        repo,
        wt_base,
        ["agy"],
        run_id="run-ok",
        base_commit=base_commit,
    )
    assert list(created.keys()) == ["agy"]
    branch_name, wt_path = created["agy"]
    assert branch_name == "rika/run-ok/agy"
    assert wt_path.is_dir()

    warnings: list[str] = []
    rollback_created_worktrees(
        repo,
        [(branch_name, wt_path)],
        wt_base / "run-ok",
        "run-ok",
        warnings,
    )
    assert warnings == []
    assert not wt_path.exists()
    assert not (wt_base / "run-ok").exists()
    assert _git(repo, "branch", "--list", "rika/*").strip() == ""

    # run_git(text=False) returns raw bytes for -z parsing
    (repo / "untracked.txt").write_text("hi\n", encoding="utf-8")
    raw_proc = run_git(repo, ["status", "--porcelain", "-z"], text=False)
    assert raw_proc.returncode == 0
    assert isinstance(raw_proc.stdout, bytes)
    assert b"untracked.txt\x00" in raw_proc.stdout


def test_worktrees_process_tracker_and_prune_staging_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.worktrees import ProcessTracker, prune_staging_logs

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)

    # Without task_id/role: works directly against current Database.register_process signature
    tracker_plain = ProcessTracker(
        db,
        executable="python",
        agent_name="agy",
        command="bakeoff",
        lease_token=tok,
    )
    tracker_plain.on_spawn(99991, None, 1234.0)
    assert [row["pid"] for row in db.list_active_processes()] == [99991]
    tracker_plain.unregister()
    assert db.list_active_processes() == []
    db.release_lease(tok)

    # With task_id/role: forwards task_id and role only when set
    captured_calls: list[dict[str, Any]] = []

    class _FakeDB:
        def register_process(self, **kwargs: Any) -> None:
            captured_calls.append(kwargs)

        def unregister_process(self, pid: int, lease_token: str | None = None) -> None:
            captured_calls.append({"unregistered": pid, "lease_token": lease_token})

    tracker_swarm = ProcessTracker(
        _FakeDB(),  # type: ignore[arg-type]
        executable="codex",
        agent_name="codex",
        command="swarm",
        lease_token="tok-1",
        task_id=42,
        role="worker",
    )
    tracker_swarm.on_spawn(888, None, 456.0)
    tracker_swarm.unregister()
    assert captured_calls[0]["task_id"] == 42
    assert captured_calls[0]["role"] == "worker"
    assert captured_calls[1] == {"unregistered": 888, "lease_token": "tok-1"}

    # prune_staging_logs protects swarm_*.ndjson and swarm_* dirs when protect_swarm=True
    staging_root = get_staging_root(repo)
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)
    bake_log = streams_dir / "bakeoff_r1_agy.ndjson"
    swarm_log = streams_dir / "swarm_sw1_t1.ndjson"
    bake_dir = staging_root / "bakeoff_r1"
    swarm_dir = staging_root / "swarm_sw1"
    bake_dir.mkdir()
    swarm_dir.mkdir()
    bake_log.write_text("{}\n", encoding="utf-8")
    swarm_log.write_text("{}\n", encoding="utf-8")

    old_ts = time.time() - 7200
    for target in (bake_log, swarm_log, bake_dir, swarm_dir):
        os.utime(target, (old_ts, old_ts))

    warnings: list[str] = []
    pruned_protected = prune_staging_logs(repo, warnings, protect_swarm=True)
    assert pruned_protected == 2
    assert warnings == []
    assert not bake_log.exists()
    assert not bake_dir.exists()
    assert swarm_log.is_file()
    assert swarm_dir.is_dir()

    pruned_unprotected = prune_staging_logs(repo, warnings, protect_swarm=False)
    assert pruned_unprotected == 2
    assert not swarm_log.exists()
    assert not swarm_dir.exists()


def test_worktrees_git_validation_diff_cmd_failure_and_abort_on_heartbeat_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.proc import RunOutput
    from rika.worktrees import (
        WorktreeOpError,
        abort_on_heartbeat_done,
        capture_git_diff_sync,
        check_working_tree_cleanliness,
        format_cmd_failure,
        remove_worktree_entry,
        verify_git_repo_with_head,
    )

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    base_commit = _init_git_repo_with_commit(repo)

    assert verify_git_repo_with_head(repo) == base_commit
    assert check_working_tree_cleanliness(repo, base_commit, allow_dirty=False) == []

    (repo / "dirty.py").write_text("Bearer sk-secret1234\n", encoding="utf-8")
    with pytest.raises(WorktreeOpError, match="dirty"):
        check_working_tree_cleanliness(repo, base_commit, allow_dirty=False)
    dirty_warnings = check_working_tree_cleanliness(repo, base_commit, allow_dirty=True)
    assert len(dirty_warnings) == 1
    assert base_commit[:12] in dirty_warnings[0]

    ok, diff_text = capture_git_diff_sync(repo, base_commit)
    assert ok is True
    assert "dirty.py" in diff_text

    # format_cmd_failure handles OSError, timeout with integer display, and non-zero exit with redaction
    assert "sk-errsecret" not in format_cmd_failure(
        "lint_cmd", exc=OSError("missing sk-errsecret")
    )
    timeout_msg = format_cmd_failure(
        "test_cmd",
        out=RunOutput(
            exit_code=None,
            timed_out=True,
            stdout="",
            stderr="stuck",
            duration_ms=1000,
            pid=100,
            pgid=None,
        ),
        timeout_sec=5.0,
    )
    assert "test_cmd timed out after 5s: stuck" == timeout_msg
    exit_msg = format_cmd_failure(
        "test_cmd",
        out=RunOutput(
            exit_code=2,
            timed_out=False,
            stdout="",
            stderr="Authorization: Bearer sk-abc12345",
            duration_ms=50,
            pid=101,
            pgid=None,
        ),
        timeout_sec=5.0,
    )
    assert "test_cmd failed (exit=2)" in exit_msg
    assert "sk-abc12345" not in exit_msg

    # abort_on_heartbeat_done cancels pending worker tasks and raises error_cls
    async def _verify_abort() -> None:
        async def _hb() -> None:
            raise LeaseError("lost")

        async def _worker() -> None:
            await asyncio.sleep(10)

        hb_task = asyncio.create_task(_hb())
        worker_task = asyncio.create_task(_worker())
        await asyncio.sleep(0)
        with pytest.raises(WorktreeOpError, match="Domain lease lost during swarm run"):
            await abort_on_heartbeat_done(
                hb_task,
                {worker_task},
                [worker_task],
                label="swarm run",
            )
        assert worker_task.cancelled()

    asyncio.run(_verify_abort())

    # remove_worktree_entry unlinks symlinks cleanly instead of calling shutil.rmtree
    target_dir = tmp_path / "real_wt_target"
    target_dir.mkdir()
    (target_dir / "keep.txt").write_text("keep", encoding="utf-8")
    link_wt = tmp_path / "wt_sym_run" / "agy"
    link_wt.parent.mkdir(parents=True)
    try:
        os.symlink(target_dir, link_wt, target_is_directory=True)
    except (OSError, NotImplementedError):
        # Fallback: simulate is_symlink() returning True on a file/dir wrapper
        link_wt.write_text("sym", encoding="utf-8")
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda p: True if p == link_wt else orig_is_symlink(p),
        )
    warn_sym: list[str] = []
    assert (
        remove_worktree_entry(
            tmp_path,
            link_wt,
            "wt_sym_run",
            warn_sym,
            run_git_fn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not call git on symlink")),
        )
        is True
    )
    assert not link_wt.exists() and not link_wt.is_symlink()
    assert (target_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert warn_sym == []


def test_diff_tree_status_paths_handles_renames_c_escapes_and_missing_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.worktrees as worktrees_mod
    from rika.worktrees import WorktreeOpError, diff_tree_status_paths, run_git

    assert diff_tree_status_paths(tmp_path, None, "abc") == []
    assert diff_tree_status_paths(tmp_path, "abc", "abc") == []

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "café file.py").write_text("q = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=tmp_path, check=True, capture_output=True)
    c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "mv", "a.py", "a_renamed.py"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "café file.py").write_text("q = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-a", "-m", "c2"], cwd=tmp_path, check=True, capture_output=True)
    c2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    statuses = diff_tree_status_paths(tmp_path, c1, c2)
    assert ("A", "a_renamed.py") in statuses or any(p == "a_renamed.py" for _, p in statuses)
    assert ("M", "café file.py") in statuses
    with pytest.raises(WorktreeOpError):
        diff_tree_status_paths(tmp_path, "0" * 40, c2)

    # Verify R*/C* 2-path NUL token consumption and quoted-filename decoding
    monkeypatch.setattr(
        worktrees_mod,
        "run_git",
        lambda cwd, args, **kw: subprocess.CompletedProcess(
            ["git", *args],
            0,
            b'R100\x00old.py\x00new_r.py\x00C100\x00src.py\x00new_c.py\x00M\x00q "file".py\x00',
            b"",
        ),
    )
    assert diff_tree_status_paths(tmp_path, c1, c2) == [
        ("R", "new_r.py"),
        ("C", "new_c.py"),
        ("M", 'q "file".py'),
    ]

    # Verify run_git(..., timeout=...) translates TimeoutExpired to WorktreeOpError
    def _raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["git", "status"], timeout=0.1)

    monkeypatch.setattr(subprocess, "run", _raise_timeout)
    with pytest.raises(WorktreeOpError, match="timed out"):
        run_git(tmp_path, ["status"], timeout=0.1)


def test_run_git_async_timeout_and_cancel_and_inspect_signature_remove(tmp_path: Path) -> None:
    from rika.worktrees import WorktreeOpError, remove_worktree_entry, run_git_async

    called: list[bool] = []

    def _no_timeout_git(cwd: Path, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "timeout" not in kwargs
        called.append(True)
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    wt = tmp_path / "wt"
    wt.mkdir()
    remove_worktree_entry(tmp_path, wt, "r1", [], run_git_fn=_no_timeout_git, git_timeout=1.5)
    assert called == [True]

    async def _run() -> None:
        res = await run_git_async(tmp_path, ["--version"], timeout=5.0)
        assert res.returncode == 0
        with pytest.raises(WorktreeOpError):
            await run_git_async(tmp_path / "nonexistent", ["status"], timeout=0.5)

    asyncio.run(_run())


def test_run_git_and_async_prepend_longpaths_only_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.worktrees as worktrees_mod
    from rika.proc import RunOutput
    from rika.worktrees import run_git, run_git_async

    seen_sync: list[list[str]] = []
    seen_async: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_sync.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    async def _fake_run_subprocess(cmd: list[str], **kwargs: Any) -> RunOutput:
        seen_async.append(list(cmd))
        return RunOutput(
            stdout="",
            stderr="",
            exit_code=0,
            timed_out=False,
            duration_ms=1,
            pid=1,
            pgid=None,
        )

    monkeypatch.setattr(worktrees_mod.subprocess, "run", _fake_run)
    monkeypatch.setattr(worktrees_mod, "run_subprocess", _fake_run_subprocess)

    monkeypatch.setattr(worktrees_mod.os, "name", "nt")
    run_git(tmp_path, ["status", "--short"])
    asyncio.run(run_git_async(tmp_path, ["status", "--short"]))
    assert seen_sync[-1] == ["git", "-c", "core.longpaths=true", "-C", str(tmp_path), "status", "--short"]
    assert seen_async[-1] == ["git", "-c", "core.longpaths=true", "-C", str(tmp_path), "status", "--short"]

    monkeypatch.setattr(worktrees_mod.os, "name", "posix")
    run_git(tmp_path, ["status", "--short"])
    asyncio.run(run_git_async(tmp_path, ["status", "--short"]))
    assert seen_sync[-1] == ["git", "-C", str(tmp_path), "status", "--short"]
    assert seen_async[-1] == ["git", "-C", str(tmp_path), "status", "--short"]


def test_run_verification_checks_on_step_output_captures_untruncated_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.worktrees as worktrees_mod
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.proc import RunOutput, get_process_create_time
    from rika.worktrees import format_cmd_failure, run_single_check_step, run_verification_checks

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        captured: list[tuple[str, str | None]] = []

        async def _fake_step(
            label: str, argv: list[str], *, on_step_output: Any = None, **kwargs: Any
        ) -> tuple[bool, int | None, str, int]:
            del argv, kwargs
            out = RunOutput(
                exit_code=1,
                timed_out=False,
                stdout=("x" * 3000) + "\nFAILED tests/test_a.py::test_1\n",
                stderr="",
                duration_ms=5,
                pid=1,
                pgid=None,
            )
            if on_step_output:
                on_step_output(label, out)
            return (False, 1, f"{label} failed", 5)

        async def _run() -> None:
            await run_verification_checks(
                cwd=tmp_path,
                agent_name="codex",
                stream_log_path=None,
                lint_cmd=None,
                test_cmd=["pytest"],
                check_timeout_sec=10.0,
                slot_env={},
                check_lock=None,
                db=db,
                lease_token=token,
                check_step_fn=_fake_step,
                on_step_output=lambda lbl, out: captured.append(
                    (lbl, out.stdout if out else None)
                ),
            )
            assert captured and "FAILED tests/test_a.py::test_1" in (captured[0][1] or "")

            # Direct run_single_check_step contract: omitted on pass, RunOutput on fail, None on OSError
            direct_calls: list[tuple[str, RunOutput | None]] = []

            async def _fake_subproc_ok(*args: Any, **kwargs: Any) -> RunOutput:
                return RunOutput(
                    exit_code=0, timed_out=False, stdout="ok", stderr="", duration_ms=2, pid=1, pgid=None
                )

            monkeypatch.setattr(worktrees_mod, "run_tracked_subprocess", _fake_subproc_ok)
            ok_pass, _, _, _ = await run_single_check_step(
                "lint_cmd",
                ["ruff"],
                cwd=tmp_path,
                agent_name="codex",
                stream_log_path=None,
                timeout_sec=10.0,
                slot_env={},
                db=db,
                lease_token=token,
                on_step_output=lambda lbl, out: direct_calls.append((lbl, out)),
            )
            assert ok_pass is True and direct_calls == []

            async def _fake_subproc_fail(*args: Any, **kwargs: Any) -> RunOutput:
                return RunOutput(
                    exit_code=1,
                    timed_out=False,
                    stdout="FAILED tests/test_early.py::test_head\n" + ("y" * 2500) + "\nFAILED tests/test_b.py::test_2\n",
                    stderr="",
                    duration_ms=3,
                    pid=1,
                    pgid=None,
                )

            monkeypatch.setattr(worktrees_mod, "run_tracked_subprocess", _fake_subproc_fail)
            ok_fail, _, summary_fail, _ = await run_single_check_step(
                "test_cmd",
                ["pytest"],
                cwd=tmp_path,
                agent_name="codex",
                stream_log_path=None,
                timeout_sec=10.0,
                slot_env={},
                db=db,
                lease_token=token,
                on_step_output=lambda lbl, out: direct_calls.append((lbl, out)),
            )
            assert ok_fail is False
            assert len(direct_calls) == 1 and direct_calls[0][1] is not None
            assert "FAILED tests/test_early.py::test_head" in direct_calls[0][1].stdout
            assert "FAILED tests/test_b.py::test_2" in direct_calls[0][1].stdout
            assert "FAILED tests/test_early.py::test_head" not in summary_fail
            assert len(format_cmd_failure("test_cmd", out=direct_calls[0][1], timeout_sec=10.0)) <= 600

            async def _fake_subproc_oserror(*args: Any, **kwargs: Any) -> RunOutput:
                raise FileNotFoundError("no such binary")

            monkeypatch.setattr(worktrees_mod, "run_tracked_subprocess", _fake_subproc_oserror)
            ok_err, _, _, _ = await run_single_check_step(
                "test_cmd",
                ["missing-bin"],
                cwd=tmp_path,
                agent_name="codex",
                stream_log_path=None,
                timeout_sec=10.0,
                slot_env={},
                db=db,
                lease_token=token,
                on_step_output=lambda lbl, out: direct_calls.append((lbl, out)),
            )
            assert ok_err is False
            assert len(direct_calls) == 2 and direct_calls[1] == ("test_cmd", None)

        asyncio.run(_run())
    finally:
        db.release_lease(token)




