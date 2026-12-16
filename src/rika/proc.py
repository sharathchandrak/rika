"""Cross-platform async subprocess runner and PID-reuse-safe process-tree cleanup."""

from __future__ import annotations

import asyncio
import codecs
import ctypes
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

_STREAM_LIMIT = 10 * 1024 * 1024  # 10 MiB StreamReader limit
_READ_CHUNK_SIZE = 65536
_POSIX_TERM_GRACE_SEC = 3.0
_TASK_DRAIN_TIMEOUT_SEC = 1.5
_CREATE_TIME_TOLERANCE_SEC = 1.0

if sys.platform == "win32":
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wintypes.LPCWSTR,
    ]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.AssignProcessToJobObject.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.TerminateJobObject.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
    ]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


@dataclass(slots=True)
class RunOutput:
    """Result of running a subprocess with process-tree isolation."""

    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str
    duration_ms: int
    pid: int
    pgid: int | None


def get_process_create_time(pid: int) -> float | None:
    """Return the OS process creation timestamp for `pid`, or `None` if unavailable."""
    if pid <= 0:
        return None
    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return None


def _is_process_still_alive(pid: int, expected_create_time: float | None) -> bool:
    """Check whether `pid` is alive (not zombie) and matches `expected_create_time`."""
    if pid <= 0 or not psutil.pid_exists(pid):
        return False
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        actual_ct = float(proc.create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False
    if expected_create_time is not None:
        return abs(actual_ct - expected_create_time) < _CREATE_TIME_TOLERANCE_SEC
    return True


is_process_alive = _is_process_still_alive


def _kill_psutil_tree(pid: int, *, graceful_timeout: float = 0.0) -> None:
    """Kill `pid` and any recursive descendants via `psutil`."""
    try:
        root = psutil.Process(pid)
        targets = [*root.children(recursive=True), root]
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return

    if graceful_timeout > 0.0:
        for proc in targets:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                pass
        _, alive = psutil.wait_procs(targets, timeout=graceful_timeout)
    else:
        alive = targets

    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            pass
    if alive:
        psutil.wait_procs(alive, timeout=1.0)


def _taskkill_tree(pid: int) -> None:
    """Invoke Windows `taskkill /T /F /PID` as a process-tree kill fallback."""
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def reap_process_tree(
    pid: int,
    pgid: int | None,
    expected_create_time: float | None,
) -> bool:
    """Safely terminate a process tree after guarding against self-kill and PID reuse."""
    if pid <= 0 or pid == os.getpid() or not psutil.pid_exists(pid):
        return False

    if expected_create_time is not None:
        actual_ct = get_process_create_time(pid)
        if actual_ct is None or abs(actual_ct - expected_create_time) >= _CREATE_TIME_TOLERANCE_SEC:
            return False

    if sys.platform == "win32":
        _taskkill_tree(pid)
        if _is_process_still_alive(pid, expected_create_time):
            _kill_psutil_tree(pid, graceful_timeout=0.0)
        return not _is_process_still_alive(pid, expected_create_time)

    if pgid is not None and pgid > 0:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass

        deadline = time.monotonic() + _POSIX_TERM_GRACE_SEC
        while time.monotonic() < deadline:
            if not _is_process_still_alive(pid, expected_create_time):
                break
            time.sleep(0.05)

        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

        if _is_process_still_alive(pid, expected_create_time):
            _kill_psutil_tree(pid, graceful_timeout=0.0)
    else:
        _kill_psutil_tree(pid, graceful_timeout=_POSIX_TERM_GRACE_SEC)

    return not _is_process_still_alive(pid, expected_create_time)


def _create_kill_on_close_job() -> Any:
    """Create a non-inheritable Win32 Job Object configured with KILL_ON_JOB_CLOSE."""
    sa = _SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = False

    job_handle = _kernel32.CreateJobObjectW(ctypes.byref(sa), None)
    if not job_handle:
        raise ctypes.WinError(ctypes.get_last_error())

    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = _kernel32.SetInformationJobObject(
        job_handle,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        err = ctypes.get_last_error()
        _kernel32.CloseHandle(job_handle)
        raise ctypes.WinError(err)

    return job_handle


def _assign_pid_to_job(job_handle: Any, pid: int) -> bool:
    """Assign `pid` to `job_handle`, returning whether assignment succeeded."""
    proc_handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    if not proc_handle:
        return False
    try:
        return bool(_kernel32.AssignProcessToJobObject(job_handle, proc_handle))
    finally:
        _kernel32.CloseHandle(proc_handle)


def _close_job_handle(job_handle: Any, *, terminate: bool) -> None:
    """Optionally terminate a Win32 Job Object and close its handle."""
    if not job_handle:
        return
    try:
        if terminate:
            _kernel32.TerminateJobObject(job_handle, 1)
    finally:
        _kernel32.CloseHandle(job_handle)


def _terminate_win32_tree(job_handle: Any, pid: int, create_time: float | None) -> None:
    """Terminate and close a Win32 Job Object, falling back to `taskkill /T /F`."""
    _close_job_handle(job_handle, terminate=True)
    if _is_process_still_alive(pid, create_time):
        _taskkill_tree(pid)


async def _feed_stdin(stdin: asyncio.StreamWriter | None, stdin_bytes: bytes) -> None:
    """Write BOM-free UTF-8 `stdin_bytes` and close stdin cleanly."""
    if stdin is None:
        return
    try:
        if stdin_bytes:
            stdin.write(stdin_bytes)
            await stdin.drain()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        try:
            stdin.close()
            await stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


async def _drain_stream(
    stream: asyncio.StreamReader | None,
    buffer: bytearray,
    max_capture_bytes: int,
    on_line: Callable[[str], None] | None,
) -> None:
    """Drain `stream` to EOF while capping `buffer` and emitting decoded lines."""
    if stream is None:
        return

    cap = max(0, max_capture_bytes)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace") if on_line is not None else None
    line_buf = ""

    while True:
        chunk = await stream.read(_READ_CHUNK_SIZE)
        if not chunk:
            break

        if len(buffer) < cap:
            remaining = cap - len(buffer)
            buffer.extend(chunk[:remaining])

        if on_line is not None and decoder is not None:
            line_buf += decoder.decode(chunk, final=False)
            while "\n" in line_buf:
                line, line_buf = line_buf.split("\n", 1)
                on_line(line.rstrip("\r"))

    if on_line is not None and decoder is not None:
        line_buf += decoder.decode(b"", final=True)
        if line_buf:
            on_line(line_buf.rstrip("\r"))


def _is_posix_group_alive(pgid: int) -> bool:
    """Return whether any process remains alive in POSIX process group `pgid`."""
    if pgid <= 0:
        return False
    killpg = getattr(os, "killpg", None)
    if killpg is None:
        return False
    try:
        killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _kill_posix_group_sync(pgid: int, *, grace_sec: float = _POSIX_TERM_GRACE_SEC) -> None:
    """Synchronously terminate a POSIX process group with SIGTERM -> grace -> SIGKILL."""
    killpg = getattr(os, "killpg", None)
    if killpg is None or pgid <= 0:
        return

    try:
        killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass

    deadline = time.monotonic() + max(0.0, grace_sec)
    while _is_posix_group_alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)

    if _is_posix_group_alive(pgid):
        sigkill = getattr(signal, "SIGKILL", 9)
        try:
            killpg(pgid, sigkill)
        except (ProcessLookupError, PermissionError, OSError):
            pass


async def _terminate_posix_group(
    proc: asyncio.subprocess.Process,
    pgid: int | None,
    wait_task: asyncio.Task[int],
    pending_tasks: list[asyncio.Task[Any]] | None = None,
) -> None:
    """Send SIGTERM -> grace -> SIGKILL to a POSIX process group."""
    killpg = getattr(os, "killpg", None)
    if pgid is not None and pgid > 0 and killpg is not None:
        try:
            killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass

        tasks_to_watch = pending_tasks if pending_tasks is not None else [wait_task]
        deadline = time.monotonic() + _POSIX_TERM_GRACE_SEC
        while _is_posix_group_alive(pgid):
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            step = min(0.05, remaining)
            active = [task for task in tasks_to_watch if not task.done()]
            if active:
                await asyncio.wait(active, timeout=step)
            else:
                await asyncio.sleep(step)

        if _is_posix_group_alive(pgid):
            sigkill = getattr(signal, "SIGKILL", 9)
            try:
                killpg(pgid, sigkill)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        return

    try:
        proc.terminate()
    except ProcessLookupError:
        pass

    if not wait_task.done():
        try:
            await asyncio.wait_for(asyncio.shield(wait_task), timeout=_POSIX_TERM_GRACE_SEC)
        except TimeoutError:
            pass

    if not wait_task.done():
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def _cancel_and_await_tasks(tasks: list[asyncio.Task[Any]]) -> None:
    """Cancel any unfinished tasks and await all of them cleanly."""
    pending = [task for task in tasks if not task.done()]
    if pending:
        try:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=_TASK_DRAIN_TIMEOUT_SEC,
            )
        except TimeoutError:
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


