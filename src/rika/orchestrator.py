"""Parallel Blind Council, Critique, and isolated Retry orchestrator."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, NoReturn

from rika import queries
from rika.adapters import BaseAdapter, StreamEvent, TurnResult, get_adapter
from rika.adapters.base import resolve_adapter_binary
from rika.blackboard import (
    atomic_write_text,
    collect_round_manifest_entries,
    get_staging_root,
    is_placeholder_brief,
    redact_secrets,
    render_manifest_md,
)
from rika.cleanliness import (
    CleanlinessError,
    WorkspaceSnapshot,
    capture_cleanliness_snapshot,
    verify_cleanliness_unchanged,
)
from rika.compiler import SCHEMA_WARNING, CompiledEntry, compile_round_delta, extract_brief
from rika.config import RikaConfig, load_config
from rika.db import UTC_FORMAT, Database, LeaseError, PhaseTransitionError
from rika.memory import load_prompt_memory
from rika.proc import get_process_create_time, reap_process_tree
from rika.prompts import build_discussion_prompt, evaluate_session_resume
from rika.queries import ArtifactNotFoundError, QueryError

_HEARTBEAT_INTERVAL_SEC = 15.0
_LEASE_TTL_SEC = 60
_PRIOR_ARTIFACT_RE = re.compile(r"^r(\d+)_[A-Za-z0-9_-]+\.md$")
_collect_manifest_entries = collect_round_manifest_entries


class OrchestrationError(RuntimeError):
    """Raised when round orchestration fails preconditions, cleanliness, or quorum."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(slots=True)
class RoundRunSummary:
    """Structured outcome returned by `run_council`, `run_critique`, and `run_retry`."""

    round_no: int
    attempt_no: int
    mode: str
    status: str
    succeeded_agents: list[str]
    failed_agents: list[str]
    skipped_agents: list[str]
    delta_path: Path | None
    warnings: list[str]


@dataclass(slots=True)
class _RoundPlan:
    command_name: str
    mode: Literal["COUNCIL", "CRITIQUE"]
    round_no: int
    attempt_no: int
    prior_status: str | None
    prior_ok_outcomes: dict[str, dict[str, Any]]
    candidate_agents: list[str]
    enabled_agents: list[str]
    effective_quorum: int
    brief_md: str
    warnings: list[str]
    is_retry: bool
    force: bool
    allow_partial: bool
    fresh: bool
    room_decisions_rev: int


@dataclass(slots=True)
class _PreparedTurn:
    agent_name: str
    adapter: BaseAdapter
    prompt: str
    session_id: str | None
    delivered_seq: int
    prev_turn_count: int
    executable: str
    stream_log_path: Path
    configured_model: str = ""
    configured_effort: str = ""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_FORMAT)


def _compute_quorum(cfg: RikaConfig, enabled_agents: list[str]) -> tuple[int, list[str]]:
    if not enabled_agents:
        raise OrchestrationError("No enabled agents configured in .rika/config.toml.")
    warnings: list[str] = []
    effective = min(cfg.room.min_quorum, len(enabled_agents))
    if len(enabled_agents) < cfg.room.min_quorum:
        warnings.append(
            f"Enabled agents ({len(enabled_agents)}) is below room.min_quorum "
            f"({cfg.room.min_quorum}); clamping effective quorum to {effective}."
        )
    return effective, warnings


def _read_contained_rika_doc(rika_dir: Path, filename: str) -> str:
    try:
        return queries.read_contained_text(
            rika_dir / filename,
            rika_dir,
            missing_is_ok=True,
        )
    except QueryError as exc:
        raise OrchestrationError(str(exc)) from exc


def _prepare_council_plan(
    rika_dir: Path,
    cfg: RikaConfig,
    db: Database,
    task: str | None,
    *,
    allow_partial: bool,
) -> _RoundPlan:
    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    effective_quorum, warnings = _compute_quorum(cfg, enabled_agents)

    room = db.get_room()
    if int(room["current_round"]) >= 1 or room["phase"] != "INIT":
        if task is not None:
            raise OrchestrationError(
                "Cannot overwrite BRIEF.md or run 'council' after Round 1; "
                "use 'rika critique' or 'rika retry'."
            )
        raise OrchestrationError(
            f"Cannot run 'council' while domain is in phase {room['phase']} "
            f"(current_round={room['current_round']})."
        )

    target_round_no = 1
    latest_round = db.get_latest_round()
    if latest_round is not None and int(latest_round["round_no"]) == target_round_no:
        latest_status = str(latest_round["status"])
        if latest_status == "FAILED":
            attempt_no = int(latest_round["attempt_no"]) + 1
        elif latest_status == "QUORUM_NOT_MET":
            raise OrchestrationError(
                "Round already exists with QUORUM_NOT_MET; run 'rika retry'."
            )
        else:
            raise OrchestrationError(
                f"Round {target_round_no} already exists with status {latest_status}."
            )
    else:
        attempt_no = 1

    brief_path = rika_dir / "BRIEF.md"
    placeholder_error = (
        "Task brief must not be empty or placeholder '# Brief'. "
        "Use '--task' or edit .rika/BRIEF.md."
    )
    if task is not None:
        if is_placeholder_brief(task):
            raise OrchestrationError(placeholder_error)
        if len(task) > cfg.budgets.brief_max_chars:
            raise OrchestrationError(
                f"Task brief exceeds budgets.brief_max_chars "
                f"({len(task)} > {cfg.budgets.brief_max_chars})."
            )
        atomic_write_text(brief_path, task)
        brief_md = task
    else:
        try:
            brief_md = queries.read_contained_text(
                brief_path,
                rika_dir,
                missing_is_ok=False,
            )
        except ArtifactNotFoundError as exc:
            raise OrchestrationError(
                "Missing .rika/BRIEF.md; pass a task to 'rika council' or create BRIEF.md."
            ) from exc
        except QueryError as exc:
            raise OrchestrationError(str(exc)) from exc
        if is_placeholder_brief(brief_md):
            raise OrchestrationError(placeholder_error)
        if len(brief_md) > cfg.budgets.brief_max_chars:
            raise OrchestrationError(
                f"BRIEF.md exceeds budgets.brief_max_chars "
                f"({len(brief_md)} > {cfg.budgets.brief_max_chars})."
            )

    return _RoundPlan(
        command_name="council",
        mode="COUNCIL",
        round_no=target_round_no,
        attempt_no=attempt_no,
        prior_status=None,
        prior_ok_outcomes={},
        candidate_agents=enabled_agents,
        enabled_agents=enabled_agents,
        effective_quorum=effective_quorum,
        brief_md=brief_md,
        warnings=warnings,
        is_retry=False,
        force=False,
        allow_partial=allow_partial,
        fresh=True,
        room_decisions_rev=int(room["decisions_rev"]),
    )


