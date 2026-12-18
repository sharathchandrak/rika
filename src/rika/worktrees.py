"""Shared git, out-of-tree worktree, verification check, and process-tracker primitives."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, NoReturn

from rika import queries
from rika.adapters import (
    ActivityState,
    BaseAdapter,
    StreamEvent,
    TurnResult,
    append_stream_event,
    get_adapter,
)
from rika.adapters.base import resolve_adapter_binary
from rika.blackboard import (
    atomic_write_text,
    build_manifest_entries,
    get_staging_root,
    redact_secrets,
    render_manifest_md,
)
from rika.cleanliness import non_rika_status_lines
from rika.config import RikaConfig, load_config
from rika.db import UTC_FORMAT, Database, LeaseError
from rika.fs_safety import is_link_or_junction
from rika.proc import (
    RunOutput,
    get_process_create_time,
    reap_process_tree,
    run_subprocess,
)
from rika.queries import ForbiddenPathError, QueryError

DEFAULT_HEARTBEAT_INTERVAL_SEC = 15.0
DEFAULT_LEASE_TTL_SEC = 60
DEFAULT_SNIPPET_MAX_CHARS = 500
DEFAULT_CHECK_SUMMARY_MAX_CHARS = 2000

_ROUND_STAGING_DIR_RE = re.compile(r"^r\d+_a\d+$")


class WorktreeOpError(RuntimeError):
    """Raised when shared git, worktree, or verification operations fail."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_FORMAT)


def truncate_snippet(text: str, max_chars: int = DEFAULT_SNIPPET_MAX_CHARS) -> str:
    """Redact secrets and return at most the trailing `max_chars` of stripped `text`."""
    if max_chars <= 0:
        return ""
    cleaned = redact_secrets(text.strip())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[-max_chars:]


def bound_summary(text: str, max_chars: int = DEFAULT_CHECK_SUMMARY_MAX_CHARS) -> str:
    """Redact secrets and cap `text` to `max_chars` characters."""
    if max_chars <= 0:
        return ""
    redacted = redact_secrets(text)
    if len(redacted) <= max_chars:
        return redacted
    return redacted[:max_chars]


def format_cmd_failure(
    label: str,
    *,
    out: RunOutput | None = None,
    exc: BaseException | None = None,
    timeout_sec: float = 0.0,
) -> str:
    """Format a secret-redacted error summary for a failed or timed-out subprocess."""
    if exc is not None:
        return redact_secrets(f"{label} failed: {exc}")
    if out is None:
        return redact_secrets(f"{label} failed")

    snippet = truncate_snippet(out.stderr.strip() or out.stdout.strip())
    if out.timed_out:
        timeout_float = float(timeout_sec)
        timeout_display: int | float = (
            int(timeout_float) if timeout_float.is_integer() else timeout_float
        )
        msg = f"{label} timed out after {timeout_display}s"
    else:
        msg = f"{label} failed (exit={out.exit_code})"
    if snippet:
        msg += f": {snippet}"
    return redact_secrets(msg)


def format_attempt_trail(
    task_attempts: list[dict[str, Any]],
    *,
    max_attempts: int = 4,
    max_error_chars: int = 160,
    max_errors: int = 3,
) -> tuple[bool, str, list[tuple[int, str, str, str]]]:
    """Format chronological attempt trail and bounded secret-redacted error lines."""
    ordered = sorted(
        task_attempts,
        key=lambda a: (int(a.get("attempt_no") or 0), int(a.get("id") or 0)),
    )
    has_non_ok = any(
        str(a.get("outcome") or "").strip().upper() not in ("OK", "RUNNING")
        for a in ordered
    )
    if not ordered:
        return False, "", []

    shown = ordered[-max_attempts:] if max_attempts > 0 else []
    prefix = "... -> " if max_attempts > 0 and len(ordered) > max_attempts else ""
    parts = [
        f"#{int(a.get('attempt_no') or 0)} "
        f"{str(a.get('worker_agent') or '?').strip() or '?'}="
        f"{str(a.get('outcome') or '').strip().upper() or '?'}"
        for a in shown
    ]
    trail_str = prefix + " -> ".join(parts) if parts else ""

    errors: list[tuple[int, str, str, str]] = []
    for a in ordered:
        outcome = str(a.get("outcome") or "").strip().upper()
        if outcome in ("OK", "RUNNING"):
            continue
        raw_err = a.get("error_detail")
        if not isinstance(raw_err, str):
            continue
        norm = " ".join(redact_secrets(raw_err.strip()).split())
        if not norm:
            continue
        if max_error_chars <= 0:
            err_line = ""
        elif len(norm) > max_error_chars:
            err_line = (
                norm[:max_error_chars]
                if max_error_chars <= 3
                else norm[: max_error_chars - 3] + "..."
            )
        else:
            err_line = norm
        att_no = int(a.get("attempt_no") or 0)
        worker = str(a.get("worker_agent") or "?").strip() or "?"
        errors.append((att_no, worker, outcome or "?", err_line))

    if max_errors > 0 and len(errors) > max_errors:
        errors = errors[-max_errors:]
    elif max_errors <= 0:
        errors = []
    return has_non_ok, trail_str, errors


def _git_argv(cwd: Path, args: list[str]) -> list[str]:
    """Build git subprocess argv, enabling `core.longpaths=true` on Windows."""
    prefix = ["-c", "core.longpaths=true"] if os.name == "nt" else []
    return ["git", *prefix, "-C", str(cwd), *args]


