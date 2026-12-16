"""Parallel out-of-tree git worktree bake-off runner and safe cleanup."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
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
    get_worktree_root,
    redact_secrets,
    render_manifest_md,
)
from rika.cleanliness import non_rika_status_lines
from rika.config import RikaConfig, load_config
from rika.db import UTC_FORMAT, Database, LeaseError
from rika.proc import (
    RunOutput,
    get_process_create_time,
    reap_process_tree,
    run_subprocess,
)
from rika.prompts import build_bakeoff_prompt
from rika.queries import ForbiddenPathError, QueryError

_HEARTBEAT_INTERVAL_SEC = 15.0
_LEASE_TTL_SEC = 60
_SNIPPET_MAX_CHARS = 500
_CHECK_SUMMARY_MAX_CHARS = 2000
_STAGING_LOG_EXPIRY_SEC: float = 86400.0
_ROUND_STAGING_DIR_RE = re.compile(r"^r\d+_a\d+$")


def _ensure_within_root(target: Path, root: Path, label: str) -> Path:
    real_root = Path(os.path.realpath(root))
    real_target = Path(os.path.realpath(target))
    if real_target == real_root or not real_target.is_relative_to(real_root):
        raise BakeoffError(
            f"{label} escapes root directory '{real_root}': {target}"
        )
    return target


class BakeoffError(RuntimeError):
    """Raised when bake-off preconditions, execution, or cleanup fail."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(slots=True)
class BakeoffCandidateResult:
    """Per-agent outcome from a parallel bake-off run."""

    agent_name: str
    worktree_id: int
    branch_name: str
    worktree_path: Path
    status: str
    check_exit_code: int | None
    diff_path: Path | None
    check_summary: str


@dataclass(slots=True)
class BakeoffRunSummary:
    """Aggregate summary returned by `run_bakeoff`."""

    run_id: str
    base_commit: str
    results: list[BakeoffCandidateResult]
    warnings: list[str]


@dataclass(slots=True)
class CleanSummary:
    """Summary of removed worktrees, branches, and pruned staging logs."""

    removed_worktrees: int
    removed_branches: int
    pruned_logs: int
    warnings: list[str]


@dataclass(slots=True)
class _PreparedCandidate:
    agent_name: str
    slot: int
    worktree_id: int
    branch_name: str
    worktree_path: Path
    adapter: BaseAdapter
    executable: str
    stream_log_path: Path


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_FORMAT)


def _truncate_snippet(text: str, max_chars: int = _SNIPPET_MAX_CHARS) -> str:
    cleaned = redact_secrets(text.strip())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[-max_chars:]


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        env=env,
        check=False,
    )


def _verify_git_repo_with_head(repo_root: Path) -> str:
    """Verify `repo_root` is a git repo top-level with a valid HEAD commit."""
    try:
        top = _run_git(repo_root, ["rev-parse", "--show-toplevel"])
    except OSError as exc:
        raise BakeoffError(f"git executable unavailable: {exc}") from exc

    if top.returncode != 0:
        detail = top.stderr.strip() or top.stdout.strip() or f"exit={top.returncode}"
        raise BakeoffError(f"Bake-off requires a valid git repository: {detail}")

    toplevel = top.stdout.rstrip("\r\n")
    if not toplevel or os.path.normcase(os.path.realpath(toplevel)) != os.path.normcase(
        os.path.realpath(repo_root)
    ):
        raise BakeoffError(
            f"Bake-off repo_root must be the top-level root of a git repository: {repo_root}"
        )

    head = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    if head.returncode != 0 or not head.stdout.strip():
        raise BakeoffError(
            "Repository has no valid HEAD commit (unborn HEAD); create a commit before running bake-off."
        )
    return head.stdout.strip()