def _prepare_critique_plan(
    rika_dir: Path,
    cfg: RikaConfig,
    db: Database,
    *,
    fresh: bool,
    allow_partial: bool,
) -> _RoundPlan:
    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    effective_quorum, warnings = _compute_quorum(cfg, enabled_agents)

    room = db.get_room()
    if room["phase"] not in ("COUNCIL", "CRITIQUE", "LOCKED"):
        raise OrchestrationError(
            f"Cannot run 'critique' while domain is in phase {room['phase']}; "
            "run 'rika council' first."
        )

    target_round_no = int(room["current_round"]) + 1
    latest_round = db.get_latest_round()
    if latest_round is not None and int(latest_round["round_no"]) == target_round_no:
        latest_status = str(latest_round["status"])
        if latest_status == "FAILED":
            attempt_no = int(latest_round["attempt_no"]) + 1
        elif latest_status == "QUORUM_NOT_MET":
            raise OrchestrationError(
                "Round already exists with QUORUM_NOT_MET; run 'rika retry'."
            )
        else:
            raise OrchestrationError(
                f"Round {target_round_no} already exists with status {latest_status}."
            )
    else:
        attempt_no = 1

    brief_md = _read_contained_rika_doc(rika_dir, "BRIEF.md")
    return _RoundPlan(
        command_name="critique",
        mode="CRITIQUE",
        round_no=target_round_no,
        attempt_no=attempt_no,
        prior_status=None,
        prior_ok_outcomes={},
        candidate_agents=enabled_agents,
        enabled_agents=enabled_agents,
        effective_quorum=effective_quorum,
        brief_md=brief_md,
        warnings=warnings,
        is_retry=False,
        force=False,
        allow_partial=allow_partial,
        fresh=fresh,
        room_decisions_rev=int(room["decisions_rev"]),
    )


def _prepare_retry_plan(
    rika_dir: Path,
    cfg: RikaConfig,
    db: Database,
    *,
    force: bool,
) -> _RoundPlan:
    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    effective_quorum, warnings = _compute_quorum(cfg, enabled_agents)

    room = db.get_room()
    latest_round = db.get_latest_round()
    if latest_round is None or latest_round["status"] not in ("PARTIAL_OK", "QUORUM_NOT_MET"):
        status_desc = latest_round["status"] if latest_round is not None else "none"
        raise OrchestrationError(
            f"No retryable round available (latest round status: {status_desc})."
        )

    prior_status = str(latest_round["status"])
    if room["phase"] == "BAKEOFF" or (
        room["phase"] == "LOCKED" and prior_status == "PARTIAL_OK"
    ):
        raise OrchestrationError(
            f"Cannot retry round {latest_round['round_no']} ({prior_status}) "
            f"while domain is in phase {room['phase']}."
        )

    round_no = int(latest_round["round_no"])
    mode: Literal["COUNCIL", "CRITIQUE"] = (
        "CRITIQUE" if str(latest_round["mode"]) == "CRITIQUE" else "COUNCIL"
    )
    attempt_no = int(latest_round["attempt_no"]) + 1
    prior_outcomes = db.list_round_agent_outcomes(round_no)
    prior_ok_outcomes = {
        agent: row for agent, row in prior_outcomes.items() if row["type"] == "TURN_OK"
    }
    retry_targets = [name for name in enabled_agents if name not in prior_ok_outcomes]
    if not retry_targets:
        raise OrchestrationError(
            f"All enabled agents already succeeded in round {round_no}; nothing to retry."
        )

    repo_root = rika_dir.parent
    for name, outcome in prior_ok_outcomes.items():
        _read_prior_turn_text(repo_root, rika_dir, round_no, name, outcome)

    brief_md = _read_contained_rika_doc(rika_dir, "BRIEF.md")
    return _RoundPlan(
        command_name="retry",
        mode=mode,
        round_no=round_no,
        attempt_no=attempt_no,
        prior_status=prior_status,
        prior_ok_outcomes=prior_ok_outcomes,
        candidate_agents=retry_targets,
        enabled_agents=enabled_agents,
        effective_quorum=effective_quorum,
        brief_md=brief_md,
        warnings=warnings,
        is_retry=True,
        force=force,
        allow_partial=False,
        fresh=True,
        room_decisions_rev=int(room["decisions_rev"]),
    )


def _filter_cooldowns(
    db: Database,
    candidates: list[str],
    *,
    force: bool,
    now_utc: datetime,
) -> tuple[list[str], dict[str, str]]:
    active: list[str] = []
    skipped: dict[str, str] = {}
    for name in candidates:
        health = db.get_agent_health(name, now_utc=now_utc)
        cooldown_until = health.get("cooldown_until")
        if cooldown_until is not None and not force:
            skipped[name] = str(cooldown_until)
        else:
            active.append(name)
    return active, skipped


def _is_git_repo_with_head(repo_root: Path) -> bool:
    try:
        top = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False

    if top.returncode != 0:
        return False
    toplevel = top.stdout.rstrip("\r\n")
    if not toplevel:
        return False
    if os.path.normcase(os.path.realpath(toplevel)) != os.path.normcase(
        os.path.realpath(repo_root)
    ):
        return False

    head = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return head.returncode == 0