def _close_process_transport(proc: asyncio.subprocess.Process | None) -> None:
    """Explicitly close asyncio subprocess transport pipes to avoid ResourceWarnings."""
    if proc is None:
        return
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        transport.close()


async def run_subprocess(
    argv: list[str],
    *,
    stdin_text: str,
    cwd: Path,
    timeout_sec: float,
    env: dict[str, str] | None = None,
    unset_env: Iterable[str] | None = None,
    max_capture_bytes: int = 2_000_000,
    on_stdout_line: Callable[[str], None] | None = None,
    on_stderr_line: Callable[[str], None] | None = None,
    on_spawn: Callable[[int, int | None, float | None], None] | None = None,
) -> RunOutput:
    """Run an executable without a shell, delivering BOM-free UTF-8 `stdin_text`."""
    start_ns = time.monotonic_ns()
    stdin_bytes = stdin_text.encode("utf-8")
    merged_env: dict[str, str] | None = None
    if env is not None or unset_env is not None:
        merged_env = dict(os.environ)
        if env is not None:
            merged_env.update(env)
        if unset_env is not None:
            if sys.platform == "win32":
                drop_keys = {key.casefold() for key in unset_env}
                merged_env = {
                    k: v for k, v in merged_env.items() if k.casefold() not in drop_keys
                }
            else:
                drop_keys = set(unset_env)
                merged_env = {
                    k: v for k, v in merged_env.items() if k not in drop_keys
                }

    job_handle: Any = _create_kill_on_close_job() if sys.platform == "win32" else None
    proc: asyncio.subprocess.Process | None = None
    pgid: int | None = None
    create_time: float | None = None
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    tasks: list[asyncio.Task[Any]] = []
    timed_out = False
    completed_cleanly = False
    exit_code: int | None = None

    try:
        spawn_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": Path(cwd),
            "env": merged_env,
            "limit": _STREAM_LIMIT,
        }
        if sys.platform != "win32":
            spawn_kwargs["start_new_session"] = True

        proc = await asyncio.create_subprocess_exec(*argv, **spawn_kwargs)

        if sys.platform == "win32" and job_handle is not None:
            _assign_pid_to_job(job_handle, proc.pid)
        else:
            try:
                pgid = os.getpgid(proc.pid)
            except OSError:
                pgid = None

        create_time = get_process_create_time(proc.pid)
        if on_spawn is not None:
            on_spawn(proc.pid, pgid, create_time)

        stdin_task = asyncio.create_task(_feed_stdin(proc.stdin, stdin_bytes))
        stdout_task = asyncio.create_task(
            _drain_stream(proc.stdout, stdout_buf, max_capture_bytes, on_stdout_line)
        )
        stderr_task = asyncio.create_task(
            _drain_stream(proc.stderr, stderr_buf, max_capture_bytes, on_stderr_line)
        )
        wait_task = asyncio.create_task(proc.wait())
        tasks = [stdin_task, stdout_task, stderr_task, wait_task]

        deadline = time.monotonic() + max(0.0, timeout_sec)
        pending_set: set[asyncio.Task[Any]] = set(tasks)
        first_exc: BaseException | None = None
        while pending_set:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            done, pending_set = await asyncio.wait(
                pending_set,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc is not None and first_exc is None:
                    first_exc = exc
            if first_exc is not None:
                break

        if first_exc is not None:
            if sys.platform == "win32":
                _terminate_win32_tree(job_handle, proc.pid, create_time)
                job_handle = None
            else:
                await _terminate_posix_group(proc, pgid, wait_task, list(pending_set))
            for task in pending_set:
                if not task.done():
                    task.cancel()
            if pending_set:
                await asyncio.gather(*pending_set, return_exceptions=True)
            raise first_exc

        if not pending_set:
            exit_code = proc.returncode
            completed_cleanly = True
        else:
            timed_out = True
            exit_code = None
            if sys.platform == "win32":
                _terminate_win32_tree(job_handle, proc.pid, create_time)
                job_handle = None
            else:
                await _terminate_posix_group(proc, pgid, wait_task, list(pending_set))

            await _cancel_and_await_tasks(list(pending_set))
    finally:
        try:
            if proc is not None and not completed_cleanly:
                if sys.platform == "win32":
                    if proc.returncode is None or job_handle is not None:
                        _terminate_win32_tree(job_handle, proc.pid, create_time)
                        job_handle = None
                else:
                    if proc.returncode is None:
                        reap_process_tree(proc.pid, pgid, create_time)
                    if pgid is not None and pgid > 0 and _is_posix_group_alive(pgid):
                        _kill_posix_group_sync(
                            pgid,
                            grace_sec=0.0 if timed_out else _POSIX_TERM_GRACE_SEC,
                        )
        finally:
            if sys.platform == "win32" and job_handle is not None:
                _close_job_handle(job_handle, terminate=False)
                job_handle = None
            _close_process_transport(proc)

        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)

    duration_ms = int((time.monotonic_ns() - start_ns) // 1_000_000)
    return RunOutput(
        exit_code=exit_code,
        timed_out=timed_out,
        stdout=bytes(stdout_buf).decode("utf-8", errors="replace"),
        stderr=bytes(stderr_buf).decode("utf-8", errors="replace"),
        duration_ms=duration_ms,
        pid=proc.pid if proc is not None else -1,
        pgid=pgid,
    )
