"""Parallel out-of-tree git worktree bake-off runner and safe cleanup."""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from rika import queries, worktrees
from rika.adapters import ActivityState, BaseAdapter, StreamEvent, TurnResult
from rika.blackboard import get_staging_root, get_worktree_root, redact_secrets
from rika.config import RikaConfig
from rika.db import Database, LeaseError
from rika.memory import load_prompt_memory
from rika.prompts import build_bakeoff_prompt
from rika.queries import QueryError

_HEARTBEAT_INTERVAL_SEC = worktrees.DEFAULT_HEARTBEAT_INTERVAL_SEC
_LEASE_TTL_SEC = worktrees.DEFAULT_LEASE_TTL_SEC
_STAGING_LOG_EXPIRY_SEC: float = 86400.0

_ProcessTracker = worktrees.ProcessTracker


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


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return worktrees.run_git(cwd, args, env=env, text=True)


def _bakeoff_run_git(
    cwd: Path,
    args: list[str],
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return _run_git(cwd, args, env=env)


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
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)
    stream_paths: dict[str, Path] = {}
    for agent_name in ready_agents:
        stream_paths[agent_name] = worktrees.ensure_within_root(
            streams_dir / f"bakeoff_{run_id}_{agent_name}.ndjson",
            streams_dir,
            f"Stream log path for '{agent_name}'",
            error_cls=BakeoffError,
        )

    created_map = worktrees.create_candidate_worktrees(
        repo_root,
        wt_base,
        ready_agents,
        run_id=run_id,
        base_commit=base_commit,
        run_git_fn=_bakeoff_run_git,
        error_cls=BakeoffError,
    )
    run_dir = wt_base / run_id
    inserted_ids: list[int] = []
    prepared: list[_PreparedCandidate] = []

    try:
        for slot, agent_name in enumerate(ready_agents):
            branch_name, wt_path = created_map[agent_name]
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
                    stream_log_path=stream_paths[agent_name],
                )
            )
    except BaseException:
        worktrees.rollback_created_worktrees(
            repo_root,
            list(created_map.values()),
            run_dir,
            run_id,
            [],
            run_git_fn=_bakeoff_run_git,
            error_cls=BakeoffError,
        )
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
    await worktrees.heartbeat_loop(
        db,
        lease_token,
        interval_sec=lambda: _HEARTBEAT_INTERVAL_SEC,
        ttl_sec=_LEASE_TTL_SEC,
    )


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
    return worktrees.record_turn_outcome(
        db=db,
        cfg=cfg,
        agent_name=agent_name,
        res=res,
        lease_token=lease_token,
        mode_label="Bake-off",
        error_cls=BakeoffError,
    )


