"""Tests for cross-platform async subprocess runner and process-tree cleanup."""

from __future__ import annotations

import asyncio
import gc
import os
import subprocess
import sys
import warnings
from pathlib import Path

import psutil
import pytest

from rika.proc import (
    RunOutput,
    get_process_create_time,
    reap_process_tree,
    run_subprocess,
)


def _read_gc_pid_line(proc: subprocess.Popen[str]) -> int:
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("GC:"):
            return int(line.split(":", 1)[1])
    raise AssertionError("Parent process did not report grandchild PID")


def test_run_subprocess_passes_bom_free_utf8_stdin(tmp_path: Path) -> None:
    code = "import sys; data = sys.stdin.buffer.read(); print(data.hex())"
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="hello — α",
            cwd=tmp_path,
            timeout_sec=10,
        )
    )
    assert isinstance(out, RunOutput)
    assert out.exit_code == 0
    assert out.timed_out is False
    assert out.pid > 0
    assert out.duration_ms >= 0
    assert not out.stdout.strip().startswith("efbbbf")
    assert bytes.fromhex(out.stdout.strip()).decode("utf-8") == "hello — α"


def test_run_subprocess_merges_env_and_respects_cwd(tmp_path: Path) -> None:
    code = (
        "import os, json; "
        "print(json.dumps({'cwd': os.getcwd(), 'val': os.environ.get('RIKA_TEST_VAR')}))"
    )
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            env={"RIKA_TEST_VAR": "alpha-42"},
        )
    )
    assert out.exit_code == 0
    import json

    payload = json.loads(out.stdout.strip())
    assert Path(payload["cwd"]).resolve() == tmp_path.resolve()
    assert payload["val"] == "alpha-42"


def test_run_subprocess_timeout_kills_grandchild_tree_without_resource_warnings(
    tmp_path: Path,
) -> None:
    parent_code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(f'GC:{child.pid}', flush=True)\n"
        "time.sleep(60)\n"
    )
    stdout_lines: list[str] = []

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        out = asyncio.run(
            run_subprocess(
                [sys.executable, "-c", parent_code],
                stdin_text="",
                cwd=tmp_path,
                timeout_sec=1.5,
                on_stdout_line=stdout_lines.append,
            )
        )
        gc.collect()

    resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert resource_warnings == [], [str(w.message) for w in resource_warnings]

    assert out.timed_out is True
    assert out.exit_code is None
    gc_lines = [line for line in stdout_lines if line.startswith("GC:")]
    assert gc_lines, f"Expected GC:<pid> in stdout, got stdout={out.stdout!r}, stderr={out.stderr!r}"
    grandchild_pid = int(gc_lines[0].split(":", 1)[1])

    assert not psutil.pid_exists(out.pid)
    assert not psutil.pid_exists(grandchild_pid)


def test_run_subprocess_callbacks_on_spawn_and_stream_lines(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "print('out-1', flush=True)\n"
        "print('out-2', flush=True)\n"
        "print('err-1', file=sys.stderr, flush=True)\n"
        "sys.exit(3)\n"
    )
    spawn_events: list[tuple[int, int | None, float | None]] = []
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            on_stdout_line=stdout_lines.append,
            on_stderr_line=stderr_lines.append,
            on_spawn=lambda pid, pgid, ct: spawn_events.append((pid, pgid, ct)),
        )
    )

    assert out.exit_code == 3
    assert out.timed_out is False
    assert len(spawn_events) == 1
    pid, pgid, ct = spawn_events[0]
    assert pid == out.pid
    assert pgid == out.pgid
    if sys.platform == "win32":
        assert pgid is None
    else:
        assert isinstance(pgid, int) and pgid > 0
    assert ct is not None and ct > 0
    assert stdout_lines == ["out-1", "out-2"]
    assert stderr_lines == ["err-1"]


def test_run_subprocess_drains_pipes_and_caps_capture(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "sys.stdout.write('A' * 10000)\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('B' * 10000)\n"
        "sys.stderr.flush()\n"
    )
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            max_capture_bytes=256,
        )
    )
    assert out.exit_code == 0
    assert len(out.stdout.encode("utf-8")) == 256
    assert len(out.stderr.encode("utf-8")) == 256
    assert out.stdout == "A" * 256
    assert out.stderr == "B" * 256