def _check_working_tree_cleanliness(
    repo_root: Path,
    base_commit: str,
    *,
    allow_dirty: bool,
) -> list[str]:
    """Ensure the main repository working tree is clean unless `allow_dirty=True`."""
    try:
        status_proc = _run_git(
            repo_root,
            ["-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
        )
    except OSError as exc:
        raise BakeoffError(f"Failed to check git status: {exc}") from exc

    if status_proc.returncode != 0:
        detail = status_proc.stderr.strip() or f"exit={status_proc.returncode}"
        raise BakeoffError(f"git status --porcelain failed: {detail}")

    raw_lines = [line for line in status_proc.stdout.splitlines() if line]
    dirty_lines = non_rika_status_lines(raw_lines)
    if not dirty_lines:
        return []

    if not allow_dirty:
        raise BakeoffError(
            f"Git working tree is dirty ({len(dirty_lines)} uncommitted change(s)); "
            "commit or stash changes, or pass --allow-dirty."
        )

    return [
        f"Working tree is dirty ({len(dirty_lines)} uncommitted change(s)); "
        f"bake-off worktrees snapshot HEAD {base_commit[:12]} only."
    ]


def _load_config_or_raise(rika_dir: Path) -> RikaConfig:
    try:
        return load_config(rika_dir)
    except (FileNotFoundError, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise BakeoffError(f"Failed to load .rika/config.toml: {exc}") from exc


def _prepare_ready_adapters(
    cfg: RikaConfig,
    ready_agents: list[str],
) -> dict[str, tuple[BaseAdapter, str]]:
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
            raise BakeoffError(str(exc)) from exc
        executable = (resolve_adapter_binary(profile) or [profile.adapter])[0]
        adapters[name] = (adapter, executable)
    return adapters


def _partition_cooldowns(
    db: Database,
    enabled_agents: list[str],
    now: datetime,
) -> tuple[list[str], dict[str, str]]:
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


def _rollback_created_worktrees(
    repo_root: Path,
    created: list[tuple[str, Path]],
    run_dir: Path,
) -> None:
    for branch_name, wt_path in reversed(created):
        try:
            if wt_path.exists():
                _run_git(repo_root, ["worktree", "remove", "--force", str(wt_path)])
                if wt_path.exists():
                    shutil.rmtree(wt_path, ignore_errors=True)
        except OSError:
            shutil.rmtree(wt_path, ignore_errors=True)
        try:
            _run_git(repo_root, ["branch", "-D", branch_name])
        except OSError:
            pass
    try:
        _run_git(repo_root, ["worktree", "prune"])
    except OSError:
        pass
    try:
        if run_dir.is_dir() and not any(run_dir.iterdir()):
            run_dir.rmdir()
    except OSError:
        pass


def _create_candidate_worktrees(
    *,
    repo_root: Path,
    wt_base: Path,
    staging_root: Path,
    run_id: str,
    base_commit: str,
    ready_agents: list[str],
    adapters: dict[str, tuple[BaseAdapter, str]],
    db: Database,
    lease_token: str,
) -> list[_PreparedCandidate]:
    run_dir = wt_base / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)

    created_git: list[tuple[str, Path]] = []
    inserted_ids: list[int] = []
    prepared: list[_PreparedCandidate] = []

    try:
        planned_paths: list[tuple[str, str, Path, Path]] = []
        for agent_name in ready_agents:
            branch_name = f"rika/{run_id}/{agent_name}"
            wt_path = _ensure_within_root(
                run_dir / agent_name,
                run_dir,
                f"Worktree path for '{agent_name}'",
            )
            stream_log_path = _ensure_within_root(
                streams_dir / f"bakeoff_{run_id}_{agent_name}.ndjson",
                streams_dir,
                f"Stream log path for '{agent_name}'",
            )
            planned_paths.append((agent_name, branch_name, wt_path, stream_log_path))

        for agent_name, branch_name, wt_path, _ in planned_paths:
            try:
                proc = _run_git(
                    repo_root,
                    ["worktree", "add", "-b", branch_name, str(wt_path), base_commit],
                )
            except OSError as exc:
                raise BakeoffError(
                    f"Failed to create git worktree for '{agent_name}': {exc}"
                ) from exc

            if proc.returncode != 0:
                detail = proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}"
                raise BakeoffError(
                    f"git worktree add failed for '{agent_name}': {detail}"
                )

            created_git.append((branch_name, wt_path))

        for slot, (agent_name, branch_name, wt_path, stream_log_path) in enumerate(
            planned_paths
        ):
            wt_id = db.create_worktree(
                run_id=run_id,
                agent_name=agent_name,
                branch_name=branch_name,
                path=str(wt_path),
                base_commit=base_commit,
                lease_token=lease_token,
            )
            inserted_ids.append(wt_id)
            adapter, executable = adapters[agent_name]
            prepared.append(
                _PreparedCandidate(
                    agent_name=agent_name,
                    slot=slot,
                    worktree_id=wt_id,
                    branch_name=branch_name,
                    worktree_path=wt_path,
                    adapter=adapter,
                    executable=executable,
                    stream_log_path=stream_log_path,
                )
            )
    except BaseException:
        _rollback_created_worktrees(repo_root, created_git, run_dir)
        for wt_id in inserted_ids:
            try:
                db.update_worktree_result(
                    wt_id,
                    "ERROR",
                    None,
                    "Worktree setup rolled back",
                    lease_token=lease_token,
                )
            except (LeaseError, LookupError, sqlite3.Error):
                pass
        raise

    return prepared


async def _heartbeat_loop(db: Database, lease_token: str) -> None:
    while True:
        await asyncio.sleep(_HEARTBEAT_INTERVAL_SEC)
        db.renew_lease(lease_token, ttl_sec=_LEASE_TTL_SEC)


async def _abort_on_heartbeat_done(
    heartbeat_task: asyncio.Task[None],
    pending_tasks: set[asyncio.Task[Any]],
    all_tasks: list[asyncio.Task[Any]],
) -> NoReturn:
    for task in pending_tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*all_tasks, return_exceptions=True)
    if heartbeat_task.cancelled():
        raise asyncio.CancelledError()
    hb_exc = heartbeat_task.exception()
    raise BakeoffError(f"Domain lease lost during bake-off execution: {hb_exc}") from hb_exc


class _ProcessTracker:
    """Register and unregister a spawned subprocess in `active_processes`."""

    def __init__(
        self,
        db: Database,
        *,
        executable: str,
        agent_name: str,
        command: str,
        lease_token: str,
    ) -> None:
        self._db = db
        self._executable = executable
        self._agent_name = agent_name
        self._command = command
        self._lease_token = lease_token
        self._pid: int | None = None

    def on_spawn(self, pid: int, pgid: int | None, create_time: float | None) -> None:
        self._pid = pid
        try:
            self._db.register_process(
                pid=pid,
                pgid=pgid,
                create_time=create_time,
                executable=self._executable,
                agent_name=self._agent_name,
                command=self._command,
                round_no=None,
                lease_token=self._lease_token,
            )
        except (LeaseError, sqlite3.Error):
            pass

    def unregister(self) -> None:
        if self._pid is not None:
            try:
                self._db.unregister_process(self._pid, lease_token=self._lease_token)
            except (LeaseError, sqlite3.Error):
                pass