def run_git(
    cwd: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    text: bool = True,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run `git -C <cwd> ...` without a shell using `DEVNULL` stdin."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": text,
        "stdin": subprocess.DEVNULL,
        "env": env,
        "check": False,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    try:
        return subprocess.run(_git_argv(cwd, args), **kwargs)
    except subprocess.TimeoutExpired as exc:
        cmd_label = " ".join(args[:2]) if args else "command"
        raise WorktreeOpError(
            redact_secrets(f"git {cmd_label} timed out after {timeout}s")
        ) from exc


async def run_git_async(
    cwd: Path,
    args: list[str],
    *,
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `git -C <cwd> ...` asynchronously with process-tree cleanup on timeout/cancel."""
    cmd = _git_argv(cwd, args)
    cmd_label = " ".join(args[:2]) if args else "command"
    spawned: dict[str, Any] = {}

    def _on_spawn(pid: int, pgid: int | None, create_time: float | None) -> None:
        spawned["pid"] = pid
        spawned["pgid"] = pgid
        spawned["create_time"] = create_time

    try:
        out = await run_subprocess(
            cmd,
            stdin_text="",
            cwd=cwd,
            timeout_sec=timeout,
            env=env,
            on_spawn=_on_spawn,
        )
    except asyncio.CancelledError:
        pid = spawned.get("pid")
        if isinstance(pid, int) and pid > 0:
            reap_process_tree(pid, spawned.get("pgid"), spawned.get("create_time"))
        raise
    except OSError as exc:
        raise WorktreeOpError(
            redact_secrets(f"git {cmd_label} failed: {exc}")
        ) from exc

    if out.timed_out:
        raise WorktreeOpError(
            redact_secrets(f"git {cmd_label} timed out after {timeout}s")
        )

    return subprocess.CompletedProcess(
        args=cmd,
        returncode=0 if out.exit_code is None else out.exit_code,
        stdout=out.stdout,
        stderr=out.stderr,
    )


def ensure_within_root(
    target: Path,
    root: Path,
    label: str,
    *,
    error_cls: type[Exception] = WorktreeOpError,
) -> Path:
    """Verify `target` resolves strictly inside `root` without escaping."""
    real_root = Path(os.path.realpath(root))
    real_target = Path(os.path.realpath(target))
    if real_target == real_root or not real_target.is_relative_to(real_root):
        raise error_cls(f"{label} escapes root directory '{real_root}': {target}")
    return target


def verify_git_repo_with_head(
    repo_root: Path,
    *,
    error_cls: type[Exception] = WorktreeOpError,
    run_git_fn: Callable[..., Any] = run_git,
) -> str:
    """Verify `repo_root` is a git repo top-level with a valid HEAD commit."""
    try:
        top = run_git_fn(repo_root, ["rev-parse", "--show-toplevel"])
    except OSError as exc:
        raise error_cls(f"git executable unavailable: {exc}") from exc

    if top.returncode != 0:
        detail = top.stderr.strip() or top.stdout.strip() or f"exit={top.returncode}"
        raise error_cls(f"Requires a valid git repository: {detail}")

    toplevel = top.stdout.rstrip("\r\n")
    if not toplevel or os.path.normcase(os.path.realpath(toplevel)) != os.path.normcase(
        os.path.realpath(repo_root)
    ):
        raise error_cls(
            f"repo_root must be the top-level root of a git repository: {repo_root}"
        )

    try:
        head = run_git_fn(repo_root, ["rev-parse", "--verify", "HEAD"])
    except OSError as exc:
        raise error_cls(f"git executable unavailable: {exc}") from exc

    if head.returncode != 0 or not head.stdout.strip():
        raise error_cls(
            "Repository has no valid HEAD commit (unborn HEAD); create a commit before running."
        )
    return head.stdout.strip()


def check_working_tree_cleanliness(
    repo_root: Path,
    base_commit: str,
    *,
    allow_dirty: bool,
    error_cls: type[Exception] = WorktreeOpError,
    run_git_fn: Callable[..., Any] = run_git,
) -> list[str]:
    """Ensure the main repository working tree is clean unless `allow_dirty=True`."""
    try:
        status_proc = run_git_fn(
            repo_root,
            ["-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
        )
    except OSError as exc:
        raise error_cls(f"Failed to check git status: {exc}") from exc

    if status_proc.returncode != 0:
        detail = status_proc.stderr.strip() or f"exit={status_proc.returncode}"
        raise error_cls(f"git status --porcelain failed: {detail}")

    raw_lines = [line for line in status_proc.stdout.splitlines() if line]
    dirty_lines = non_rika_status_lines(raw_lines)
    if not dirty_lines:
        return []

    if not allow_dirty:
        raise error_cls(
            f"Git working tree is dirty ({len(dirty_lines)} uncommitted change(s)); "
            "commit or stash changes, or pass --allow-dirty."
        )

    return [
        f"Working tree is dirty ({len(dirty_lines)} uncommitted change(s)); "
        f"worktrees snapshot HEAD {base_commit[:12]} only."
    ]


def load_config_or_raise(
    rika_dir: Path,
    *,
    error_cls: type[Exception] = WorktreeOpError,
) -> RikaConfig:
    """Load `.rika/config.toml` or raise `error_cls` on I/O or validation error."""
    try:
        return load_config(rika_dir)
    except (FileNotFoundError, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise error_cls(f"Failed to load .rika/config.toml: {exc}") from exc


def prepare_ready_adapters(
    cfg: RikaConfig,
    ready_agents: list[str],
    *,
    error_cls: type[Exception] = WorktreeOpError,
) -> dict[str, tuple[BaseAdapter, str]]:
    """Instantiate adapters and resolve primary executables for `ready_agents`."""
    adapters: dict[str, tuple[BaseAdapter, str]] = {}
    for name in ready_agents:
        profile = cfg.agents[name]
        try:
            adapter = get_adapter(
                name,
                profile,
                default_cooldown_sec=cfg.room.default_cooldown_sec,
            )
        except ValueError as exc:
            raise error_cls(str(exc)) from exc
        executable = (resolve_adapter_binary(profile) or [profile.adapter])[0]
        adapters[name] = (adapter, executable)
    return adapters


def partition_cooldowns(
    db: Database,
    enabled_agents: list[str],
    now: datetime,
) -> tuple[list[str], dict[str, str]]:
    """Split `enabled_agents` into ready names and active `{name: cooldown_until}`."""
    ready: list[str] = []
    cooled_down: dict[str, str] = {}
    for name in enabled_agents:
        health = db.get_agent_health(name, now_utc=now)
        cooldown_until = health.get("cooldown_until")
        if cooldown_until is not None:
            cooled_down[name] = str(cooldown_until)
        else:
            ready.append(name)
    return ready, cooled_down


def open_and_lease_room(
    repo_root: Path,
    command: str,
    *,
    error_cls: type[Exception] = WorktreeOpError,
    ttl_sec: int = DEFAULT_LEASE_TTL_SEC,
    on_live_swarm_lease: str | None = None,
) -> tuple[Path, Path, Database, str]:
    """Validate `.rika/state.sqlite`, run startup recovery, and acquire domain lease."""
    repo_root = Path(repo_root)
    rika_dir = repo_root / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise error_cls(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)

    try:
        lease_token = db.acquire_lease(
            command=command,
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=ttl_sec,
        )
    except LeaseError as exc:
        with db.connect() as conn:
            lease_row = conn.execute(
                "SELECT command FROM leases WHERE room_id = 'default'"
            ).fetchone()
        if lease_row is not None and lease_row["command"] == "swarm":
            msg = (
                on_live_swarm_lease.format(cmd=command)
                if on_live_swarm_lease is not None
                else (
                    f"Cannot run '{command}' while a swarm run is active "
                    "(RUNNING/PAUSING); pause or cancel the swarm first."
                )
            )
            raise error_cls(msg) from exc
        raise error_cls(f"Could not acquire domain lease: {exc}") from exc

    return repo_root, rika_dir, db, lease_token


class ProcessTracker:
    """Register and unregister a spawned subprocess in `active_processes`."""

    def __init__(
        self,
        db: Database,
        *,
        executable: str,
        agent_name: str,
        command: str,
        lease_token: str,
        task_id: int | None = None,
        role: str | None = None,
    ) -> None:
        self._db = db
        self._executable = executable
        self._agent_name = agent_name
        self._command = command
        self._lease_token = lease_token
        self._task_id = task_id
        self._role = role
        self._pid: int | None = None

    def on_spawn(self, pid: int, pgid: int | None, create_time: float | None) -> None:
        """Record the newly spawned process PID in SQLite under lease fencing."""
        self._pid = pid
        try:
            kwargs: dict[str, Any] = {
                "pid": pid,
                "pgid": pgid,
                "create_time": create_time,
                "executable": self._executable,
                "agent_name": self._agent_name,
                "command": self._command,
                "round_no": None,
                "lease_token": self._lease_token,
            }
            if self._task_id is not None or self._role is not None:
                kwargs["task_id"] = self._task_id
                kwargs["role"] = self._role
            self._db.register_process(**kwargs)
        except (LeaseError, sqlite3.Error):
            pass

    def unregister(self) -> None:
        """Remove the tracked process PID from SQLite on exit."""
        if self._pid is not None:
            try:
                self._db.unregister_process(self._pid, lease_token=self._lease_token)
            except (LeaseError, sqlite3.Error):
                pass


async def heartbeat_loop(
    db: Database,
    lease_token: str,
    *,
    interval_sec: float | Callable[[], float] = DEFAULT_HEARTBEAT_INTERVAL_SEC,
    ttl_sec: int = DEFAULT_LEASE_TTL_SEC,
) -> None:
    """Periodically renew the held domain lease until cancelled or lease loss."""
    while True:
        delay = interval_sec() if callable(interval_sec) else interval_sec
        await asyncio.sleep(delay)
        db.renew_lease(lease_token, ttl_sec=ttl_sec)


async def abort_on_heartbeat_done(
    heartbeat_task: asyncio.Task[None],
    pending_tasks: set[asyncio.Task[Any]],
    all_tasks: list[asyncio.Task[Any]],
    *,
    error_cls: type[Exception] = WorktreeOpError,
    label: str = "worktree execution",
) -> NoReturn:
    """Cancel pending worker tasks when the heartbeat task finishes unexpectedly."""
    current = asyncio.current_task()
    for task in pending_tasks:
        if task is not current and not task.done():
            task.cancel()
    gather_targets = [task for task in all_tasks if task is not current]
    if gather_targets:
        await asyncio.gather(*gather_targets, return_exceptions=True)
    if heartbeat_task.cancelled():
        raise asyncio.CancelledError()
    hb_exc = heartbeat_task.exception()
    raise error_cls(f"Domain lease lost during {label}: {hb_exc}") from hb_exc


async def run_tracked_subprocess(
    argv: list[str],
    *,
    cwd: Path,
    timeout_sec: float,
    env: dict[str, str] | None,
    db: Database,
    agent_name: str,
    command: str,
    lease_token: str,
    unset_env: Iterable[str] | None = None,
    task_id: int | None = None,
    role: str | None = None,
    error_cls: type[Exception] = WorktreeOpError,
) -> RunOutput:
    """Execute a subprocess tracked in `active_processes` and bounded by `timeout_sec`."""
    if not argv:
        raise error_cls("Command argv must not be empty.")
    tracker = ProcessTracker(
        db,
        executable=argv[0],
        agent_name=agent_name,
        command=command,
        lease_token=lease_token,
        task_id=task_id,
        role=role,
    )
    try:
        return await run_subprocess(
            argv,
            stdin_text="",
            cwd=cwd,
            timeout_sec=timeout_sec,
            env=env,
            unset_env=unset_env,
            on_spawn=tracker.on_spawn,
        )
    finally:
        tracker.unregister()


def emit_lifecycle_event(
    *,
    stream_log_path: Path | None,
    agent_name: str,
    kind: Literal["stdout", "stderr", "status", "tool"] = "status",
    text: str,
    activity: ActivityState | None = None,
    detail: str | None = None,
    sub_activity: str | None = None,
    task_id: int | None = None,
    role: str | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> None:
    """Emit a sequential lifecycle telemetry event outside active `run_turn()`."""
    event_kwargs: dict[str, Any] = {
        "agent_name": agent_name,
        "kind": kind,
        "text": redact_secrets(text),
        "timestamp": _format_utc(_utc_now()),
        "activity": activity,
        "detail": detail,
        "sub_activity": sub_activity,
    }
    if task_id is not None and "task_id" in StreamEvent.model_fields:
        event_kwargs["task_id"] = task_id
    if role is not None and "role" in StreamEvent.model_fields:
        event_kwargs["role"] = role

    event = StreamEvent(**event_kwargs)
    if stream_log_path is not None:
        append_stream_event(stream_log_path, event, on_event=on_event)
    elif on_event is not None:
        on_event(event)


async def run_single_check_step(
    label: str,
    argv: list[str],
    *,
    cwd: Path,
    agent_name: str,
    stream_log_path: Path | None,
    timeout_sec: float,
    slot_env: dict[str, str],
    db: Database,
    lease_token: str,
    command: str = "bakeoff",
    unset_env: Iterable[str] | None = ("RIKA_NESTED",),
    task_id: int | None = None,
    role: str | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
    on_step_output: Callable[[str, RunOutput | None], None] | None = None,
    error_cls: type[Exception] = WorktreeOpError,
) -> tuple[bool, int | None, str, int]:
    """Run one verification/bootstrap command step and return `(ok, code, summary, ms)`."""
    del stream_log_path, on_event
    try:
        out = await run_tracked_subprocess(
            argv,
            cwd=cwd,
            timeout_sec=float(timeout_sec),
            env=slot_env,
            db=db,
            agent_name=agent_name,
            command=f"{command}:{label}",
            lease_token=lease_token,
            unset_env=unset_env,
            task_id=task_id,
            role=role,
            error_cls=error_cls,
        )
    except OSError as exc:
        if on_step_output is not None:
            on_step_output(label, None)
        msg = format_cmd_failure(label, exc=exc, timeout_sec=timeout_sec)
        return (False, None, msg, 0)

    if out.timed_out or out.exit_code != 0:
        if on_step_output is not None:
            on_step_output(label, out)
        code = None if out.timed_out else out.exit_code
        msg = format_cmd_failure(label, out=out, timeout_sec=timeout_sec)
        return (False, code, msg, out.duration_ms)

    snippet = truncate_snippet(out.stdout.strip() or out.stderr.strip())
    msg = f"{label}: PASS" + (f" ({snippet})" if snippet else "")
    return (True, 0, redact_secrets(msg), out.duration_ms)


async def _invoke_check_step(
    step_fn: Callable[..., Awaitable[tuple[bool, int | None, str, int]]],
    label: str,
    argv: list[str],
    step_kwargs: dict[str, Any],
) -> tuple[bool, int | None, str, int]:
    """Invoke `step_fn` forwarding only kwargs it accepts (or all when `**kwargs` exists)."""
    try:
        sig = inspect.signature(step_fn)
    except (TypeError, ValueError):
        return await step_fn(label, argv, **step_kwargs)

    params = sig.parameters
    has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if has_var_kw:
        return await step_fn(label, argv, **step_kwargs)

    accepted = {k: v for k, v in step_kwargs.items() if k in params}
    return await step_fn(label, argv, **accepted)


async def run_verification_checks(
    *,
    cwd: Path,
    agent_name: str,
    stream_log_path: Path | None,
    lint_cmd: list[str] | None,
    test_cmd: list[str] | None,
    check_timeout_sec: float,
    slot_env: dict[str, str],
    check_lock: asyncio.Lock | None,
    db: Database,
    lease_token: str,
    command: str = "bakeoff",
    unset_env: Iterable[str] | None = ("RIKA_NESTED",),
    task_id: int | None = None,
    role: str | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
    on_step_output: Callable[[str, RunOutput | None], None] | None = None,
    check_step_fn: Callable[..., Awaitable[tuple[bool, int | None, str, int]]] | None = None,
    error_cls: type[Exception] = WorktreeOpError,
) -> tuple[Literal["PASSED", "FAILED"], int | None, str, int]:
    """Run fail-fast `lint_cmd` -> `test_cmd` (serialized when `check_lock` is set)."""
    if not lint_cmd and not test_cmd:
        return ("PASSED", 0, "No lint_cmd or test_cmd configured; checks passed.", 0)

    step_fn = check_step_fn or run_single_check_step
    step_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "agent_name": agent_name,
        "stream_log_path": stream_log_path,
        "timeout_sec": check_timeout_sec,
        "slot_env": slot_env,
        "db": db,
        "lease_token": lease_token,
        "command": command,
        "unset_env": unset_env,
        "task_id": task_id,
        "role": role,
        "on_event": on_event,
        "on_step_output": on_step_output,
        "error_cls": error_cls,
    }

    async def _execute_checks() -> tuple[Literal["PASSED", "FAILED"], int | None, str, int]:
        parts: list[str] = []
        total_ms = 0
        steps: tuple[tuple[str, list[str] | None, ActivityState, str, str], ...] = (
            ("lint_cmd", lint_cmd, "validating", "Running lint_cmd", "lint"),
            ("test_cmd", test_cmd, "testing", "Running test_cmd", "test"),
        )
        for label, argv, activity, detail, sub_activity in steps:
            if not argv:
                continue
            emit_lifecycle_event(
                stream_log_path=stream_log_path,
                agent_name=agent_name,
                text=f"{label} started",
                activity=activity,
                detail=detail,
                sub_activity=sub_activity,
                task_id=task_id,
                role=role,
                on_event=on_event,
            )
            ok, exit_code, summary, duration_ms = await _invoke_check_step(
                step_fn, label, argv, step_kwargs
            )
            total_ms += duration_ms
            parts.append(summary)
            if not ok:
                return ("FAILED", exit_code, bound_summary("; ".join(parts)), total_ms)

        return ("PASSED", 0, bound_summary("; ".join(parts)), total_ms)

    if check_lock is not None:
        async with check_lock:
            return await _execute_checks()
    return await _execute_checks()


def diff_tree_status_paths(
    worktree_path: Path,
    base_commit: str | None,
    head_commit: str | None,
    *,
    timeout: float = 1.5,
) -> list[tuple[str, str]]:
    """Return `[(status, rel_posix_path), ...]` between `base_commit` and `head_commit`."""
    base_ref = (base_commit or "").strip()
    head_ref = (head_commit or "").strip()
    if not base_ref or not head_ref or base_ref == head_ref:
        return []

    args = [
        "-c",
        "core.quotepath=false",
        "-c",
        "diff.renames=false",
        "diff-tree",
        "--no-commit-id",
        "--name-status",
        "--no-renames",
        "-z",
        "-r",
        base_ref,
        head_ref,
    ]
    try:
        proc = run_git(worktree_path, args, text=False, timeout=timeout)
    except OSError as exc:
        raise WorktreeOpError(redact_secrets(f"git diff-tree failed: {exc}")) from exc

    if proc.returncode != 0:
        stderr_bytes = proc.stderr or b""
        stdout_bytes = proc.stdout or b""
        raw_err = (stderr_bytes or stdout_bytes).decode("utf-8", errors="replace").strip()
        detail = truncate_snippet(raw_err or f"exit={proc.returncode}")
        raise WorktreeOpError(
            redact_secrets(f"git diff-tree failed (exit={proc.returncode}): {detail}")
        )

    raw_out = proc.stdout or b""
    tokens = raw_out.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()

    statuses: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        status_tok = tokens[idx].decode("utf-8", errors="replace").strip()
        idx += 1
        if not status_tok or idx >= len(tokens):
            continue
        kind = status_tok[0].upper()
        if kind in ("R", "C"):
            idx += 1
            if idx >= len(tokens):
                break
        path_str = tokens[idx].decode("utf-8", errors="replace").replace("\\", "/")
        idx += 1
        if path_str:
            statuses.append((kind, path_str))
    return statuses


def capture_git_diff_sync(
    wt_path: Path,
    base_commit: str,
    *,
    run_git_fn: Callable[..., Any] = run_git,
    error_cls: type[Exception] = WorktreeOpError,
) -> tuple[bool, str]:
    """Capture tracked, committed, and untracked changes vs `base_commit` via temp index."""
    del error_cls
    with tempfile.TemporaryDirectory(prefix="rika_diff_") as tmp_dir:
        index_file = Path(tmp_dir) / "index"
        git_env = {**os.environ, "GIT_INDEX_FILE": str(index_file)}
        steps: list[tuple[str, list[str]]] = [
            ("git read-tree", ["read-tree", base_commit]),
            ("git add -N", ["add", "-N", "."]),
            ("git diff", ["-c", "core.quotepath=false", "diff", base_commit]),
        ]
        proc: Any = None
        for label, args in steps:
            try:
                proc = run_git_fn(wt_path, args, env=git_env)
            except OSError as exc:
                return (False, redact_secrets(f"{label} failed: {exc}"))
            if proc.returncode != 0:
                detail = truncate_snippet(
                    (proc.stderr or "").strip()
                    or (proc.stdout or "").strip()
                    or f"exit={proc.returncode}"
                )
                return (
                    False,
                    redact_secrets(f"{label} failed (exit={proc.returncode}): {detail}"),
                )
        return (True, proc.stdout if proc is not None else "")


async def capture_and_publish_diff(
    *,
    wt_path: Path,
    base_commit: str,
    diff_abs: Path,
    db: Database,
    lease_token: str,
    capture_fn: Callable[[Path, str], tuple[bool, str]] = capture_git_diff_sync,
    error_cls: type[Exception] = WorktreeOpError,
) -> tuple[bool, str]:
    """Capture, secret-redact, and atomically publish a worktree `.diff` under lease."""
    del error_cls
    ok, payload = await asyncio.to_thread(capture_fn, wt_path, base_commit)
    if not ok:
        return (False, payload)

    with db.connect() as conn:
        db.assert_lease_held(conn, lease_token)

    atomic_write_text(diff_abs, redact_secrets(payload))
    return (True, "")


def _unlink_symlink_or_junction(path: Path) -> None:
    """Remove a symlink or Windows directory junction without descending into target."""
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        if path.exists():
            path.rmdir()


def _accepts_timeout_kwarg(run_git_fn: Callable[..., Any]) -> bool:
    try:
        return "timeout" in inspect.signature(run_git_fn).parameters
    except (TypeError, ValueError):
        return False


def remove_worktree_entry(
    repo_root: Path,
    wt_path: Path,
    run_id: str,
    warnings: list[str],
    *,
    run_git_fn: Callable[..., Any] = run_git,
    retries: int = 4,
    retry_delay_sec: float = 0.25,
    git_timeout: float | None = None,
) -> bool:
    """Remove a worktree via `git worktree remove` with bounded Windows EBUSY `rmtree` retry."""
    existed = wt_path.exists() or is_link_or_junction(wt_path)
    if existed:
        if is_link_or_junction(wt_path):
            try:
                _unlink_symlink_or_junction(wt_path)
            except OSError as exc:
                warnings.append(f"Failed to remove symlinked worktree '{wt_path}': {exc}")
        else:
            git_kwargs: dict[str, Any] = {}
            if git_timeout is not None and _accepts_timeout_kwarg(run_git_fn):
                git_kwargs["timeout"] = git_timeout
            try:
                run_git_fn(
                    repo_root,
                    ["worktree", "remove", "--force", str(wt_path)],
                    **git_kwargs,
                )
            except (OSError, WorktreeOpError) as exc:
                warnings.append(f"git worktree remove failed for '{wt_path}': {exc}")

            if wt_path.exists() or is_link_or_junction(wt_path):
                if is_link_or_junction(wt_path):
                    try:
                        _unlink_symlink_or_junction(wt_path)
                    except OSError as exc:
                        warnings.append(f"Failed to remove symlinked worktree '{wt_path}': {exc}")
                else:
                    for attempt in range(max(0, retries)):
                        try:
                            shutil.rmtree(wt_path, ignore_errors=False)
                            break
                        except OSError:
                            if retry_delay_sec > 0 and attempt + 1 < retries:
                                time.sleep(retry_delay_sec)
                    if wt_path.exists():
                        shutil.rmtree(wt_path, ignore_errors=True)

    run_dir = wt_path.parent
    if run_id and run_dir.name == run_id and run_dir.is_dir():
        try:
            if not any(run_dir.iterdir()):
                run_dir.rmdir()
        except OSError:
            pass

    if existed and (wt_path.exists() or is_link_or_junction(wt_path)):
        warnings.append(f"Worktree directory remained after cleanup: {wt_path}")
        return False
    return existed


def rollback_created_worktrees(
    repo_root: Path,
    created: Iterable[tuple[str, Path]],
    run_dir: Path,
    run_id: str,
    warnings: list[str],
    *,
    run_git_fn: Callable[..., Any] = run_git,
    error_cls: type[Exception] = WorktreeOpError,
) -> None:
    """Best-effort rollback of partially created worktrees, branches, and empty `run_dir`."""
    del error_cls
    for branch_name, wt_path in reversed(list(created)):
        remove_worktree_entry(
            repo_root,
            wt_path,
            run_id,
            warnings,
            run_git_fn=run_git_fn,
        )
        try:
            del_proc = run_git_fn(repo_root, ["branch", "-D", branch_name])
            if (
                del_proc.returncode != 0
                and "not found" not in (del_proc.stderr or "").lower()
            ):
                detail = (
                    (del_proc.stderr or "").strip()
                    or (del_proc.stdout or "").strip()
                    or f"exit={del_proc.returncode}"
                )
                warnings.append(f"Failed to delete branch '{branch_name}': {detail}")
        except OSError as exc:
            warnings.append(f"Failed to delete branch '{branch_name}': {exc}")

    try:
        run_git_fn(repo_root, ["worktree", "prune"])
    except OSError as exc:
        warnings.append(f"git worktree prune failed: {exc}")

    try:
        if run_dir.is_dir() and not any(run_dir.iterdir()):
            run_dir.rmdir()
    except OSError:
        pass


def create_candidate_worktrees(
    repo_root: Path,
    wt_base: Path,
    ready_agents: list[str],
    *,
    run_id: str,
    base_commit: str,
    run_git_fn: Callable[..., Any] = run_git,
    error_cls: type[Exception] = WorktreeOpError,
) -> dict[str, tuple[str, Path]]:
    """Create out-of-tree git worktrees under `wt_base / run_id` with rollback on failure."""
    run_dir = ensure_within_root(
        wt_base / run_id,
        wt_base,
        f"Worktree run directory for '{run_id}'",
        error_cls=error_cls,
    )
    planned: list[tuple[str, str, Path]] = []
    for agent_name in ready_agents:
        branch_name = f"rika/{run_id}/{agent_name}"
        wt_path = ensure_within_root(
            run_dir / agent_name,
            run_dir,
            f"Worktree path for '{agent_name}'",
            error_cls=error_cls,
        )
        planned.append((agent_name, branch_name, wt_path))

    if not planned:
        return {}

    run_dir.mkdir(parents=True, exist_ok=True)
    created: list[tuple[str, Path]] = []
    result: dict[str, tuple[str, Path]] = {}
    try:
        for agent_name, branch_name, wt_path in planned:
            try:
                proc = run_git_fn(
                    repo_root,
                    ["worktree", "add", "-b", branch_name, str(wt_path), base_commit],
                )
            except OSError as exc:
                raise error_cls(
                    f"Failed to create git worktree for '{agent_name}': {exc}"
                ) from exc

            if proc.returncode != 0:
                detail = (
                    (proc.stderr or "").strip()
                    or (proc.stdout or "").strip()
                    or f"exit={proc.returncode}"
                )
                raise error_cls(f"git worktree add failed for '{agent_name}': {detail}")

            created.append((branch_name, wt_path))
            result[agent_name] = (branch_name, wt_path)
    except BaseException:
        rollback_created_worktrees(
            repo_root,
            created,
            run_dir,
            run_id,
            [],
            run_git_fn=run_git_fn,
            error_cls=error_cls,
        )
        raise

    return result


def parse_branch_list(output: str) -> tuple[list[str], str | None]:
    """Parse `git branch --list` output into `(branch_names, current_branch)`."""
    branches: list[str] = []
    checked_out: str | None = None
    for raw_line in output.splitlines():
        if not raw_line.strip():
            continue
        prefix = raw_line[:2]
        if prefix in ("* ", "+ ", "  "):
            name = raw_line[2:].strip()
            if prefix == "* ":
                checked_out = name
        else:
            name = raw_line.strip()
        if name:
            branches.append(name)
    return branches, checked_out


def cleanup_rika_branches(
    repo_root: Path,
    db_branches: list[str],
    warnings: list[str],
    *,
    exclude_prefixes: tuple[str, ...] = ("rika/swarm/",),
    run_git_fn: Callable[..., Any] = run_git,
) -> int:
    """Delete non-excluded `rika/*` branches unless currently checked out."""
    current_branch: str | None = None
    git_branches: list[str] = []
    try:
        cur_proc = run_git_fn(repo_root, ["branch", "--show-current"])
        if cur_proc.returncode == 0:
            current_branch = cur_proc.stdout.strip() or None
        list_proc = run_git_fn(repo_root, ["branch", "--list", "rika/*"])
        if list_proc.returncode == 0:
            git_branches, star_branch = parse_branch_list(list_proc.stdout)
            if current_branch is None:
                current_branch = star_branch
    except OSError as exc:
        warnings.append(f"Failed to list git branches: {exc}")
        return 0

    candidates = list(dict.fromkeys([*db_branches, *git_branches]))
    removed_branches = 0
    for branch in candidates:
        if not branch.startswith("rika/"):
            continue
        if any(branch.startswith(prefix) for prefix in exclude_prefixes):
            continue
        if current_branch is not None and branch == current_branch:
            warnings.append(f"Skipped deleting currently checked-out branch '{branch}'.")
            continue
        try:
            del_proc = run_git_fn(repo_root, ["branch", "-D", branch])
        except OSError as exc:
            warnings.append(f"Failed to delete branch '{branch}': {exc}")
            continue
        if del_proc.returncode == 0:
            removed_branches += 1
        elif "not found" not in (del_proc.stderr or "").lower():
            detail = (
                (del_proc.stderr or "").strip()
                or (del_proc.stdout or "").strip()
                or f"exit={del_proc.returncode}"
            )
            warnings.append(f"Failed to delete branch '{branch}': {detail}")
    return removed_branches


def path_latest_mtime(path: Path) -> float | None:
    """Return the latest mtime across `path` and its non-symlink descendants."""
    try:
        latest = path.lstat().st_mtime
    except OSError:
        return None
    if path.is_dir() and not path.is_symlink():
        for root, dirs, files in os.walk(path, followlinks=False):
            root_path = Path(root)
            for name in (*dirs, *files):
                try:
                    mtime = (root_path / name).lstat().st_mtime
                except OSError:
                    continue
                if mtime > latest:
                    latest = mtime
    return latest


def prune_staging_logs(
    repo_root: Path,
    warnings: list[str],
    *,
    max_age_sec: float | None = None,
    now_ts: float | None = None,
    protect_swarm: bool = False,
) -> int:
    """Prune expired out-of-tree stream logs and staging directories."""
    pruned = 0
    cutoff = (
        (time.time() if now_ts is None else now_ts) - max_age_sec
        if max_age_sec is not None
        else None
    )

    def _is_eligible(target: Path) -> bool:
        if cutoff is None:
            return True
        latest = path_latest_mtime(target)
        return latest is not None and latest < cutoff

    staging_root = get_staging_root(repo_root)
    streams_dir = staging_root / "streams"
    if streams_dir.is_dir():
        for item in sorted(streams_dir.glob("*.ndjson")):
            if protect_swarm and item.name.startswith("swarm_"):
                continue
            if (item.is_file() or item.is_symlink()) and _is_eligible(item):
                try:
                    item.unlink()
                    pruned += 1
                except OSError as exc:
                    warnings.append(f"Failed to remove stream log '{item}': {exc}")

    if staging_root.is_dir():
        for entry in sorted(staging_root.iterdir()):
            if protect_swarm and entry.name.startswith("swarm_"):
                continue
            is_staging_dir = (
                entry.name.startswith("bakeoff_")
                or _ROUND_STAGING_DIR_RE.fullmatch(entry.name) is not None
                or (not protect_swarm and entry.name.startswith("swarm_"))
            )
            if (
                is_staging_dir
                and entry.is_dir()
                and not entry.is_symlink()
                and _is_eligible(entry)
            ):
                try:
                    shutil.rmtree(entry, ignore_errors=False)
                    pruned += 1
                except OSError:
                    shutil.rmtree(entry, ignore_errors=True)
                    if entry.exists():
                        warnings.append(f"Failed to remove staging directory '{entry}'")
                    else:
                        pruned += 1
    return pruned


def record_turn_outcome(
    *,
    db: Database,
    cfg: RikaConfig,
    agent_name: str,
    res: TurnResult,
    lease_token: str,
    mode_label: str = "Bake-off",
    error_cls: type[Exception] = WorktreeOpError,
) -> str | None:
    """Persist `agent_health` and turn event without touching `agent_sessions`."""
    del error_cls
    profile = cfg.agents.get(agent_name)
    configured_model = profile.model if profile is not None else ""
    configured_effort = profile.effort if profile is not None else ""
    if res.status == "OK":
        db.set_agent_health(
            agent_name,
            "READY",
            cooldown_until=None,
            last_error=None,
            lease_token=lease_token,
            reported_model=res.reported_model,
            configured_model=configured_model,
            configured_effort=configured_effort,
            clear_reported_model=not (res.reported_model and res.reported_model.strip()),
        )
        db.log_event(
            None,
            agent_name,
            "TURN_OK",
            summary_md=f"{mode_label} turn succeeded",
            exit_code=res.exit_code,
            duration_ms=res.duration_ms,
            lease_token=lease_token,
        )
        return None

    cooldown_until: str | None = None
    if res.status == "RATE_LIMITED":
        cooldown_sec = (
            res.cooldown_sec
            if res.cooldown_sec is not None
            else cfg.room.default_cooldown_sec
        )
        cooldown_until = _format_utc(_utc_now() + timedelta(seconds=cooldown_sec))
        health_status = "RATE_LIMITED"
        event_type = "TURN_RATE_LIMITED"
        err_msg = redact_secrets(res.stderr_snippet) or "RATE_LIMITED"
        last_error = err_msg
    elif res.status == "TIMEOUT":
        health_status = "ERROR"
        event_type = "TURN_TIMEOUT"
        err_msg = redact_secrets(res.stderr_snippet) or "TIMEOUT"
        last_error = "TIMEOUT"
    else:
        health_status = "ERROR"
        event_type = "TURN_ERROR"
        err_msg = redact_secrets(res.stderr_snippet) or "ERROR"
        last_error = err_msg

    db.set_agent_health(
        agent_name,
        health_status,
        cooldown_until=cooldown_until,
        last_error=last_error,
        lease_token=lease_token,
        reported_model=res.reported_model,
        configured_model=configured_model,
        configured_effort=configured_effort,
        clear_on_provenance_mismatch=True,
    )
    db.log_event(
        None,
        agent_name,
        event_type,
        summary_md=err_msg,
        exit_code=res.exit_code,
        duration_ms=res.duration_ms,
        lease_token=lease_token,
    )
    return err_msg


def rebuild_manifest(
    rika_dir: Path,
    db: Database,
    cfg: RikaConfig,
    lease_token: str,
    *,
    include_active_diffs: bool,
    error_cls: type[Exception] = WorktreeOpError,
) -> None:
    """Rebuild `.rika/MANIFEST.md` atomically under active domain lease verification."""
    try:
        with db.connect() as conn:
            db.assert_lease_held(conn, lease_token)
    except LeaseError as exc:
        raise error_cls(f"Lost domain lease before updating MANIFEST.md: {exc}") from exc

    room = db.get_room()
    active_diff_paths: list[str] = []
    if include_active_diffs:
        repo_root = rika_dir.parent
        for wt in db.list_worktrees():
            if wt["status"] == "CLEANED":
                continue
            run_id = str(wt.get("run_id") or "")
            agent_name = str(wt.get("agent_name") or "")
            try:
                diff_rel, diff_abs = queries.resolve_worktree_diff_path(
                    repo_root, run_id, agent_name
                )
            except ForbiddenPathError:
                continue
            except QueryError as exc:
                raise error_cls(str(exc)) from exc
            if diff_abs.is_file():
                active_diff_paths.append(diff_rel)

    entries = build_manifest_entries(
        rika_dir,
        max_round=int(room["current_round"]),
        active_diff_paths=active_diff_paths,
    )
    manifest_md = render_manifest_md(entries, cfg.budgets.manifest_max_chars)
    atomic_write_text(rika_dir / "MANIFEST.md", manifest_md)