def test_reap_process_tree_refuses_self_nonexistent_and_create_time_mismatch(
    tmp_path: Path,
) -> None:
    self_ct = get_process_create_time(os.getpid())
    assert self_ct is not None
    assert reap_process_tree(os.getpid(), None, self_ct) is False
    assert reap_process_tree(0, None, None) is False
    assert reap_process_tree(-42, None, None) is False
    assert reap_process_tree(99999999, None, 123.0) is False
    assert get_process_create_time(-1) is None

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=tmp_path,
    )
    try:
        actual_ct = get_process_create_time(proc.pid)
        assert actual_ct is not None
        assert reap_process_tree(proc.pid, None, actual_ct + 10.0) is False
        assert psutil.pid_exists(proc.pid)

        assert reap_process_tree(proc.pid, None, actual_ct) is True
        proc.wait(timeout=5)
        assert not psutil.pid_exists(proc.pid)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_reap_process_tree_kills_parent_and_grandchild(tmp_path: Path) -> None:
    parent_code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(f'GC:{child.pid}', flush=True)\n"
        "time.sleep(60)\n"
    )
    popen_kwargs: dict[str, object] = {
        "cwd": tmp_path,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen([sys.executable, "-c", parent_code], **popen_kwargs)  # type: ignore[arg-type]
    grandchild_pid: int | None = None
    try:
        grandchild_pid = _read_gc_pid_line(proc)
        pgid = None if sys.platform == "win32" else os.getpgid(proc.pid)
        ct = get_process_create_time(proc.pid)
        assert ct is not None
        assert reap_process_tree(proc.pid, pgid, ct) is True
        proc.wait(timeout=5)
        assert not psutil.pid_exists(proc.pid)
        assert not psutil.pid_exists(grandchild_pid)
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if grandchild_pid is not None and psutil.pid_exists(grandchild_pid):
            psutil.Process(grandchild_pid).kill()


def test_run_subprocess_large_stdin_and_zero_capture_limit(tmp_path: Path) -> None:
    payload = ("line-" + ("x" * 100) + "\n") * 2500  # ~265 KiB
    code = (
        "import hashlib, sys; "
        "data = sys.stdin.buffer.read(); "
        "print(hashlib.sha256(data).hexdigest())"
    )
    import hashlib

    expected_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text=payload,
            cwd=tmp_path,
            timeout_sec=10,
        )
    )
    assert out.exit_code == 0
    assert out.stdout.strip() == expected_sha

    out_zero = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", "print('hello'); import sys; print('err', file=sys.stderr)"],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            max_capture_bytes=0,
        )
    )
    assert out_zero.exit_code == 0
    assert out_zero.stdout == ""
    assert out_zero.stderr == ""


def test_run_subprocess_cancellation_kills_child_without_warnings(tmp_path: Path) -> None:
    spawned_pids: list[int] = []

    async def _run_and_cancel() -> None:
        task = asyncio.create_task(
            run_subprocess(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin_text="",
                cwd=tmp_path,
                timeout_sec=30,
                on_spawn=lambda pid, _pgid, _ct: spawned_pids.append(pid),
            )
        )
        while not spawned_pids:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        asyncio.run(_run_and_cancel())
        gc.collect()

    resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert resource_warnings == [], [str(w.message) for w in resource_warnings]
    assert len(spawned_pids) == 1
    assert not psutil.pid_exists(spawned_pids[0])