async def _run_tracked_subprocess(
    argv: list[str],
    *,
    cwd: Path,
    timeout_sec: float,
    env: dict[str, str],
    unset_env: Iterable[str] | None = None,
    db: Database,
    agent_name: str,
    command_label: str,
    lease_token: str,
) -> RunOutput:
    """Execute a subprocess tracked in `active_processes` and bounded by `timeout_sec`."""
    tracker = _ProcessTracker(
        db,
        executable=argv[0],
        agent_name=agent_name,
        command=command_label,
        lease_token=lease_token,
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


async def _run_tracked_turn(
    candidate: _PreparedCandidate,
    *,
    prompt: str,
    staging_dir: Path,
    timeout_sec: int,
    env: dict[str, str],
    db: Database,
    lease_token: str,
    on_event: Callable[[StreamEvent], None] | None,
) -> TurnResult:
    """Execute one authoring turn in `WORKTREE_WRITE` mode with process tracking."""
    tracker = _ProcessTracker(
        db,
        executable=candidate.executable,
        agent_name=candidate.agent_name,
        command="bakeoff",
        lease_token=lease_token,
    )
    try:
        return await candidate.adapter.run_turn(
            prompt=prompt,
            cwd=candidate.worktree_path,
            staging_dir=staging_dir,
            stream_log_path=candidate.stream_log_path,
            mode="WORKTREE_WRITE",
            session_id=None,
            timeout_sec=timeout_sec,
            env=env,
            on_event=on_event,
            on_spawn=tracker.on_spawn,
        )
    finally:
        tracker.unregister()


def _record_turn_outcome(
    *,
    db: Database,
    cfg: RikaConfig,
    agent_name: str,
    res: TurnResult,
    lease_token: str,
) -> str | None:
    """Persist `agent_health` and turn event without touching `agent_sessions`."""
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
            summary_md="Bake-off turn succeeded",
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


def _capture_git_diff_sync(wt_path: Path, base_commit: str) -> tuple[bool, str]:
    """Capture tracked, committed, and untracked changes vs `base_commit` via temp index."""
    with tempfile.TemporaryDirectory(prefix="rika_diff_") as tmp_dir:
        index_file = Path(tmp_dir) / "index"
        git_env = {**os.environ, "GIT_INDEX_FILE": str(index_file)}
        steps: list[tuple[str, list[str]]] = [
            ("git read-tree", ["read-tree", base_commit]),
            ("git add -N", ["add", "-N", "."]),
            ("git diff", ["-c", "core.quotepath=false", "diff", base_commit]),
        ]
        for label, args in steps:
            try:
                proc = _run_git(wt_path, args, env=git_env)
            except OSError as exc:
                return (False, redact_secrets(f"{label} failed: {exc}"))
            if proc.returncode != 0:
                detail = _truncate_snippet(
                    (proc.stderr or "").strip()
                    or (proc.stdout or "").strip()
                    or f"exit={proc.returncode}"
                )
                return (
                    False,
                    redact_secrets(f"{label} failed (exit={proc.returncode}): {detail}"),
                )
        return (True, proc.stdout)


async def _capture_and_publish_diff(
    *,
    wt_path: Path,
    base_commit: str,
    diff_abs: Path,
    db: Database,
    lease_token: str,
) -> tuple[bool, str]:
    """Capture, secret-redact, and atomically publish a candidate worktree `.diff`."""
    ok, payload = await asyncio.to_thread(_capture_git_diff_sync, wt_path, base_commit)
    if not ok:
        return (False, payload)

    with db.connect() as conn:
        db.assert_lease_held(conn, lease_token)

    atomic_write_text(diff_abs, redact_secrets(payload))
    return (True, "")


def _format_cmd_failure(
    label: str,
    *,
    out: RunOutput | None = None,
    exc: OSError | None = None,
    timeout_sec: int,
) -> tuple[int | None, str]:
    if exc is not None:
        return (None, redact_secrets(f"{label} failed: {exc}"))
    assert out is not None
    snippet = _truncate_snippet(out.stderr.strip() or out.stdout.strip())
    if out.timed_out:
        msg = f"{label} timed out after {timeout_sec}s"
        if snippet:
            msg += f": {snippet}"
        return (None, redact_secrets(msg))
    msg = f"{label} failed (exit={out.exit_code})"
    if snippet:
        msg += f": {snippet}"
    return (out.exit_code, redact_secrets(msg))


def _bound_summary(text: str) -> str:
    redacted = redact_secrets(text)
    if len(redacted) <= _CHECK_SUMMARY_MAX_CHARS:
        return redacted
    return redacted[:_CHECK_SUMMARY_MAX_CHARS]


async def _run_single_check_step(
    label: str,
    argv: list[str],
    *,
    candidate: _PreparedCandidate,
    timeout_sec: int,
    slot_env: dict[str, str],
    db: Database,
    lease_token: str,
) -> tuple[bool, int | None, str, int]:
    try:
        out = await _run_tracked_subprocess(
            argv,
            cwd=candidate.worktree_path,
            timeout_sec=float(timeout_sec),
            env=slot_env,
            unset_env=("RIKA_NESTED",),
            db=db,
            agent_name=candidate.agent_name,
            command_label=f"bakeoff:{label}",
            lease_token=lease_token,
        )
    except OSError as exc:
        code, msg = _format_cmd_failure(label, exc=exc, timeout_sec=timeout_sec)
        return (False, code, msg, 0)

    if out.timed_out or out.exit_code != 0:
        code, msg = _format_cmd_failure(label, out=out, timeout_sec=timeout_sec)
        return (False, code, msg, out.duration_ms)

    snippet = _truncate_snippet(out.stdout.strip() or out.stderr.strip())
    msg = f"{label}: PASS" + (f" ({snippet})" if snippet else "")
    return (True, 0, redact_secrets(msg), out.duration_ms)


def _format_lifecycle_detail(
    stage: Literal["bootstrap", "authoring", "diff", "checks"],
    *,
    status: str | None = None,
    exit_code: int | None = None,
) -> str:
    """Format a concise single-line lifecycle detail string for stream badges."""
    if stage == "bootstrap":
        return (
            f"Bootstrap failed (exit {exit_code})"
            if exit_code is not None
            else "Bootstrap failed"
        )
    if stage == "authoring":
        return f"Authoring failed ({status or 'ERROR'})"
    if stage == "diff":
        return "Diff capture failed"
    if status == "PASSED":
        return "Checks passed (exit 0)"
    return (
        f"Checks failed (exit {exit_code})"
        if exit_code is not None
        else "Checks failed"
    )


def _emit_lifecycle_event(
    stream_log_path: Path,
    agent_name: str,
    *,
    kind: Literal["stdout", "stderr", "status", "tool"] = "status",
    text: str,
    activity: ActivityState,
    detail: str,
    sub_activity: str | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> None:
    """Emit a sequential lifecycle telemetry event outside active `run_turn()`."""
    append_stream_event(
        stream_log_path,
        StreamEvent(
            agent_name=agent_name,
            kind=kind,
            text=redact_secrets(text),
            timestamp=_format_utc(_utc_now()),
            activity=activity,
            detail=detail,
            sub_activity=sub_activity,
        ),
        on_event=on_event,
    )


async def _run_verification_checks(
    candidate: _PreparedCandidate,
    *,
    cfg: RikaConfig,
    slot_env: dict[str, str],
    db: Database,
    lease_token: str,
    check_lock: asyncio.Lock | None,
    stream_log_path: Path | None = None,
    agent_name: str | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> tuple[Literal["PASSED", "FAILED"], int | None, str, int]:
    """Run fail-fast `lint_cmd` -> `test_cmd` (serialized when `check_lock` is set)."""
    lint_cmd = cfg.bakeoff.lint_cmd
    test_cmd = cfg.bakeoff.test_cmd
    if not lint_cmd and not test_cmd:
        return ("PASSED", 0, "No lint_cmd or test_cmd configured; checks passed.", 0)

    resolved_log_path = (
        candidate.stream_log_path if stream_log_path is None else stream_log_path
    )
    resolved_agent_name = candidate.agent_name if agent_name is None else agent_name

    async def _execute_checks() -> tuple[Literal["PASSED", "FAILED"], int | None, str, int]:
        parts: list[str] = []
        total_ms = 0
        timeout_sec = cfg.bakeoff.command_timeout_sec

        if lint_cmd:
            _emit_lifecycle_event(
                resolved_log_path,
                resolved_agent_name,
                text="lint_cmd started",
                activity="validating",
                detail="Running lint_cmd",
                sub_activity="lint",
                on_event=on_event,
            )
            ok, exit_code, summary, duration_ms = await _run_single_check_step(
                "lint_cmd",
                lint_cmd,
                candidate=candidate,
                timeout_sec=timeout_sec,
                slot_env=slot_env,
                db=db,
                lease_token=lease_token,
            )
            total_ms += duration_ms
            parts.append(summary)
            if not ok:
                return ("FAILED", exit_code, _bound_summary("; ".join(parts)), total_ms)

        if test_cmd:
            _emit_lifecycle_event(
                resolved_log_path,
                resolved_agent_name,
                text="test_cmd started",
                activity="testing",
                detail="Running test_cmd",
                sub_activity="test",
                on_event=on_event,
            )
            ok, exit_code, summary, duration_ms = await _run_single_check_step(
                "test_cmd",
                test_cmd,
                candidate=candidate,
                timeout_sec=timeout_sec,
                slot_env=slot_env,
                db=db,
                lease_token=lease_token,
            )
            total_ms += duration_ms
            parts.append(summary)
            if not ok:
                return ("FAILED", exit_code, _bound_summary("; ".join(parts)), total_ms)

        return ("PASSED", 0, _bound_summary("; ".join(parts)), total_ms)

    if check_lock is not None:
        async with check_lock:
            return await _execute_checks()
    return await _execute_checks()


def _record_error_check_result(
    candidate: _PreparedCandidate,
    *,
    db: Database,
    lease_token: str,
    summary_raw: str,
    exit_code: int | None,
    duration_ms: int | None,
) -> BakeoffCandidateResult:
    summary = _bound_summary(summary_raw)
    db.update_worktree_result(
        candidate.worktree_id,
        "ERROR",
        exit_code,
        summary,
        lease_token=lease_token,
    )
    db.log_event(
        None,
        candidate.agent_name,
        "BAKEOFF_CHECK",
        summary_md=summary,
        exit_code=exit_code,
        duration_ms=duration_ms,
        lease_token=lease_token,
    )
    return BakeoffCandidateResult(
        agent_name=candidate.agent_name,
        worktree_id=candidate.worktree_id,
        branch_name=candidate.branch_name,
        worktree_path=candidate.worktree_path,
        status="ERROR",
        check_exit_code=exit_code,
        diff_path=None,
        check_summary=summary,
    )


async def _run_candidate(
    candidate: _PreparedCandidate,
    *,
    run_id: str,
    base_commit: str,
    prompt: str,
    rika_dir: Path,
    staging_dir: Path,
    cfg: RikaConfig,
    db: Database,
    lease_token: str,
    check_lock: asyncio.Lock | None,
    on_event: Callable[[StreamEvent], None] | None,
) -> BakeoffCandidateResult:
    """Run `bootstrap_cmd -> run_turn -> temp-index diff -> verification` for one agent."""
    slot_env = {
        **os.environ,
        "RIKA_AGENT_SLOT": str(candidate.slot),
        "RIKA_PORT_OFFSET": str(candidate.slot * 100),
    }

    if cfg.bakeoff.bootstrap_cmd:
        _emit_lifecycle_event(
            candidate.stream_log_path,
            candidate.agent_name,
            text="bootstrap_cmd started",
            activity="validating",
            detail="Running bootstrap_cmd",
            sub_activity="bootstrap",
            on_event=on_event,
        )
        ok, bs_code, bs_summary, bs_ms = await _run_single_check_step(
            "bootstrap_cmd",
            cfg.bakeoff.bootstrap_cmd,
            candidate=candidate,
            timeout_sec=cfg.bakeoff.command_timeout_sec,
            slot_env=slot_env,
            db=db,
            lease_token=lease_token,
        )
        if not ok:
            _emit_lifecycle_event(
                candidate.stream_log_path,
                candidate.agent_name,
                kind="stderr",
                text=bs_summary,
                activity="error",
                detail=_format_lifecycle_detail("bootstrap", exit_code=bs_code),
                sub_activity="bootstrap",
                on_event=on_event,
            )
            return _record_error_check_result(
                candidate,
                db=db,
                lease_token=lease_token,
                summary_raw=bs_summary,
                exit_code=bs_code,
                duration_ms=bs_ms,
            )

    _emit_lifecycle_event(
        candidate.stream_log_path,
        candidate.agent_name,
        text="Authoring turn started",
        activity="coding",
        detail="Authoring in worktree",
        sub_activity=None,
        on_event=on_event,
    )
    try:
        turn_res = await _run_tracked_turn(
            candidate,
            prompt=prompt,
            staging_dir=staging_dir,
            timeout_sec=cfg.room.round_timeout_sec,
            env=slot_env,
            db=db,
            lease_token=lease_token,
            on_event=on_event,
        )
    except (asyncio.CancelledError, LeaseError):
        raise
    except Exception as exc:
        turn_res = TurnResult(
            status="ERROR",
            cli_session_id=None,
            artifact_path=None,
            exit_code=None,
            stderr_snippet=redact_secrets(str(exc)),
            cooldown_sec=None,
            duration_ms=0,
        )

    turn_err = _record_turn_outcome(
        db=db,
        cfg=cfg,
        agent_name=candidate.agent_name,
        res=turn_res,
        lease_token=lease_token,
    )
    if turn_err is not None:
        summary = _bound_summary(turn_err)
        db.update_worktree_result(
            candidate.worktree_id,
            "ERROR",
            None,
            summary,
            lease_token=lease_token,
        )
        _emit_lifecycle_event(
            candidate.stream_log_path,
            candidate.agent_name,
            kind="stderr",
            text=summary,
            activity="error",
            detail=_format_lifecycle_detail("authoring", status=turn_res.status),
            sub_activity=None,
            on_event=on_event,
        )
        return BakeoffCandidateResult(
            agent_name=candidate.agent_name,
            worktree_id=candidate.worktree_id,
            branch_name=candidate.branch_name,
            worktree_path=candidate.worktree_path,
            status="ERROR",
            check_exit_code=None,
            diff_path=None,
            check_summary=summary,
        )

    _emit_lifecycle_event(
        candidate.stream_log_path,
        candidate.agent_name,
        text="Capturing worktree diff",
        activity="validating",
        detail="Capturing worktree diff",
        sub_activity="diff",
        on_event=on_event,
    )
    try:
        diff_rel, diff_abs = queries.resolve_worktree_diff_path(
            rika_dir.parent,
            run_id,
            candidate.agent_name,
        )
    except QueryError as exc:
        raise BakeoffError(str(exc)) from exc
    diff_ok, diff_err = await _capture_and_publish_diff(
        wt_path=candidate.worktree_path,
        base_commit=base_commit,
        diff_abs=diff_abs,
        db=db,
        lease_token=lease_token,
    )
    if not diff_ok:
        _emit_lifecycle_event(
            candidate.stream_log_path,
            candidate.agent_name,
            kind="stderr",
            text=diff_err,
            activity="error",
            detail=_format_lifecycle_detail("diff"),
            sub_activity="diff",
            on_event=on_event,
        )
        return _record_error_check_result(
            candidate,
            db=db,
            lease_token=lease_token,
            summary_raw=diff_err,
            exit_code=None,
            duration_ms=None,
        )

    status, check_exit_code, check_summary, check_ms = await _run_verification_checks(
        candidate,
        cfg=cfg,
        slot_env=slot_env,
        db=db,
        lease_token=lease_token,
        check_lock=check_lock,
        stream_log_path=candidate.stream_log_path,
        agent_name=candidate.agent_name,
        on_event=on_event,
    )
    db.log_event(
        None,
        candidate.agent_name,
        "BAKEOFF_CHECK",
        summary_md=check_summary,
        artifact_path=diff_rel,
        exit_code=check_exit_code,
        duration_ms=check_ms,
        lease_token=lease_token,
    )
    db.update_worktree_result(
        candidate.worktree_id,
        status,
        check_exit_code,
        check_summary,
        lease_token=lease_token,
    )
    _emit_lifecycle_event(
        candidate.stream_log_path,
        candidate.agent_name,
        kind="status" if status == "PASSED" else "stderr",
        text=check_summary,
        activity="done" if status == "PASSED" else "error",
        detail=_format_lifecycle_detail(
            "checks",
            status=status,
            exit_code=check_exit_code,
        ),
        sub_activity=None,
        on_event=on_event,
    )
    return BakeoffCandidateResult(
        agent_name=candidate.agent_name,
        worktree_id=candidate.worktree_id,
        branch_name=candidate.branch_name,
        worktree_path=candidate.worktree_path,
        status=status,
        check_exit_code=check_exit_code,
        diff_path=diff_abs,
        check_summary=check_summary,
    )


async def _execute_bakeoff_async(
    candidates: list[_PreparedCandidate],
    *,
    run_id: str,
    base_commit: str,
    prompt: str,
    rika_dir: Path,
    staging_dir: Path,
    cfg: RikaConfig,
    db: Database,
    lease_token: str,
    on_event: Callable[[StreamEvent], None] | None,
) -> dict[str, BakeoffCandidateResult]:
    if not candidates:
        return {}

    heartbeat_task = asyncio.create_task(_heartbeat_loop(db, lease_token))
    check_lock = None if cfg.bakeoff.test_parallel else asyncio.Lock()

    task_to_agent: dict[asyncio.Task[BakeoffCandidateResult], str] = {}
    for cand in candidates:
        task = asyncio.create_task(
            _run_candidate(
                cand,
                run_id=run_id,
                base_commit=base_commit,
                prompt=prompt,
                rika_dir=rika_dir,
                staging_dir=staging_dir,
                cfg=cfg,
                db=db,
                lease_token=lease_token,
                check_lock=check_lock,
                on_event=on_event,
            )
        )
        task_to_agent[task] = cand.agent_name

    all_tasks = list(task_to_agent.keys())
    pending_tasks: set[asyncio.Task[BakeoffCandidateResult]] = set(all_tasks)
    results: dict[str, BakeoffCandidateResult] = {}

    try:
        while pending_tasks:
            if heartbeat_task.done():
                await _abort_on_heartbeat_done(heartbeat_task, pending_tasks, all_tasks)

            watch_set: set[asyncio.Task[Any]] = set(pending_tasks)
            watch_set.add(heartbeat_task)
            done, _ = await asyncio.wait(watch_set, return_when=asyncio.FIRST_COMPLETED)

            if heartbeat_task in done:
                await _abort_on_heartbeat_done(heartbeat_task, pending_tasks, all_tasks)

            for task in done:
                if task not in task_to_agent:
                    continue
                pending_tasks.discard(task)
                agent_name = task_to_agent[task]
                if task.cancelled():
                    for pt in pending_tasks:
                        if not pt.done():
                            pt.cancel()
                    await asyncio.gather(*all_tasks, return_exceptions=True)
                    raise asyncio.CancelledError()

                exc = task.exception()
                if exc is not None:
                    for pt in pending_tasks:
                        if not pt.done():
                            pt.cancel()
                    await asyncio.gather(*all_tasks, return_exceptions=True)
                    if isinstance(exc, LeaseError):
                        raise BakeoffError(
                            f"Domain lease lost during bake-off execution: {exc}"
                        ) from exc
                    raise exc

                results[agent_name] = task.result()
    finally:
        for task in all_tasks:
            if not task.done():
                task.cancel()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)
        if not heartbeat_task.done():
            heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)

    return results


def _rebuild_manifest(
    rika_dir: Path,
    db: Database,
    cfg: RikaConfig,
    lease_token: str,
    *,
    include_active_diffs: bool,
) -> None:
    try:
        with db.connect() as conn:
            db.assert_lease_held(conn, lease_token)
    except LeaseError as exc:
        raise BakeoffError(f"Lost domain lease before updating MANIFEST.md: {exc}") from exc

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
                raise BakeoffError(str(exc)) from exc
            if diff_abs.is_file():
                active_diff_paths.append(diff_rel)

    entries = build_manifest_entries(
        rika_dir,
        max_round=int(room["current_round"]),
        active_diff_paths=active_diff_paths,
    )
    manifest_md = render_manifest_md(entries, cfg.budgets.manifest_max_chars)
    atomic_write_text(rika_dir / "MANIFEST.md", manifest_md)


def _open_and_lease_room(
    repo_root: Path,
    command: str,
) -> tuple[Path, Path, Database, str]:
    """Validate `.rika/state.sqlite`, run startup recovery, and acquire domain lease."""
    repo_root = Path(repo_root)
    rika_dir = repo_root / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise BakeoffError(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)

    try:
        lease_token = db.acquire_lease(
            command=command,
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        )
    except LeaseError as exc:
        raise BakeoffError(f"Could not acquire domain lease: {exc}") from exc

    return repo_root, rika_dir, db, lease_token


def run_bakeoff(
    repo_root: Path,
    spec: str | None = None,
    *,
    allow_dirty: bool = False,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> BakeoffRunSummary:
    """Run parallel out-of-tree `git worktree` bake-off across enabled ready agents."""
    repo_root, rika_dir, db, lease_token = _open_and_lease_room(repo_root, "bakeoff")

    room_marked_running = False
    completed_cleanly = False

    try:
        cfg = _load_config_or_raise(rika_dir)

        try:
            room = db.get_room()
        except KeyError as exc:
            raise BakeoffError(str(exc)) from exc

        if room["phase"] not in ("LOCKED", "BAKEOFF"):
            raise BakeoffError(
                f"Cannot run 'bakeoff' while domain is in phase {room['phase']}; "
                "lock at least one decision first ('rika lock')."
            )

        if room["status"] == "ERROR":
            raise BakeoffError(
                "Cannot run 'bakeoff' while domain status is ERROR. "
                "Resolve repository cleanliness issues and run 'rika critique' first "
                "(or 'rika lock' then 'rika critique' if in BAKEOFF)."
            )

        enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
        if not enabled_agents:
            raise BakeoffError("No enabled agents configured in .rika/config.toml.")

        try:
            wt_base = get_worktree_root(repo_root, cfg.bakeoff.worktree_root)
        except (ValueError, OSError) as exc:
            raise BakeoffError(str(exc)) from exc

        base_commit = _verify_git_repo_with_head(repo_root)
        warnings = _check_working_tree_cleanliness(
            repo_root, base_commit, allow_dirty=allow_dirty
        )

        now = _utc_now()
        ready_agents, cooled_down = _partition_cooldowns(db, enabled_agents, now)
        if not ready_agents:
            for name, cooldown_until in cooled_down.items():
                db.log_event(
                    None,
                    name,
                    "COOLDOWN_SKIPPED",
                    summary_md=f"Skipped bake-off due to active cooldown until {cooldown_until}",
                    lease_token=lease_token,
                )
            raise BakeoffError(
                "All enabled agents are on active cooldown; "
                "run 'rika status --clear-cooldown all' or wait for cooldown expiry."
            )

        adapters = _prepare_ready_adapters(cfg, ready_agents)

        run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        db.set_room_state(status="RUNNING", lease_token=lease_token)
        room_marked_running = True

        staging_root = get_staging_root(repo_root)
        staging_dir = staging_root / f"bakeoff_{run_id}"
        staging_dir.mkdir(parents=True, exist_ok=True)

        try:
            candidates = _create_candidate_worktrees(
                repo_root=repo_root,
                wt_base=wt_base,
                staging_root=staging_root,
                run_id=run_id,
                base_commit=base_commit,
                ready_agents=ready_agents,
                adapters=adapters,
                db=db,
                lease_token=lease_token,
            )
        except BaseException:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        db.set_room_state(phase="BAKEOFF", status="RUNNING", lease_token=lease_token)

        results_by_agent: dict[str, BakeoffCandidateResult] = {}
        for name, cooldown_until in cooled_down.items():
            db.log_event(
                None,
                name,
                "COOLDOWN_SKIPPED",
                summary_md=f"Skipped bake-off due to active cooldown until {cooldown_until}",
                lease_token=lease_token,
            )
            wt_id = db.create_worktree(
                run_id=run_id,
                agent_name=name,
                branch_name="",
                path="",
                base_commit=base_commit,
                lease_token=lease_token,
            )
            db.update_worktree_result(
                wt_id,
                "ERROR",
                None,
                "COOLDOWN_SKIPPED",
                lease_token=lease_token,
            )
            results_by_agent[name] = BakeoffCandidateResult(
                agent_name=name,
                worktree_id=wt_id,
                branch_name="",
                worktree_path=Path(""),
                status="ERROR",
                check_exit_code=None,
                diff_path=None,
                check_summary="COOLDOWN_SKIPPED",
            )

        try:
            brief_md = queries.read_contained_text(
                rika_dir / "BRIEF.md",
                rika_dir,
                missing_is_ok=True,
            )
            decisions_md = queries.read_contained_text(
                rika_dir / "DECISIONS.md",
                rika_dir,
                missing_is_ok=True,
            )
        except QueryError as exc:
            raise BakeoffError(str(exc)) from exc
        prompt = build_bakeoff_prompt(
            brief_md=brief_md,
            decisions_md=decisions_md,
            spec_addendum=spec,
        )

        candidate_results = asyncio.run(
            _execute_bakeoff_async(
                candidates,
                run_id=run_id,
                base_commit=base_commit,
                prompt=prompt,
                rika_dir=rika_dir,
                staging_dir=staging_dir,
                cfg=cfg,
                db=db,
                lease_token=lease_token,
                on_event=on_event,
            )
        )
        results_by_agent.update(candidate_results)

        _rebuild_manifest(rika_dir, db, cfg, lease_token, include_active_diffs=True)

        try:
            db.set_room_state(status="IDLE", lease_token=lease_token)
        except LeaseError as exc:
            raise BakeoffError(f"Lost domain lease before finalizing bake-off: {exc}") from exc
        completed_cleanly = True

        ordered_results = [results_by_agent[name] for name in enabled_agents]
        return BakeoffRunSummary(
            run_id=run_id,
            base_commit=base_commit,
            results=ordered_results,
            warnings=warnings,
        )
    finally:
        if room_marked_running and not completed_cleanly:
            try:
                db.set_room_state(status="IDLE", lease_token=lease_token)
            except (LeaseError, sqlite3.Error):
                pass
        try:
            db.release_lease(lease_token)
        except LeaseError:
            pass


def _parse_branch_list(output: str) -> tuple[list[str], str | None]:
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


def _remove_worktree_entry(
    repo_root: Path,
    wt_path: Path,
    run_id: str,
    warnings: list[str],
) -> bool:
    existed = wt_path.exists() or wt_path.is_symlink()
    if existed:
        try:
            _run_git(repo_root, ["worktree", "remove", "--force", str(wt_path)])
        except OSError as exc:
            warnings.append(f"git worktree remove failed for '{wt_path}': {exc}")
        if wt_path.exists() or wt_path.is_symlink():
            shutil.rmtree(wt_path, ignore_errors=True)

    run_dir = wt_path.parent
    if run_id and run_dir.name == run_id and run_dir.is_dir():
        try:
            if not any(run_dir.iterdir()):
                run_dir.rmdir()
        except OSError:
            pass

    if existed and (wt_path.exists() or wt_path.is_symlink()):
        warnings.append(f"Worktree directory remained after cleanup: {wt_path}")
        return False
    return existed


def _cleanup_rika_branches(
    repo_root: Path,
    db_branches: list[str],
    warnings: list[str],
) -> int:
    current_branch: str | None = None
    git_branches: list[str] = []
    try:
        cur_proc = _run_git(repo_root, ["branch", "--show-current"])
        if cur_proc.returncode == 0:
            current_branch = cur_proc.stdout.strip() or None
        list_proc = _run_git(repo_root, ["branch", "--list", "rika/*"])
        if list_proc.returncode == 0:
            git_branches, star_branch = _parse_branch_list(list_proc.stdout)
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
        if current_branch is not None and branch == current_branch:
            warnings.append(
                f"Skipped deleting currently checked-out branch '{branch}'."
            )
            continue
        try:
            del_proc = _run_git(repo_root, ["branch", "-D", branch])
        except OSError as exc:
            warnings.append(f"Failed to delete branch '{branch}': {exc}")
            continue
        if del_proc.returncode == 0:
            removed_branches += 1
        elif "not found" not in (del_proc.stderr or "").lower():
            detail = del_proc.stderr.strip() or del_proc.stdout.strip() or f"exit={del_proc.returncode}"
            warnings.append(f"Failed to delete branch '{branch}': {detail}")
    return removed_branches


def _path_latest_mtime(path: Path) -> float | None:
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


def _prune_staging_logs(
    repo_root: Path,
    warnings: list[str],
    *,
    max_age_sec: float | None = None,
    now_ts: float | None = None,
) -> int:
    pruned = 0
    cutoff = (
        (time.time() if now_ts is None else now_ts) - max_age_sec
        if max_age_sec is not None
        else None
    )

    def _is_eligible(target: Path) -> bool:
        if cutoff is None:
            return True
        latest = _path_latest_mtime(target)
        return latest is not None and latest < cutoff

    staging_root = get_staging_root(repo_root)
    streams_dir = staging_root / "streams"
    if streams_dir.is_dir():
        for item in sorted(streams_dir.glob("*.ndjson")):
            if (item.is_file() or item.is_symlink()) and _is_eligible(item):
                try:
                    item.unlink()
                    pruned += 1
                except OSError as exc:
                    warnings.append(f"Failed to remove stream log '{item}': {exc}")

    if staging_root.is_dir():
        for entry in sorted(staging_root.iterdir()):
            if (
                (
                    entry.name.startswith("bakeoff_")
                    or _ROUND_STAGING_DIR_RE.fullmatch(entry.name) is not None
                )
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


def run_clean(
    repo_root: Path,
    *,
    clean_all: bool = False,
) -> CleanSummary:
    """Safely remove bake-off worktrees, `rika/*` branches, and optional staging logs."""
    repo_root, rika_dir, db, lease_token = _open_and_lease_room(repo_root, "clean")

    try:
        cfg = _load_config_or_raise(rika_dir)
        warnings: list[str] = []
        removed_worktrees = 0

        non_cleaned = [wt for wt in db.list_worktrees() if wt["status"] != "CLEANED"]
        db_branches: list[str] = []
        for wt in non_cleaned:
            raw_branch = str(wt.get("branch_name") or "").strip()
            if raw_branch.startswith("rika/"):
                db_branches.append(raw_branch)
            raw_path = str(wt.get("path") or "").strip()
            if raw_path:
                if _remove_worktree_entry(
                    repo_root,
                    Path(raw_path),
                    str(wt.get("run_id") or ""),
                    warnings,
                ):
                    removed_worktrees += 1

        try:
            prune_proc = _run_git(repo_root, ["worktree", "prune"])
            if prune_proc.returncode != 0 and non_cleaned:
                detail = prune_proc.stderr.strip() or f"exit={prune_proc.returncode}"
                warnings.append(f"git worktree prune failed: {detail}")
        except OSError as exc:
            if non_cleaned:
                warnings.append(f"git worktree prune failed: {exc}")

        removed_branches = _cleanup_rika_branches(repo_root, db_branches, warnings)

        for wt in non_cleaned:
            raw_path = str(wt.get("path") or "").strip()
            if raw_path:
                wt_path = Path(raw_path)
                if wt_path.exists() or wt_path.is_symlink():
                    continue
            db.mark_worktree_cleaned(int(wt["id"]), lease_token=lease_token)

        _rebuild_manifest(rika_dir, db, cfg, lease_token, include_active_diffs=True)

        pruned_logs = _prune_staging_logs(
            repo_root,
            warnings,
            max_age_sec=None if clean_all else _STAGING_LOG_EXPIRY_SEC,
        )

        return CleanSummary(
            removed_worktrees=removed_worktrees,
            removed_branches=removed_branches,
            pruned_logs=pruned_logs,
            warnings=warnings,
        )
    finally:
        try:
            db.release_lease(lease_token)
        except LeaseError:
            pass