class _IsolatedRetryWorkspace:
    """Temporary HEAD worktree (or clean temp dir) for blind `PARTIAL_OK` retries."""

    def __init__(
        self,
        repo_root: Path,
        round_no: int,
        *,
        brief_md: str | None = None,
        decisions_md: str | None = None,
        manifest_md: str | None = None,
        manifest_entries: list[str] | None = None,
    ) -> None:
        self.repo_root = repo_root
        self.round_no = round_no
        self.brief_md = brief_md
        self.decisions_md = decisions_md
        self.manifest_md = manifest_md
        self.manifest_entries = list(manifest_entries) if manifest_entries else []
        self.tmp_parent: Path | None = None
        self.wt_dir: Path | None = None
        self.created_git_worktree = False

    def _materialize_filtered_rika(self, wt_dir: Path) -> None:
        if self.round_no < 2:
            return

        dst_rika = wt_dir / ".rika"
        dst_rika.mkdir(parents=True, exist_ok=True)
        if self.brief_md is not None:
            atomic_write_text(dst_rika / "BRIEF.md", self.brief_md)
        if self.decisions_md is not None:
            atomic_write_text(dst_rika / "DECISIONS.md", self.decisions_md)
        if self.manifest_md is not None:
            atomic_write_text(dst_rika / "MANIFEST.md", self.manifest_md)

        if not self.manifest_entries:
            return

        src_rika = self.repo_root / ".rika"
        src_artifacts = src_rika / "artifacts"
        is_junction = getattr(os.path, "isjunction", None)
        if (
            src_rika.is_symlink()
            or (is_junction is not None and is_junction(src_rika))
            or not src_rika.is_dir()
        ):
            raise OrchestrationError(f"Invalid .rika directory: {src_rika}")
        if (
            src_artifacts.is_symlink()
            or (is_junction is not None and is_junction(src_artifacts))
            or not src_artifacts.is_dir()
        ):
            raise OrchestrationError(f"Invalid .rika/artifacts directory: {src_artifacts}")

        real_rika = Path(os.path.normcase(os.path.realpath(src_rika)))
        real_artifacts_norm = Path(os.path.normcase(os.path.realpath(src_artifacts)))
        if real_artifacts_norm == real_rika or not real_artifacts_norm.is_relative_to(real_rika):
            raise OrchestrationError(f".rika/artifacts escapes .rika/: {src_artifacts}")
        real_artifacts = Path(os.path.realpath(src_artifacts))

        dst_artifacts = dst_rika / "artifacts"
        dst_artifacts.mkdir(parents=True, exist_ok=True)
        for rel_entry in self.manifest_entries:
            filename = Path(rel_entry).name
            if rel_entry != f".rika/artifacts/{filename}":
                raise OrchestrationError(f"Invalid manifest entry for retry workspace: {rel_entry}")
            match = _PRIOR_ARTIFACT_RE.fullmatch(filename)
            if match is None or int(match.group(1)) >= self.round_no:
                raise OrchestrationError(
                    f"Refusing to materialize non-prior artifact in Round {self.round_no}: {rel_entry}"
                )
            try:
                content = queries.read_contained_text(
                    src_artifacts / filename,
                    real_artifacts,
                    missing_is_ok=False,
                    redact=True,
                )
            except QueryError as exc:
                raise OrchestrationError(str(exc)) from exc
            atomic_write_text(dst_artifacts / filename, content)

    def __enter__(self) -> Path:
        self.tmp_parent = Path(tempfile.mkdtemp(prefix=f"rika_retry_r{self.round_no}_"))
        wt_dir = self.tmp_parent / "wt"
        try:
            if _is_git_repo_with_head(self.repo_root):
                proc = subprocess.run(
                    ["git", "-C", str(self.repo_root), "worktree", "add", "--detach", str(wt_dir), "HEAD"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
                if proc.returncode != 0:
                    raise OrchestrationError(
                        f"Failed to create isolated retry worktree: {proc.stderr.strip() or proc.stdout.strip()}"
                    )
                self.created_git_worktree = True
            else:
                wt_dir.mkdir(parents=True, exist_ok=True)
            self.wt_dir = wt_dir
            self._materialize_filtered_rika(wt_dir)
            return wt_dir
        except BaseException:
            self.cleanup()
            raise

    def cleanup(self) -> None:
        if self.created_git_worktree and self.wt_dir is not None:
            subprocess.run(
                ["git", "-C", str(self.repo_root), "worktree", "remove", "--force", str(self.wt_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                check=False,
            )
            subprocess.run(
                ["git", "-C", str(self.repo_root), "worktree", "prune"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                check=False,
            )
            self.created_git_worktree = False
        if self.tmp_parent is not None:
            shutil.rmtree(self.tmp_parent, ignore_errors=True)
            self.tmp_parent = None
            self.wt_dir = None

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.cleanup()


def _prepare_agent_turns(
    *,
    plan: _RoundPlan,
    active_agents: list[str],
    cfg: RikaConfig,
    db: Database,
    rika_dir: Path,
    staging_root: Path,
    execution_cwd: Path,
    manifest_md: str,
    decisions_md: str,
    lease_token: str,
    now_utc: datetime,
) -> list[_PreparedTurn]:
    turns: list[_PreparedTurn] = []
    streams_dir = staging_root / "streams"
    repo_root = rika_dir.parent
    repo_memory = load_prompt_memory(repo_root, cfg, db=db)

    for name in active_agents:
        profile = cfg.agents[name]
        try:
            adapter = get_adapter(
                name,
                profile,
                default_cooldown_sec=cfg.room.default_cooldown_sec,
            )
        except ValueError as exc:
            raise OrchestrationError(str(exc)) from exc

        executable = (resolve_adapter_binary(profile) or [profile.adapter])[0]
        active_session = db.get_active_session(name)

        if plan.mode == "CRITIQUE":
            is_cold_critic = not db.has_prior_turn_ok(name, before_round_no=plan.round_no)
            force_fresh = plan.fresh or is_cold_critic or plan.is_retry
        else:
            is_cold_critic = False
            force_fresh = True

        decision = evaluate_session_resume(
            active_session,
            room_decisions_rev=plan.room_decisions_rev,
            current_cwd=execution_cwd,
            session_cache_ttl_sec=cfg.room.session_cache_ttl_sec,
            max_session_turns=cfg.room.max_session_turns,
            force_fresh=force_fresh,
            now_utc=now_utc,
            current_model=profile.model,
            current_effort=profile.effort,
        )

        archived_drift = db.reconcile_agent_config_drift(
            name,
            configured_model=profile.model,
            configured_effort=profile.effort,
            lease_token=lease_token,
        )
        if active_session is not None and not decision.use_resume and not archived_drift:
            db.archive_session(name, lease_token=lease_token)

        if plan.mode == "COUNCIL":
            delta_md: str | None = None
            delivered_seq = 0
        elif decision.use_resume:
            deltas = db.get_unread_deltas(decision.last_seen_seq)
            delta_md = "\n\n".join(str(d["content_md"]) for d in deltas) if deltas else None
            delivered_seq = max(
                [int(d["seq"]) for d in deltas],
                default=decision.last_seen_seq,
            )
        else:
            delta_row = db.get_round_delta(plan.round_no - 1)
            if delta_row is None:
                raise OrchestrationError(
                    f"Missing round {plan.round_no - 1} delta in database for round {plan.round_no} critique."
                )
            delta_md = str(delta_row["content_md"])
            delivered_seq = int(delta_row["seq"])

        prompt = build_discussion_prompt(
            mode=plan.mode,
            round_no=plan.round_no,
            brief_md=plan.brief_md,
            decisions_md=decisions_md,
            manifest_md=manifest_md,
            delta_md=delta_md,
            is_resumed=decision.use_resume,
            is_cold_critic=is_cold_critic,
            repo_memory="" if decision.use_resume else repo_memory,
        )
        stream_log_path = streams_dir / f"{plan.mode.lower()}_r{plan.round_no}_a{plan.attempt_no}_{name}.ndjson"

        turns.append(
            _PreparedTurn(
                agent_name=name,
                adapter=adapter,
                prompt=prompt,
                session_id=decision.cli_session_id if decision.use_resume else None,
                delivered_seq=delivered_seq,
                prev_turn_count=decision.turn_count if decision.use_resume else 0,
                executable=executable,
                stream_log_path=stream_log_path,
                configured_model=profile.model,
                configured_effort=profile.effort,
            )
        )

    return turns


async def _heartbeat_loop(db: Database, lease_token: str) -> None:
    while True:
        await asyncio.sleep(_HEARTBEAT_INTERVAL_SEC)
        db.renew_lease(lease_token, ttl_sec=_LEASE_TTL_SEC)


async def _run_single_turn(
    turn: _PreparedTurn,
    *,
    command_name: str,
    round_no: int,
    cwd: Path,
    staging_dir: Path,
    timeout_sec: int,
    db: Database,
    lease_token: str,
    on_event: Callable[[StreamEvent], None] | None,
) -> TurnResult:
    spawned_pid: int | None = None

    def _on_spawn(pid: int, pgid: int | None, create_time: float | None) -> None:
        nonlocal spawned_pid
        spawned_pid = pid
        try:
            db.register_process(
                pid=pid,
                pgid=pgid,
                create_time=create_time,
                executable=turn.executable,
                agent_name=turn.agent_name,
                command=command_name,
                round_no=round_no,
                lease_token=lease_token,
            )
        except (LeaseError, sqlite3.Error):
            pass

    try:
        return await turn.adapter.run_turn(
            prompt=turn.prompt,
            cwd=cwd,
            staging_dir=staging_dir,
            stream_log_path=turn.stream_log_path,
            mode="READ_ONLY",
            session_id=turn.session_id,
            timeout_sec=timeout_sec,
            on_event=on_event,
            on_spawn=_on_spawn,
        )
    finally:
        if spawned_pid is not None:
            try:
                db.unregister_process(spawned_pid, lease_token=lease_token)
            except (LeaseError, sqlite3.Error):
                pass


def _cancel_pending_tasks(
    pending: set[asyncio.Task[TurnResult]],
    task_to_agent: dict[asyncio.Task[TurnResult], str],
    killed_set: set[str],
) -> None:
    for task in pending:
        killed_set.add(task_to_agent[task])
        if not task.done():
            task.cancel()


async def _abort_on_heartbeat_done(
    heartbeat_task: asyncio.Task[None],
    pending_tasks: set[asyncio.Task[TurnResult]],
    all_agent_tasks: list[asyncio.Task[TurnResult]],
) -> NoReturn:
    for task in pending_tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*all_agent_tasks, return_exceptions=True)
    if heartbeat_task.cancelled():
        raise asyncio.CancelledError()
    hb_exc = heartbeat_task.exception()
    raise OrchestrationError(
        f"Domain lease lost during round execution: {hb_exc}"
    ) from hb_exc


async def _execute_round_async(
    *,
    turns: list[_PreparedTurn],
    plan: _RoundPlan,
    cfg: RikaConfig,
    db: Database,
    lease_token: str,
    execution_cwd: Path,
    staging_dir: Path,
    on_event: Callable[[StreamEvent], None] | None,
) -> dict[str, TurnResult]:
    if not turns:
        return {}

    loop = asyncio.get_running_loop()
    round_deadline = loop.time() + float(cfg.room.round_timeout_sec)
    grace_deadline: float | None = None
    grace_killed: set[str] = set()
    deadline_killed: set[str] = set()

    heartbeat_task = asyncio.create_task(_heartbeat_loop(db, lease_token))
    task_to_agent: dict[asyncio.Task[TurnResult], str] = {}
    for turn in turns:
        task = asyncio.create_task(
            _run_single_turn(
                turn,
                command_name=plan.command_name,
                round_no=plan.round_no,
                cwd=execution_cwd,
                staging_dir=staging_dir,
                timeout_sec=cfg.room.round_timeout_sec,
                db=db,
                lease_token=lease_token,
                on_event=on_event,
            )
        )
        task_to_agent[task] = turn.agent_name

    all_agent_tasks = list(task_to_agent.keys())
    pending_tasks: set[asyncio.Task[TurnResult]] = set(all_agent_tasks)
    results: dict[str, TurnResult] = {}
    prior_ok_count = len(plan.prior_ok_outcomes)
    new_ok_count = 0

    try:
        while pending_tasks:
            if heartbeat_task.done():
                await _abort_on_heartbeat_done(
                    heartbeat_task, pending_tasks, all_agent_tasks
                )

            now_loop = loop.time()
            active_deadline = (
                min(grace_deadline, round_deadline)
                if grace_deadline is not None
                else round_deadline
            )
            timeout = active_deadline - now_loop
            if timeout <= 0.0:
                if grace_deadline is not None and grace_deadline < round_deadline:
                    _cancel_pending_tasks(pending_tasks, task_to_agent, grace_killed)
                else:
                    _cancel_pending_tasks(pending_tasks, task_to_agent, deadline_killed)
                break

            watch_set: set[asyncio.Task[Any]] = set(pending_tasks)
            watch_set.add(heartbeat_task)

            done, _ = await asyncio.wait(
                watch_set,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if not done:
                if grace_deadline is not None and grace_deadline < round_deadline:
                    _cancel_pending_tasks(pending_tasks, task_to_agent, grace_killed)
                else:
                    _cancel_pending_tasks(pending_tasks, task_to_agent, deadline_killed)
                break

            if heartbeat_task in done:
                await _abort_on_heartbeat_done(
                    heartbeat_task, pending_tasks, all_agent_tasks
                )

            for task in done:
                if task not in task_to_agent:
                    continue
                pending_tasks.discard(task)
                agent_name = task_to_agent[task]
                if task.cancelled():
                    if agent_name not in grace_killed and agent_name not in deadline_killed:
                        for pt in pending_tasks:
                            if not pt.done():
                                pt.cancel()
                        await asyncio.gather(*all_agent_tasks, return_exceptions=True)
                        raise asyncio.CancelledError()
                    continue

                exc = task.exception()
                if exc is not None:
                    results[agent_name] = TurnResult(
                        status="ERROR",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=None,
                        stderr_snippet=redact_secrets(str(exc)),
                        cooldown_sec=None,
                        duration_ms=0,
                    )
                    continue

                res = task.result()
                results[agent_name] = res
                if res.status == "OK":
                    new_ok_count += 1

            total_succeeded = prior_ok_count + new_ok_count
            if (
                grace_deadline is None
                and new_ok_count > 0
                and total_succeeded >= plan.effective_quorum
                and pending_tasks
            ):
                grace_deadline = min(
                    loop.time() + float(cfg.room.straggler_grace_sec),
                    round_deadline,
                )
                if grace_deadline <= loop.time():
                    killed = (
                        grace_killed if grace_deadline < round_deadline else deadline_killed
                    )
                    _cancel_pending_tasks(pending_tasks, task_to_agent, killed)
                    break

        await asyncio.gather(*all_agent_tasks, return_exceptions=True)

        for task, agent_name in task_to_agent.items():
            if agent_name in results:
                continue
            if task.cancelled():
                if agent_name in grace_killed:
                    results[agent_name] = TurnResult(
                        status="TIMEOUT",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=None,
                        stderr_snippet=(
                            f"Terminated after straggler_grace_sec ({cfg.room.straggler_grace_sec}s)"
                        ),
                        cooldown_sec=None,
                        duration_ms=0,
                    )
                elif agent_name in deadline_killed:
                    results[agent_name] = TurnResult(
                        status="TIMEOUT",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=None,
                        stderr_snippet=(
                            f"Timed out after round_timeout_sec ({cfg.room.round_timeout_sec}s)"
                        ),
                        cooldown_sec=None,
                        duration_ms=0,
                    )
                else:
                    raise asyncio.CancelledError()
            else:
                exc = task.exception()
                if exc is not None:
                    results[agent_name] = TurnResult(
                        status="ERROR",
                        cli_session_id=None,
                        artifact_path=None,
                        exit_code=None,
                        stderr_snippet=redact_secrets(str(exc)),
                        cooldown_sec=None,
                        duration_ms=0,
                    )
                else:
                    results[agent_name] = task.result()
    finally:
        for task in all_agent_tasks:
            if not task.done():
                task.cancel()
        if all_agent_tasks:
            await asyncio.gather(*all_agent_tasks, return_exceptions=True)
        if not heartbeat_task.done():
            heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)

    return results


def _persist_non_ok_outcomes(
    *,
    db: Database,
    cfg: RikaConfig,
    round_no: int,
    failed_results: dict[str, TurnResult],
    skipped_cooldowns: dict[str, str],
    lease_token: str,
    turns_by_agent: dict[str, _PreparedTurn] | None = None,
) -> None:
    now = _utc_now()
    for name, res in failed_results.items():
        turn = turns_by_agent.get(name) if turns_by_agent is not None else None
        if turn is not None:
            configured_model = turn.configured_model
            configured_effort = turn.configured_effort
        else:
            profile = cfg.agents.get(name)
            configured_model = profile.model if profile is not None else ""
            configured_effort = profile.effort if profile is not None else ""

        if res.status == "RATE_LIMITED":
            cooldown_sec = (
                res.cooldown_sec
                if res.cooldown_sec is not None
                else cfg.room.default_cooldown_sec
            )
            cooldown_until = _format_utc(now + timedelta(seconds=cooldown_sec))
            err_msg = redact_secrets(res.stderr_snippet) or "RATE_LIMITED"
            db.set_agent_health(
                name,
                "RATE_LIMITED",
                cooldown_until=cooldown_until,
                last_error=err_msg,
                lease_token=lease_token,
                reported_model=res.reported_model,
                configured_model=configured_model,
                configured_effort=configured_effort,
                clear_on_provenance_mismatch=True,
            )
            db.archive_session(name, lease_token=lease_token)
            db.log_event(
                round_no,
                name,
                "TURN_RATE_LIMITED",
                summary_md=err_msg,
                exit_code=res.exit_code,
                duration_ms=res.duration_ms,
                lease_token=lease_token,
            )
        elif res.status == "TIMEOUT":
            err_msg = redact_secrets(res.stderr_snippet) or "TIMEOUT"
            db.set_agent_health(
                name,
                "ERROR",
                cooldown_until=None,
                last_error="TIMEOUT",
                lease_token=lease_token,
                reported_model=res.reported_model,
                configured_model=configured_model,
                configured_effort=configured_effort,
                clear_on_provenance_mismatch=True,
            )
            db.archive_session(name, lease_token=lease_token)
            db.log_event(
                round_no,
                name,
                "TURN_TIMEOUT",
                summary_md=err_msg,
                exit_code=res.exit_code,
                duration_ms=res.duration_ms,
                lease_token=lease_token,
            )
        else:
            err_msg = redact_secrets(res.stderr_snippet) or "ERROR"
            db.set_agent_health(
                name,
                "ERROR",
                cooldown_until=None,
                last_error=err_msg,
                lease_token=lease_token,
                reported_model=res.reported_model,
                configured_model=configured_model,
                configured_effort=configured_effort,
                clear_on_provenance_mismatch=True,
            )
            db.archive_session(name, lease_token=lease_token)
            db.log_event(
                round_no,
                name,
                "TURN_ERROR",
                summary_md=err_msg,
                exit_code=res.exit_code,
                duration_ms=res.duration_ms,
                lease_token=lease_token,
            )

    for name, cooldown_until in skipped_cooldowns.items():
        db.archive_session(name, lease_token=lease_token)
        db.log_event(
            round_no,
            name,
            "COOLDOWN_SKIPPED",
            summary_md=f"Skipped due to active cooldown until {cooldown_until}",
            lease_token=lease_token,
        )


def _read_prior_turn_text(
    repo_root: Path,
    rika_dir: Path,
    round_no: int,
    agent_name: str,
    outcome: dict[str, Any],
) -> str:
    published_path = rika_dir / "artifacts" / f"r{round_no}_{agent_name}.md"
    if published_path.is_file():
        try:
            return published_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise OrchestrationError(
                f"Unreadable prior TURN_OK artifact for '{agent_name}' in round {round_no}: {exc}"
            ) from exc

    raw_art = outcome.get("artifact_path")
    if raw_art:
        art_path = Path(str(raw_art))
        if not art_path.is_absolute():
            art_path = repo_root / art_path
        if art_path.is_file():
            try:
                return art_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise OrchestrationError(
                    f"Unreadable prior TURN_OK artifact for '{agent_name}' in round {round_no}: {exc}"
                ) from exc

    raise OrchestrationError(
        f"Missing prior TURN_OK artifact for '{agent_name}' in round {round_no}."
    )


def _record_turn_ok_updates(
    *,
    db: Database,
    plan: _RoundPlan,
    turns_by_agent: dict[str, _PreparedTurn],
    results: dict[str, TurnResult],
    attempt_succeeded: list[str],
    execution_cwd: Path,
    archive_session: bool,
    artifact_path_fn: Callable[[str, TurnResult], str | None],
    summary_md: str,
    lease_token: str,
) -> None:
    now_iso = _format_utc(_utc_now())
    for name in attempt_succeeded:
        res = results[name]
        turn = turns_by_agent[name]
        db.set_agent_health(
            name,
            "READY",
            cooldown_until=None,
            last_error=None,
            lease_token=lease_token,
            reported_model=res.reported_model,
            configured_model=turn.configured_model,
            configured_effort=turn.configured_effort,
            clear_reported_model=not (res.reported_model and res.reported_model.strip()),
        )
        db.log_event(
            plan.round_no,
            name,
            "TURN_OK",
            summary_md=summary_md,
            artifact_path=artifact_path_fn(name, res),
            exit_code=res.exit_code,
            duration_ms=res.duration_ms,
            lease_token=lease_token,
        )
        if archive_session:
            db.archive_session(name, lease_token=lease_token)
        else:
            db.upsert_session(
                agent_name=name,
                cli_session_id=res.cli_session_id or turn.session_id,
                last_seen_seq=turn.delivered_seq,
                turn_count=turn.prev_turn_count + 1,
                decisions_rev=plan.room_decisions_rev,
                cwd=str(execution_cwd),
                last_turn_status="OK",
                last_turn_at=now_iso,
                lease_token=lease_token,
                model=turn.configured_model,
                effort=turn.configured_effort,
            )


def _finalize_unmet_round(
    *,
    cfg: RikaConfig,
    db: Database,
    plan: _RoundPlan,
    turns_by_agent: dict[str, _PreparedTurn],
    results: dict[str, TurnResult],
    attempt_succeeded: list[str],
    failed_results: dict[str, TurnResult],
    skipped_cooldowns: dict[str, str],
    total_succeeded: int,
    execution_cwd: Path,
    lease_token: str,
) -> None:
    _record_turn_ok_updates(
        db=db,
        plan=plan,
        turns_by_agent=turns_by_agent,
        results=results,
        attempt_succeeded=attempt_succeeded,
        execution_cwd=execution_cwd,
        archive_session=False,
        artifact_path_fn=lambda _name, res: res.artifact_path,
        summary_md="Turn succeeded (staged pending quorum)",
        lease_token=lease_token,
    )
    _persist_non_ok_outcomes(
        db=db,
        cfg=cfg,
        round_no=plan.round_no,
        failed_results=failed_results,
        skipped_cooldowns=skipped_cooldowns,
        lease_token=lease_token,
        turns_by_agent=turns_by_agent,
    )
    fail_status: Literal["FAILED", "QUORUM_NOT_MET"] = (
        "FAILED" if total_succeeded == 0 else "QUORUM_NOT_MET"
    )
    db.finish_round(
        plan.round_no,
        fail_status,
        total_succeeded,
        lease_token,
        room_status="IDLE",
    )
    guidance = (
        "run 'rika retry' to recover missing agents."
        if fail_status == "QUORUM_NOT_MET"
        else "check 'rika status' or 'rika doctor' and re-run."
    )
    raise OrchestrationError(
        f"Round {plan.round_no} finished as {fail_status} "
        f"({total_succeeded}/{plan.effective_quorum} succeeded); {guidance}"
    )


def _fail_round_cleanliness(
    db: Database,
    round_no: int,
    summary: str,
    lease_token: str,
) -> None:
    db.archive_all_sessions(lease_token)
    db.log_event(
        round_no,
        "rika",
        "TURN_ERROR",
        summary_md=summary,
        lease_token=lease_token,
    )
    db.finish_round(
        round_no,
        "FAILED",
        0,
        lease_token,
        room_status="ERROR",
    )


def _publish_and_finalize_round(
    *,
    repo_root: Path,
    rika_dir: Path,
    cfg: RikaConfig,
    db: Database,
    plan: _RoundPlan,
    turns_by_agent: dict[str, _PreparedTurn],
    results: dict[str, TurnResult],
    skipped_cooldowns: dict[str, str],
    execution_cwd: Path,
    use_isolated_retry: bool,
    repo_snapshot: WorkspaceSnapshot,
    wt_snapshot: WorkspaceSnapshot | None,
    wt_dir: Path | None,
    lease_token: str,
) -> RoundRunSummary:
    try:
        drift = verify_cleanliness_unchanged(repo_snapshot, repo_root, include_rika=True)
        if use_isolated_retry and wt_snapshot is not None and wt_dir is not None:
            drift.extend(verify_cleanliness_unchanged(wt_snapshot, wt_dir, include_rika=True))
    except CleanlinessError as exc:
        summary = f"Cleanliness verification failed: {exc}"
        _fail_round_cleanliness(db, plan.round_no, summary, lease_token)
        raise OrchestrationError(summary) from exc

    if drift:
        summary = "Read-only cleanliness violation detected: " + "; ".join(drift[:5])
        _fail_round_cleanliness(db, plan.round_no, summary, lease_token)
        raise OrchestrationError(summary)

    attempt_succeeded = [name for name, res in results.items() if res.status == "OK"]
    failed_results = {name: res for name, res in results.items() if res.status != "OK"}
    new_ok_count = len(attempt_succeeded)
    prior_ok_count = len(plan.prior_ok_outcomes)
    total_succeeded = prior_ok_count + new_ok_count

    if plan.is_retry and plan.prior_status == "PARTIAL_OK" and new_ok_count == 0:
        _persist_non_ok_outcomes(
            db=db,
            cfg=cfg,
            round_no=plan.round_no,
            failed_results=failed_results,
            skipped_cooldowns=skipped_cooldowns,
            lease_token=lease_token,
            turns_by_agent=turns_by_agent,
        )
        db.finish_round(
            plan.round_no,
            "PARTIAL_OK",
            prior_ok_count,
            lease_token,
            room_status="IDLE",
        )
        raise OrchestrationError(
            f"Retry of round {plan.round_no} produced 0 new successes; "
            "preserved existing PARTIAL_OK artifacts."
        )

    quorum_met = (
        (plan.prior_status == "PARTIAL_OK" and new_ok_count >= 1)
        or (total_succeeded >= plan.effective_quorum)
        or (plan.allow_partial and total_succeeded >= 1)
    )

    if not quorum_met:
        _finalize_unmet_round(
            cfg=cfg,
            db=db,
            plan=plan,
            turns_by_agent=turns_by_agent,
            results=results,
            attempt_succeeded=attempt_succeeded,
            failed_results=failed_results,
            skipped_cooldowns=skipped_cooldowns,
            total_succeeded=total_succeeded,
            execution_cwd=execution_cwd,
            lease_token=lease_token,
        )

    # Quorum met: collect prior + new TURN_OK texts, redact, extract briefs, and compile delta.
    peer_texts: dict[str, str] = {}
    for name, outcome in plan.prior_ok_outcomes.items():
        peer_texts[name] = redact_secrets(
            _read_prior_turn_text(repo_root, rika_dir, plan.round_no, name, outcome)
        )

    for name in attempt_succeeded:
        res = results[name]
        if not res.artifact_path or not Path(res.artifact_path).is_file():
            raise OrchestrationError(
                f"Agent '{name}' returned OK without a staging artifact file."
            )
        peer_texts[name] = redact_secrets(Path(res.artifact_path).read_text(encoding="utf-8"))

    ordered_ok_agents = [
        name for name in cfg.agents.keys() if name in peer_texts
    ] + sorted(name for name in peer_texts if name not in cfg.agents)

    compiled_entries: list[CompiledEntry] = []
    schema_warnings: list[tuple[str, str]] = []
    warnings = list(plan.warnings)
    for name in ordered_ok_agents:
        entry = extract_brief(
            name,
            peer_texts[name],
            max_chars=cfg.budgets.delta_per_agent_max_chars,
        )
        compiled_entries.append(entry)
        if entry.used_fallback:
            warn_msg = entry.warning or SCHEMA_WARNING
            schema_warnings.append((name, warn_msg))
            warnings.append(f"{name}: {warn_msg}")

    delta_md = compile_round_delta(
        plan.round_no,
        compiled_entries,
        max_chars_per_agent=cfg.budgets.delta_per_agent_max_chars,
    )

    try:
        with db.connect() as conn:
            db.assert_lease_held(conn, lease_token)
    except LeaseError as exc:
        raise OrchestrationError(
            f"Lost domain lease before publishing round {plan.round_no}: {exc}"
        ) from exc

    # Atomic publish of artifacts, delta, and MANIFEST.md.
    for name in ordered_ok_agents:
        art_target = rika_dir / "artifacts" / f"r{plan.round_no}_{name}.md"
        if name in attempt_succeeded or not art_target.is_file():
            atomic_write_text(art_target, peer_texts[name])

    delta_rel = f".rika/deltas/r{plan.round_no}_delta.md"
    delta_abs = repo_root / delta_rel
    atomic_write_text(delta_abs, delta_md)

    manifest_entries = collect_round_manifest_entries(rika_dir, max_round=plan.round_no)
    manifest_content = render_manifest_md(manifest_entries, cfg.budgets.manifest_max_chars)
    atomic_write_text(rika_dir / "MANIFEST.md", manifest_content)

    # Persist SQLite state fenced by lease_token.
    db.record_round_delta(
        plan.round_no,
        plan.attempt_no,
        delta_rel,
        delta_md,
        lease_token,
    )

    for name, warn_msg in schema_warnings:
        db.log_event(
            plan.round_no,
            name,
            "SCHEMA_WARNING",
            summary_md=warn_msg,
            lease_token=lease_token,
        )

    _record_turn_ok_updates(
        db=db,
        plan=plan,
        turns_by_agent=turns_by_agent,
        results=results,
        attempt_succeeded=attempt_succeeded,
        execution_cwd=execution_cwd,
        archive_session=use_isolated_retry,
        artifact_path_fn=lambda name, _res: f".rika/artifacts/r{plan.round_no}_{name}.md",
        summary_md="Turn succeeded",
        lease_token=lease_token,
    )

    _persist_non_ok_outcomes(
        db=db,
        cfg=cfg,
        round_no=plan.round_no,
        failed_results=failed_results,
        skipped_cooldowns=skipped_cooldowns,
        lease_token=lease_token,
        turns_by_agent=turns_by_agent,
    )

    db.log_event(
        plan.round_no,
        "rika",
        "ROUND_COMPILED",
        summary_md=(
            f"Compiled round {plan.round_no} attempt {plan.attempt_no} "
            f"({len(ordered_ok_agents)} agent(s))"
        ),
        artifact_path=delta_rel,
        lease_token=lease_token,
    )

    all_ok = (
        all(name in peer_texts for name in plan.enabled_agents)
        and not failed_results
        and not skipped_cooldowns
    )
    final_status: Literal["COMPLETED", "PARTIAL_OK"] = (
        "COMPLETED" if all_ok else "PARTIAL_OK"
    )
    db.finish_round(
        plan.round_no,
        final_status,
        total_succeeded,
        lease_token,
        room_status="IDLE",
        new_phase=plan.mode,
        current_round=plan.round_no,
    )

    return RoundRunSummary(
        round_no=plan.round_no,
        attempt_no=plan.attempt_no,
        mode=plan.mode,
        status=final_status,
        succeeded_agents=ordered_ok_agents,
        failed_agents=[name for name in plan.candidate_agents if name in failed_results],
        skipped_agents=list(skipped_cooldowns.keys()),
        delta_path=delta_abs,
        warnings=warnings,
    )


def _run_orchestrated_round(
    repo_root: Path,
    *,
    command_name: str,
    plan_factory: Callable[[Path, RikaConfig, Database], _RoundPlan],
    on_event: Callable[[StreamEvent], None] | None,
) -> RoundRunSummary:
    repo_root = Path(repo_root)
    rika_dir = repo_root / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise OrchestrationError(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)

    try:
        lease_token = db.acquire_lease(
            command=command_name,
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        )
    except LeaseError as exc:
        with db.connect() as conn:
            lease_row = conn.execute(
                "SELECT command FROM leases WHERE room_id = 'default'"
            ).fetchone()
        if lease_row is not None and lease_row["command"] == "swarm":
            raise OrchestrationError(
                f"Cannot run '{command_name}' while a swarm run is active "
                "(RUNNING/PAUSING); pause or cancel the swarm first."
            ) from exc
        raise OrchestrationError(f"Could not acquire domain lease: {exc}") from exc

    try:
        queries.check_swarm_phase_compatibility(
            db,
            command=command_name,
            error_cls=OrchestrationError,
        )
        try:
            cfg = load_config(rika_dir)
        except (FileNotFoundError, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            raise OrchestrationError(f"Failed to load .rika/config.toml: {exc}") from exc

        try:
            plan = plan_factory(rika_dir, cfg, db)
        except (
            KeyError,
            ValueError,
            OSError,
            QueryError,
            PhaseTransitionError,
            LeaseError,
        ) as exc:
            raise OrchestrationError(str(exc)) from exc

        now_utc = _utc_now()
        active_agents, skipped_cooldowns = _filter_cooldowns(
            db,
            plan.candidate_agents,
            force=plan.force,
            now_utc=now_utc,
        )

        if plan.is_retry and not active_agents:
            for name, cooldown_until in skipped_cooldowns.items():
                db.log_event(
                    plan.round_no,
                    name,
                    "COOLDOWN_SKIPPED",
                    summary_md=f"Skipped due to active cooldown until {cooldown_until}",
                    lease_token=lease_token,
                )
            raise OrchestrationError(
                f"All retry target(s) in round {plan.round_no} are on active cooldown; "
                "use 'rika retry --force' or wait for cooldown expiry."
            )

        use_isolated_retry = (
            plan.is_retry
            and plan.prior_status == "PARTIAL_OK"
            and any((rika_dir / "artifacts").glob(f"r{plan.round_no}_*.md"))
        )

        staging_root = get_staging_root(repo_root)
        staging_dir = staging_root / f"r{plan.round_no}_a{plan.attempt_no}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        decisions_md = _read_contained_rika_doc(rika_dir, "DECISIONS.md")

        if use_isolated_retry:
            manifest_entries = collect_round_manifest_entries(
                rika_dir, max_round=plan.round_no - 1
            )
            manifest_md = render_manifest_md(
                manifest_entries, cfg.budgets.manifest_max_chars
            )
        else:
            manifest_entries = []
            manifest_md = _read_contained_rika_doc(rika_dir, "MANIFEST.md")

        ws_ctx = (
            _IsolatedRetryWorkspace(
                repo_root,
                plan.round_no,
                brief_md=plan.brief_md,
                decisions_md=decisions_md,
                manifest_md=manifest_md,
                manifest_entries=manifest_entries,
            )
            if use_isolated_retry
            else None
        )

        try:
            wt_dir = ws_ctx.__enter__() if ws_ctx is not None else None
            execution_cwd = wt_dir if wt_dir is not None else repo_root

            turns = _prepare_agent_turns(
                plan=plan,
                active_agents=active_agents,
                cfg=cfg,
                db=db,
                rika_dir=rika_dir,
                staging_root=staging_root,
                execution_cwd=execution_cwd,
                manifest_md=manifest_md,
                decisions_md=decisions_md,
                lease_token=lease_token,
                now_utc=now_utc,
            )
            turns_by_agent = {turn.agent_name: turn for turn in turns}

            try:
                repo_snapshot = capture_cleanliness_snapshot(repo_root, include_rika=True)
                wt_snapshot = (
                    capture_cleanliness_snapshot(wt_dir, include_rika=True)
                    if wt_dir is not None
                    else None
                )
            except CleanlinessError as exc:
                raise OrchestrationError(f"Pre-round cleanliness check failed: {exc}") from exc

            try:
                db.create_round(
                    round_no=plan.round_no,
                    attempt_no=plan.attempt_no,
                    mode=plan.mode,
                    quorum_required=plan.effective_quorum,
                    lease_token=lease_token,
                )
            except (LeaseError, ValueError, KeyError) as exc:
                raise OrchestrationError(f"Failed to start round {plan.round_no}: {exc}") from exc

            results = asyncio.run(
                _execute_round_async(
                    turns=turns,
                    plan=plan,
                    cfg=cfg,
                    db=db,
                    lease_token=lease_token,
                    execution_cwd=execution_cwd,
                    staging_dir=staging_dir,
                    on_event=on_event,
                )
            )

            return _publish_and_finalize_round(
                repo_root=repo_root,
                rika_dir=rika_dir,
                cfg=cfg,
                db=db,
                plan=plan,
                turns_by_agent=turns_by_agent,
                results=results,
                skipped_cooldowns=skipped_cooldowns,
                execution_cwd=execution_cwd,
                use_isolated_retry=use_isolated_retry,
                repo_snapshot=repo_snapshot,
                wt_snapshot=wt_snapshot,
                wt_dir=wt_dir,
                lease_token=lease_token,
            )
        finally:
            if ws_ctx is not None:
                ws_ctx.cleanup()
    finally:
        try:
            db.release_lease(lease_token)
        except LeaseError:
            pass


def run_council(
    repo_root: Path,
    task: str | None = None,
    *,
    allow_partial: bool = False,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> RoundRunSummary:
    """Execute Round 1 Blind Council across enabled agents in `READ_ONLY` mode."""
    return _run_orchestrated_round(
        repo_root,
        command_name="council",
        plan_factory=lambda rika_dir, cfg, db: _prepare_council_plan(
            rika_dir,
            cfg,
            db,
            task,
            allow_partial=allow_partial,
        ),
        on_event=on_event,
    )


def run_critique(
    repo_root: Path,
    *,
    fresh: bool = False,
    allow_partial: bool = False,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> RoundRunSummary:
    """Execute Round `N` Blind Critique over prior compiled deltas."""
    return _run_orchestrated_round(
        repo_root,
        command_name="critique",
        plan_factory=lambda rika_dir, cfg, db: _prepare_critique_plan(
            rika_dir,
            cfg,
            db,
            fresh=fresh,
            allow_partial=allow_partial,
        ),
        on_event=on_event,
    )


def run_retry(
    repo_root: Path,
    *,
    force: bool = False,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> RoundRunSummary:
    """Retry incomplete agents in the latest `PARTIAL_OK` or `QUORUM_NOT_MET` round."""
    return _run_orchestrated_round(
        repo_root,
        command_name="retry",
        plan_factory=lambda rika_dir, cfg, db: _prepare_retry_plan(
            rika_dir,
            cfg,
            db,
            force=force,
        ),
        on_event=on_event,
    )