def _capture_git_diff_sync(wt_path: Path, base_commit: str) -> tuple[bool, str]:
    """Capture tracked, committed, and untracked changes vs `base_commit` via temp index."""
    return worktrees.capture_git_diff_sync(
        wt_path,
        base_commit,
        run_git_fn=_bakeoff_run_git,
        error_cls=BakeoffError,
    )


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
    return await worktrees.run_single_check_step(
        label,
        argv,
        cwd=candidate.worktree_path,
        agent_name=candidate.agent_name,
        stream_log_path=candidate.stream_log_path,
        timeout_sec=float(timeout_sec),
        slot_env=slot_env,
        db=db,
        lease_token=lease_token,
        command="bakeoff",
        unset_env=("RIKA_NESTED",),
        error_cls=BakeoffError,
    )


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
    worktrees.emit_lifecycle_event(
        stream_log_path=stream_log_path,
        agent_name=agent_name,
        kind=kind,
        text=text,
        activity=activity,
        detail=detail,
        sub_activity=sub_activity,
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
    resolved_log_path = (
        candidate.stream_log_path if stream_log_path is None else stream_log_path
    )
    resolved_agent_name = candidate.agent_name if agent_name is None else agent_name
    return await worktrees.run_verification_checks(
        cwd=candidate.worktree_path,
        agent_name=resolved_agent_name,
        stream_log_path=resolved_log_path,
        lint_cmd=cfg.bakeoff.lint_cmd,
        test_cmd=cfg.bakeoff.test_cmd,
        check_timeout_sec=float(cfg.bakeoff.command_timeout_sec),
        slot_env=slot_env,
        check_lock=check_lock,
        db=db,
        lease_token=lease_token,
        command="bakeoff",
        unset_env=("RIKA_NESTED",),
        on_event=on_event,
        check_step_fn=lambda lbl, argv, **_kw: _run_single_check_step(
            lbl,
            argv,
            candidate=candidate,
            timeout_sec=cfg.bakeoff.command_timeout_sec,
            slot_env=slot_env,
            db=db,
            lease_token=lease_token,
        ),
        error_cls=BakeoffError,
    )


def _record_error_check_result(
    candidate: _PreparedCandidate,
    *,
    db: Database,
    lease_token: str,
    summary_raw: str,
    exit_code: int | None,
    duration_ms: int | None,
) -> BakeoffCandidateResult:
    summary = worktrees.bound_summary(summary_raw)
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
        summary = worktrees.bound_summary(turn_err)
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
    diff_ok, diff_err = await worktrees.capture_and_publish_diff(
        wt_path=candidate.worktree_path,
        base_commit=base_commit,
        diff_abs=diff_abs,
        db=db,
        lease_token=lease_token,
        capture_fn=lambda wt, bc: _capture_git_diff_sync(wt, bc),
        error_cls=BakeoffError,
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
                await worktrees.abort_on_heartbeat_done(
                    heartbeat_task,
                    pending_tasks,
                    all_tasks,
                    error_cls=BakeoffError,
                    label="bake-off execution",
                )

            watch_set: set[asyncio.Task[object]] = set(pending_tasks)
            watch_set.add(heartbeat_task)
            done, _ = await asyncio.wait(watch_set, return_when=asyncio.FIRST_COMPLETED)

            if heartbeat_task in done:
                await worktrees.abort_on_heartbeat_done(
                    heartbeat_task,
                    pending_tasks,
                    all_tasks,
                    error_cls=BakeoffError,
                    label="bake-off execution",
                )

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


def _open_and_lease_room(
    repo_root: Path,
    command: str,
) -> tuple[Path, Path, Database, str]:
    """Validate `.rika/state.sqlite`, run startup recovery, and acquire domain lease."""
    return worktrees.open_and_lease_room(
        repo_root,
        command,
        error_cls=BakeoffError,
        ttl_sec=_LEASE_TTL_SEC,
        on_live_swarm_lease=(
            "Cannot run '{cmd}' while a swarm run is active (RUNNING/PAUSING); "
            "pause or cancel the swarm first."
        ),
    )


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
        queries.check_swarm_phase_compatibility(
            db,
            command="bakeoff",
            error_cls=BakeoffError,
        )
        cfg = worktrees.load_config_or_raise(rika_dir, error_cls=BakeoffError)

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

        base_commit = worktrees.verify_git_repo_with_head(
            repo_root,
            error_cls=BakeoffError,
            run_git_fn=_bakeoff_run_git,
        )
        warnings = worktrees.check_working_tree_cleanliness(
            repo_root,
            base_commit,
            allow_dirty=allow_dirty,
            error_cls=BakeoffError,
            run_git_fn=_bakeoff_run_git,
        )

        now = _utc_now()
        ready_agents, cooled_down = worktrees.partition_cooldowns(db, enabled_agents, now)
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

        adapters = worktrees.prepare_ready_adapters(
            cfg,
            ready_agents,
            error_cls=BakeoffError,
        )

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
        repo_memory = load_prompt_memory(repo_root, cfg, db=db)
        prompt = build_bakeoff_prompt(
            brief_md=brief_md,
            decisions_md=decisions_md,
            spec_addendum=spec,
            repo_memory=repo_memory,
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

        worktrees.rebuild_manifest(
            rika_dir,
            db,
            cfg,
            lease_token,
            include_active_diffs=True,
            error_cls=BakeoffError,
        )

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


def _inspect_swarm_clean_guard(db: Database) -> bool:
    """Reject clean while a swarm run is active and return whether to protect swarm logs."""
    with db.connect() as conn:
        has_swarm_runs = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'swarm_runs'"
            ).fetchone()
            is not None
        )
        if not has_swarm_runs:
            return False

        active_row = conn.execute(
            """
            SELECT 1 FROM swarm_runs
            WHERE room_id = 'default' AND status IN ('RUNNING', 'PAUSING')
            LIMIT 1
            """
        ).fetchone()
        if active_row is not None:
            raise BakeoffError(
                "Cannot run 'clean' while a swarm run is active (RUNNING/PAUSING); "
                "pause or cancel the swarm first."
            )

        cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(swarm_runs)").fetchall()
        }
        if "cleaned_at" in cols:
            prot_row = conn.execute(
                """
                SELECT 1 FROM swarm_runs
                WHERE room_id = 'default'
                  AND status IN ('RUNNING', 'PAUSED', 'PAUSING', 'INTERRUPTED')
                  AND cleaned_at IS NULL
                LIMIT 1
                """
            ).fetchone()
        else:
            prot_row = conn.execute(
                """
                SELECT 1 FROM swarm_runs
                WHERE room_id = 'default'
                  AND status IN ('RUNNING', 'PAUSED', 'PAUSING', 'INTERRUPTED')
                LIMIT 1
                """
            ).fetchone()
        return prot_row is not None


def run_clean(
    repo_root: Path,
    *,
    clean_all: bool = False,
) -> CleanSummary:
    """Safely remove bake-off worktrees, `rika/*` branches, and optional staging logs."""
    repo_root, rika_dir, db, lease_token = _open_and_lease_room(repo_root, "clean")

    try:
        protect_swarm = _inspect_swarm_clean_guard(db)
        cfg = worktrees.load_config_or_raise(rika_dir, error_cls=BakeoffError)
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
                if worktrees.remove_worktree_entry(
                    repo_root,
                    Path(raw_path),
                    str(wt.get("run_id") or ""),
                    warnings,
                    run_git_fn=_bakeoff_run_git,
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

        removed_branches = worktrees.cleanup_rika_branches(
            repo_root,
            db_branches,
            warnings,
            exclude_prefixes=("rika/swarm/",),
            run_git_fn=_bakeoff_run_git,
        )

        for wt in non_cleaned:
            raw_path = str(wt.get("path") or "").strip()
            if raw_path:
                wt_path = Path(raw_path)
                if wt_path.exists() or wt_path.is_symlink():
                    continue
            db.mark_worktree_cleaned(int(wt["id"]), lease_token=lease_token)

        worktrees.rebuild_manifest(
            rika_dir,
            db,
            cfg,
            lease_token,
            include_active_diffs=True,
            error_cls=BakeoffError,
        )

        pruned_logs = worktrees.prune_staging_logs(
            repo_root,
            warnings,
            max_age_sec=None if clean_all else _STAGING_LOG_EXPIRY_SEC,
            protect_swarm=protect_swarm,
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