def test_terminate_posix_group_escalates_when_leader_exited_and_group_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal
    from types import SimpleNamespace
    import rika.proc as proc_mod

    calls: list[tuple[int, int]] = []
    group_alive = True

    def fake_killpg(pgid_arg: int, sig: int) -> None:
        nonlocal group_alive
        calls.append((pgid_arg, sig))
        if sig == 0:
            if not group_alive:
                raise ProcessLookupError
            return
        if sig == 9:
            group_alive = False

    monkeypatch.setattr(os, "killpg", fake_killpg, raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(proc_mod, "_POSIX_TERM_GRACE_SEC", 0.05)

    async def _exercise() -> None:
        wait_task: asyncio.Task[int] = asyncio.create_task(asyncio.sleep(0, result=0))
        await wait_task
        assert wait_task.done()

        pipe_task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(10))
        dummy_proc = SimpleNamespace(terminate=lambda: None, kill=lambda: None)
        try:
            await proc_mod._terminate_posix_group(
                dummy_proc,  # type: ignore[arg-type]
                4242,
                wait_task,
                [pipe_task],
            )
        finally:
            pipe_task.cancel()
            await asyncio.gather(pipe_task, return_exceptions=True)

    asyncio.run(_exercise())

    assert calls[0] == (4242, signal.SIGTERM)
    assert (4242, 0) in calls
    assert calls[-1] == (4242, 9)
    assert group_alive is False


def test_run_subprocess_posix_finally_kills_surviving_pgid_on_cancel_after_leader_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal
    import rika.proc as proc_mod

    calls: list[tuple[int, int]] = []
    group_alive = True

    def fake_killpg(pgid_arg: int, sig: int) -> None:
        nonlocal group_alive
        calls.append((pgid_arg, sig))
        if sig == 0:
            if not group_alive:
                raise ProcessLookupError
            return
        if sig == 9:
            group_alive = False

    class _FakeStream:
        async def read(self, _n: int) -> bytes:
            await asyncio.sleep(10)
            return b""

    class _FakeProc:
        pid = 5150
        returncode = 0
        stdin = None
        stdout = _FakeStream()
        stderr = None

        async def wait(self) -> int:
            return 0

    async def _fake_create_subprocess_exec(*_args: object, **_kwargs: object) -> _FakeProc:
        return _FakeProc()

    monkeypatch.setattr(proc_mod.sys, "platform", "linux")
    monkeypatch.setattr(os, "killpg", fake_killpg, raising=False)
    monkeypatch.setattr(os, "getpgid", lambda _pid: 5150, raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(proc_mod, "_POSIX_TERM_GRACE_SEC", 0.05)
    monkeypatch.setattr(proc_mod, "get_process_create_time", lambda _pid: 100.0)
    monkeypatch.setattr(
        proc_mod.asyncio, "create_subprocess_exec", _fake_create_subprocess_exec
    )

    async def _run_and_cancel() -> None:
        task = asyncio.create_task(
            run_subprocess(
                ["fake-bin"],
                stdin_text="",
                cwd=tmp_path,
                timeout_sec=10,
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())

    assert (5150, signal.SIGTERM) in calls
    assert (5150, 9) in calls
    assert group_alive is False


def test_run_subprocess_callback_exception_raises_immediately_and_kills_child(
    tmp_path: Path,
) -> None:
    import time

    spawned_pids: list[int] = []

    def _raising_stdout(_line: str) -> None:
        raise RuntimeError("boom")

    code = "import time; print('ready', flush=True); time.sleep(30)"
    start = time.monotonic()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(
                run_subprocess(
                    [sys.executable, "-c", code],
                    stdin_text="",
                    cwd=tmp_path,
                    timeout_sec=10,
                    on_stdout_line=_raising_stdout,
                    on_spawn=lambda pid, _pgid, _ct: spawned_pids.append(pid),
                )
            )
        gc.collect()

    elapsed = time.monotonic() - start
    assert elapsed < 3.0, f"Expected immediate failure, took {elapsed:.2f}s"
    assert len(spawned_pids) == 1
    assert not psutil.pid_exists(spawned_pids[0])
    resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert resource_warnings == [], [str(w.message) for w in resource_warnings]


def test_run_subprocess_unset_env_strips_inherited_and_passed_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setenv("RIKA_NESTED", "1")
    code = (
        "import os, json; "
        "print(json.dumps({'nested': os.environ.get('RIKA_NESTED'), 'keep': os.environ.get('KEEP_VAR')}))"
    )
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            env={"RIKA_NESTED": "1", "KEEP_VAR": "ok"},
            unset_env=("RIKA_NESTED",),
        )
    )
    assert out.exit_code == 0
    data = json.loads(out.stdout.strip())
    assert data["nested"] is None and data["keep"] == "ok"



