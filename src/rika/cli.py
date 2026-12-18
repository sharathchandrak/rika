"""Rika CLI entrypoint (`init`, `doctor`, `status`, `council`, `critique`, `retry`, `lock`, `bakeoff`, `clean`, `swarm`, `memory`, `ui`, `mcp`, `skill`)."""

from __future__ import annotations

import asyncio
import importlib
import importlib.resources
import json
import os
import sqlite3
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

if TYPE_CHECKING:
    from rika.adapters import AdapterHealth
    from rika.bakeoff import BakeoffRunSummary, CleanSummary
    from rika.config import AgentProfileConfig, RikaConfig
    from rika.lock import LockResult
    from rika.orchestrator import RoundRunSummary
    from rika.swarm import SwarmCleanSummary, SwarmPromoteResult, SwarmRunSummary
    from rika.ui_server import UiServerHandle

app = typer.Typer(
    name="rika",
    help="Rika — Deterministic multi-agent orchestration domain.",
    no_args_is_help=True,
)
swarm_app = typer.Typer(
    name="swarm",
    help="Autonomous multi-agent swarm execution and human controls.",
    no_args_is_help=True,
)
app.add_typer(swarm_app, name="swarm")
memory_app = typer.Typer(
    name="memory",
    help="Inspect and manage scoped empirical domain memory.",
    no_args_is_help=True,
)
app.add_typer(memory_app, name="memory")

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    "queries": ("rika.queries", None),
    "QueryError": ("rika.queries", "QueryError"),
    "AdapterHealth": ("rika.adapters", "AdapterHealth"),
    "get_adapter": ("rika.adapters", "get_adapter"),
    "BakeoffError": ("rika.bakeoff", "BakeoffError"),
    "BakeoffRunSummary": ("rika.bakeoff", "BakeoffRunSummary"),
    "CleanSummary": ("rika.bakeoff", "CleanSummary"),
    "run_bakeoff": ("rika.bakeoff", "run_bakeoff"),
    "run_clean": ("rika.bakeoff", "run_clean"),
    "atomic_write_text": ("rika.blackboard", "atomic_write_text"),
    "init_blackboard": ("rika.blackboard", "init_blackboard"),
    "CleanlinessError": ("rika.cleanliness", "CleanlinessError"),
    "AgentProfileConfig": ("rika.config", "AgentProfileConfig"),
    "RikaConfig": ("rika.config", "RikaConfig"),
    "_home_dir": ("rika.config", "_home_dir"),
    "Database": ("rika.db", "Database"),
    "ReadOnlyDatabase": ("rika.db", "ReadOnlyDatabase"),
    "LeaseError": ("rika.db", "LeaseError"),
    "PhaseTransitionError": ("rika.db", "PhaseTransitionError"),
    "LockError": ("rika.lock", "LockError"),
    "LockResult": ("rika.lock", "LockResult"),
    "run_lock": ("rika.lock", "run_lock"),
    "OrchestrationError": ("rika.orchestrator", "OrchestrationError"),
    "RoundRunSummary": ("rika.orchestrator", "RoundRunSummary"),
    "run_council": ("rika.orchestrator", "run_council"),
    "run_critique": ("rika.orchestrator", "run_critique"),
    "run_retry": ("rika.orchestrator", "run_retry"),
    "SwarmCleanSummary": ("rika.swarm", "SwarmCleanSummary"),
    "SwarmError": ("rika.swarm", "SwarmError"),
    "SwarmPromoteResult": ("rika.swarm", "SwarmPromoteResult"),
    "SwarmRunSummary": ("rika.swarm", "SwarmRunSummary"),
    "cancel_swarm": ("rika.swarm", "cancel_swarm"),
    "clean_swarm": ("rika.swarm", "clean_swarm"),
    "edit_swarm_task": ("rika.swarm", "edit_swarm_task"),
    "inject_swarm_task": ("rika.swarm", "inject_swarm_task"),
    "override_swarm_task": ("rika.swarm", "override_swarm_task"),
    "pause_swarm": ("rika.swarm", "pause_swarm"),
    "promote_swarm": ("rika.swarm", "promote_swarm"),
    "resume_swarm": ("rika.swarm", "resume_swarm"),
    "start_swarm": ("rika.swarm", "start_swarm"),
    "update_swarm_config": ("rika.swarm", "update_swarm_config"),
    "settings": ("rika.settings", None),
    "SymlinkEscapeError": ("rika.fs_safety", "SymlinkEscapeError"),
    "get_process_create_time": ("rika.proc", "get_process_create_time"),
    "reap_process_tree": ("rika.proc", "reap_process_tree"),
    "UiServerError": ("rika.ui_server", "UiServerError"),
    "UiServerHandle": ("rika.ui_server", "UiServerHandle"),
    "serve_ui": ("rika.ui_server", "serve_ui"),
    "run_stdio_server": ("rika.mcp_server", "run_stdio_server"),
    "sync_memory_md": ("rika.memory", "sync_memory_md"),
    "worktrees": ("rika.worktrees", None),
}

_HANDLED_ERROR_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("rika.orchestrator", "OrchestrationError", True),
    ("rika.bakeoff", "BakeoffError", True),
    ("rika.swarm", "SwarmError", True),
    ("rika.ui_server", "UiServerError", False),
    ("rika.cleanliness", "CleanlinessError", False),
    ("rika.lock", "LockError", False),
    ("rika.db", "LeaseError", False),
    ("rika.db", "PhaseTransitionError", False),
    ("sqlite3", "Error", False),
    ("rika.queries", "QueryError", False),
)


def _resolve_lazy(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    module = importlib.import_module(module_name)
    value = module if attr_name is None else getattr(module, attr_name)
    globals()[name] = value
    return value


def __getattr__(name: str) -> Any:
    return _resolve_lazy(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return _resolve_lazy(name)


def _reject_if_nested(command: str) -> None:
    """Refuse guarded CLI commands inside nested Rika child agent turns (`RIKA_NESTED=1`)."""
    if os.environ.get("RIKA_NESTED", "").strip() == "1":
        typer.echo(
            f"Error: 'rika {command}' is disabled inside nested Rika child agent turns (RIKA_NESTED=1).",
            err=True,
        )
        raise typer.Exit(code=2)


def _check_git_version() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"unavailable ({exc})"

    output = (proc.stdout or proc.stderr).strip()
    first_line = output.splitlines()[0].strip() if output else ""
    if proc.returncode == 0 and first_line:
        return True, first_line
    detail = first_line or f"exit code {proc.returncode}"
    return False, f"unavailable ({detail})"


async def _probe_single_adapter(
    name: str,
    profile: AgentProfileConfig,
    default_cooldown_sec: int,
    smoke: bool,
    smoke_timeout_sec: int = 90,
) -> tuple[str, AdapterHealth | None, str | None]:
    try:
        adapter = _lazy("get_adapter")(
            name, profile, default_cooldown_sec=default_cooldown_sec
        )
    except ValueError as exc:
        return name, None, str(exc)

    try:
        health = await adapter.check_health(
            smoke=smoke, smoke_timeout_sec=smoke_timeout_sec
        )
    except OSError as exc:
        return name, None, str(exc)
    return name, health, None


async def _probe_enabled_adapters(
    cfg: RikaConfig,
    smoke: bool,
    smoke_timeout_sec: int = 90,
) -> dict[str, tuple[AdapterHealth | None, str | None]]:
    tasks = [
        _probe_single_adapter(
            name=name,
            profile=profile,
            default_cooldown_sec=cfg.room.default_cooldown_sec,
            smoke=smoke,
            smoke_timeout_sec=smoke_timeout_sec,
        )
        for name, profile in cfg.agents.items()
        if profile.enabled
    ]
    if not tasks:
        return {}
    results = await asyncio.gather(*tasks)
    return {name: (health, err) for name, health, err in results}


def _smoke_failed(health: AdapterHealth | None, probe_error: str | None) -> bool:
    if probe_error is not None:
        return True
    if health is None or not health.found:
        return False
    if health.authenticated is False:
        return True
    if health.smoke_ok is not None:
        return not health.smoke_ok
    detail_lower = health.detail.lower()
    if "smoke failed" in detail_lower:
        return True
    for segment in detail_lower.split(";"):
        segment = segment.strip()
        if segment.startswith("smoke="):
            return segment != "smoke=ok"
    return False


def _format_auth_state(authenticated: bool | None) -> str:
    if authenticated is True:
        return "auth=OK"
    if authenticated is False:
        return "auth=UNAUTHENTICATED"
    return "auth=UNKNOWN"


def _format_profile_model_effort_suffix(model: str, effort: str) -> str:
    """Format non-empty configured `model`/`effort` tags for doctor lines."""
    parts: list[str] = []
    if model:
        parts.append(f"model={model}")
    if effort:
        parts.append(f"effort={effort}")
    return (" " + " ".join(parts)) if parts else ""


def _format_health_model_effort_suffix(health: AdapterHealth) -> str:
    """Format configured or detected-default `model` and `effort` tags for FOUND lines."""
    parts: list[str] = []
    if health.configured_model:
        parts.append(f"model={health.configured_model}")
    elif health.detected_default_model:
        parts.append(f"model={health.detected_default_model}(default)")
    if health.configured_effort:
        parts.append(f"effort={health.configured_effort}")
    return (" " + " ".join(parts)) if parts else ""


@app.command()
def init() -> None:
    """Initialize `.rika/` blackboard, config, `.gitignore`, and SQLite state."""
    _reject_if_nested("init")
    rika_dir = _run_cli_action(lambda: _lazy("init_blackboard")(Path.cwd()))
    typer.echo(f"Initialized Rika domain at {rika_dir}")


@app.command()
def doctor(
    smoke: bool = typer.Option(
        False,
        "--smoke",
        help="Run a minimal read-only prompt check against found enabled adapters.",
    ),
    smoke_timeout: Annotated[
        int | None,
        typer.Option(
            "--smoke-timeout",
            min=1,
            help="Per-adapter smoke turn timeout in seconds (defaults to room.smoke_timeout_sec).",
        ),
    ] = None,
    reset_health: bool = typer.Option(
        False,
        "--reset-health",
        help="Reset agent_health rows to READY for enabled adapters that pass probes (preserves active 429 cooldowns).",
    ),
) -> None:
    """Verify git and configured agent CLI binaries (and optionally reset healthy agents to READY)."""
    _reject_if_nested("doctor")
    queries_mod = _lazy("queries")
    query_error_cls = queries_mod.QueryError
    repo_root = Path.cwd()
    if reset_health:
        room_not_init_cls = queries_mod.RoomNotInitializedError
        try:
            repo_root = queries_mod.resolve_repo_root(pinned_repo=repo_root)
        except room_not_init_cls as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        except query_error_cls as exc:
            typer.echo(f"Domain state error: {exc}", err=True)
            raise typer.Exit(code=1) from exc
    rika_dir = repo_root / ".rika"
    try:
        cfg = queries_mod.load_optional_config(rika_dir)
    except (query_error_cls, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Failed to load configuration: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    git_ok, git_detail = _check_git_version()
    typer.echo(f"git: {'OK' if git_ok else 'MISSING/ERROR'} - {git_detail}")

    effective_smoke_timeout = (
        smoke_timeout if smoke_timeout is not None else cfg.room.smoke_timeout_sec
    )
    probe_results = asyncio.run(
        _probe_enabled_adapters(
            cfg, smoke=smoke, smoke_timeout_sec=effective_smoke_timeout
        )
    )

    any_smoke_failed = False
    passed_agents: list[str] = []
    typer.echo("agents:")
    for name, profile in cfg.agents.items():
        cfg_suffix = _format_profile_model_effort_suffix(
            profile.model, profile.effort
        )
        if not profile.enabled:
            typer.echo(f"  {name}: DISABLED (adapter={profile.adapter}){cfg_suffix}")
            continue

        health, probe_error = probe_results[name]
        if probe_error is not None:
            typer.echo(f"  {name}: ERROR - {probe_error}{cfg_suffix}")
            if smoke:
                any_smoke_failed = True
            continue

        assert health is not None
        if not health.found:
            typer.echo(f"  {name}: MISSING - {health.detail}{cfg_suffix}")
            continue

        version_str = health.version or "unknown"
        auth_str = _format_auth_state(health.authenticated)
        model_effort_suffix = _format_health_model_effort_suffix(health)
        detail_suffix = f" ({health.detail})" if health.detail else ""
        typer.echo(
            f"  {name}: FOUND path={health.binary_path} version={version_str} "
            f"{auth_str}{model_effort_suffix}{detail_suffix}"
        )
        smoke_err = _smoke_failed(health, probe_error) if smoke else False
        if smoke and smoke_err:
            any_smoke_failed = True
        if health.authenticated is True and not smoke_err:
            passed_agents.append(name)

    if reset_health:
        settings_mod = _lazy("settings")
        lease_error_cls = _lazy("LeaseError")
        symlink_escape_cls = _lazy("SymlinkEscapeError")
        try:
            clear_res = settings_mod.clear_agent_health_rows(
                repo_root,
                passed_agents,
                lease_command="doctor",
                reconcile_recovery=True,
                preserve_active_cooldown=True,
            )
        except (
            lease_error_cls,
            query_error_cls,
            symlink_escape_cls,
            sqlite3.Error,
            OSError,
        ) as exc:
            typer.echo(f"Failed to reset agent health: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        cleared_agents = clear_res["cleared_agents"]
        cleared_count = int(clear_res["cleared_count"])
        targets_str = ", ".join(cleared_agents) if cleared_agents else "none"
        typer.echo(f"Reset health to READY for {cleared_count} agent(s): {targets_str}")

    if smoke and any_smoke_failed:
        raise typer.Exit(code=1)


@app.command()
def status(
    clear_cooldown: str | None = typer.Option(
        None,
        "--clear-cooldown",
        help="Reset cooldown/error state for a specific agent name or 'all'.",
    ),
) -> None:
    """Display domain phase, latest round, active worktrees, and agent health."""
    _reject_if_nested("status")
    repo_root = Path.cwd()
    queries_mod = _lazy("queries")
    query_error_cls = queries_mod.QueryError

    if clear_cooldown is not None:
        room_not_init_cls = queries_mod.RoomNotInitializedError
        try:
            resolved_root = queries_mod.resolve_repo_root(pinned_repo=repo_root)
        except room_not_init_cls as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        except query_error_cls as exc:
            typer.echo(f"Domain state error: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        rika_dir = resolved_root / ".rika"
        db_path = rika_dir / "state.sqlite"

        try:
            cfg = queries_mod.load_optional_config(rika_dir)
        except (query_error_cls, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            typer.echo(f"Failed to load configuration: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        ro_db_cls = _lazy("ReadOnlyDatabase")
        lease_error_cls = _lazy("LeaseError")
        symlink_escape_cls = _lazy("SymlinkEscapeError")
        settings_mod = _lazy("settings")

        ro_db = ro_db_cls(db_path)
        try:
            with ro_db.snapshot():
                ro_db.get_room()
                health_rows = ro_db.list_agent_health()
        except (KeyError, sqlite3.Error, OSError, ValueError) as exc:
            typer.echo(f"Domain state error: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        known_agents = set(cfg.agents.keys()) | {
            row["agent_name"] for row in health_rows
        }
        if clear_cooldown != "all" and clear_cooldown not in known_agents:
            known_list = ", ".join(sorted(known_agents)) if known_agents else "none"
            typer.echo(
                f"Unknown agent '{clear_cooldown}'. Valid targets: all, {known_list}",
                err=True,
            )
            raise typer.Exit(code=1)

        try:
            clear_res = settings_mod.clear_agent_health_rows(
                resolved_root,
                clear_cooldown,
                lease_command="status",
                reconcile_recovery=True,
                preserve_active_cooldown=False,
            )
        except lease_error_cls as exc:
            typer.echo(
                f"Cannot clear cooldown while another command holds the domain lease: {exc}",
                err=True,
            )
            raise typer.Exit(code=1) from exc
        except (query_error_cls, symlink_escape_cls, sqlite3.Error, OSError) as exc:
            typer.echo(f"Domain state error: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        cleared_count = int(clear_res["cleared_count"])
        typer.echo(
            f"Cleared cooldown for '{clear_cooldown}' ({cleared_count} record(s) updated)."
        )

    try:
        summary = queries_mod.read_room_summary(repo_root)
        swarm_state = queries_mod.read_swarm_state(repo_root)
    except (
        query_error_cls,
        ValueError,
        tomllib.TOMLDecodeError,
        sqlite3.Error,
        OSError,
        KeyError,
    ) as exc:
        typer.echo(f"Domain state error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    room = summary["room"]
    latest_round = summary["latest_round"]
    non_cleaned_worktrees = summary["active_worktrees"]
    agents = summary["agents"]

    typer.echo(
        f"Domain: phase={room['phase']} status={room['status']} "
        f"current_round={room['current_round']} decisions_rev={room['decisions_rev']}"
    )

    if latest_round is None:
        typer.echo("Latest round: none")
    else:
        typer.echo(
            f"Latest round: r{latest_round['round_no']} attempt={latest_round['attempt_no']} "
            f"mode={latest_round['mode']} status={latest_round['status']} "
            f"succeeded={latest_round['succeeded_count']}/{latest_round['quorum_required']}"
        )

    swarm_run = swarm_state.get("run")
    if swarm_run is not None:
        swarm_tasks = swarm_state.get("tasks") or []
        finished_count = sum(
            1 for task in swarm_tasks if task.get("status") == "FINISHED"
        )
        typer.echo(
            f"Swarm: run_id={swarm_run['id']} status={swarm_run['status']} "
            f"cycle={swarm_run['cycle_count']} tasks={finished_count}/{len(swarm_tasks)} "
            f"branch={swarm_run['integration_branch']}"
        )

    if not non_cleaned_worktrees:
        typer.echo("Active worktrees: none")
    else:
        typer.echo("Active worktrees:")
        for wt in non_cleaned_worktrees:
            wt_parts = [f"  {wt['agent_name']}: status={wt['status']}"]
            branch_name = str(wt.get("branch_name") or "").strip()
            wt_path = str(wt.get("path") or "").strip()
            check_summary = str(wt.get("check_summary") or "").strip()
            if branch_name:
                wt_parts.append(f"branch={branch_name}")
            if wt_path:
                wt_parts.append(f"path={wt_path}")
            if not branch_name and not wt_path and check_summary:
                wt_parts.append(f"detail={check_summary}")
            typer.echo(" ".join(wt_parts))

    typer.echo("Agents:")
    for agent in agents:
        configured_model = agent.get("configured_model")
        reported_model = agent.get("reported_model")
        if configured_model and reported_model and configured_model != reported_model:
            model_str = f"model={configured_model} (reported={reported_model})"
        elif configured_model:
            model_str = f"model={configured_model}"
        elif reported_model:
            model_str = f"model={reported_model} (reported)"
        else:
            model_str = "model=default"
        parts = [
            f"  {agent['name']}: {agent['status']}",
            f"turns={agent['turns']}",
            model_str,
        ]
        if agent.get("configured_effort"):
            parts.append(f"effort={agent['configured_effort']}")
        if not agent["enabled"]:
            parts.append("(disabled)")
        if agent.get("cooldown_until"):
            parts.append(f"cooldown_until={agent['cooldown_until']}")
        if agent.get("last_error"):
            parts.append(f"last_error={agent['last_error']}")
        typer.echo(" ".join(parts))


def _resolve_loaded_class(
    module_name: str,
    attr_name: str,
) -> type[BaseException] | None:
    mod = sys.modules.get(module_name)
    if mod is not None:
        cls = getattr(mod, attr_name, None)
        if isinstance(cls, type) and issubclass(cls, BaseException):
            return cls
    local = globals().get(attr_name)
    if isinstance(local, type) and issubclass(local, BaseException):
        return local
    return None


def _classify_handled_cli_error(exc: BaseException) -> int | None:
    if isinstance(exc, (OSError, ValueError, tomllib.TOMLDecodeError, KeyError)):
        return 1
    for module_name, attr_name, has_exit_code in _HANDLED_ERROR_SPECS:
        err_cls = _resolve_loaded_class(module_name, attr_name)
        if err_cls is not None and isinstance(exc, err_cls):
            return int(getattr(exc, "exit_code", 1)) if has_exit_code else 1
    return None


def _is_handled_cli_error(exc: BaseException) -> bool:
    return _classify_handled_cli_error(exc) is not None


def _run_cli_action[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except Exception as exc:
        exit_code = _classify_handled_cli_error(exc)
        if exit_code is None:
            raise
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=exit_code) from exc


def _echo_round_summary(summary: RoundRunSummary) -> None:
    succeeded = ", ".join(summary.succeeded_agents) if summary.succeeded_agents else "none"
    failed = ", ".join(summary.failed_agents) if summary.failed_agents else "none"
    skipped = ", ".join(summary.skipped_agents) if summary.skipped_agents else "none"
    delta = str(summary.delta_path) if summary.delta_path is not None else "none"
    typer.echo(
        f"Round: round={summary.round_no} attempt={summary.attempt_no} "
        f"mode={summary.mode} status={summary.status}"
    )
    typer.echo(f"  succeeded={succeeded}")
    typer.echo(f"  failed={failed}")
    typer.echo(f"  skipped={skipped}")
    typer.echo(f"  delta_path={delta}")
    if summary.warnings:
        typer.echo("  warnings:")
        for warning in summary.warnings:
            typer.echo(f"    - {warning}")


def _echo_lock_result(result: LockResult) -> None:
    typer.echo(
        f"Locked decision: decision_id=D-{result.decision_id} "
        f"decisions_rev={result.decisions_rev} phase={result.phase} "
        f"decisions_md_path={result.decisions_md_path}"
    )


def _echo_bakeoff_summary(summary: BakeoffRunSummary) -> None:
    typer.echo(
        f"Bakeoff: run_id={summary.run_id} base_commit={summary.base_commit[:12]}"
    )
    if not summary.results:
        typer.echo("  candidates=none")
    else:
        for res in summary.results:
            diff_str = str(res.diff_path) if res.diff_path is not None else "none"
            code_str = (
                str(res.check_exit_code)
                if res.check_exit_code is not None
                else "none"
            )
            branch_str = res.branch_name or "none"
            path_str = str(res.worktree_path) if res.worktree_path.parts else "none"
            typer.echo(
                f"  {res.agent_name}: status={res.status} worktree_id={res.worktree_id} "
                f"branch={branch_str} path={path_str} check_exit_code={code_str} "
                f"diff_path={diff_str}"
            )
            if res.check_summary:
                typer.echo(f"    summary={res.check_summary}")
    if summary.warnings:
        typer.echo("  warnings:")
        for warning in summary.warnings:
            typer.echo(f"    - {warning}")


def _echo_clean_summary(summary: CleanSummary) -> None:
    typer.echo(
        f"Cleaned: removed_worktrees={summary.removed_worktrees} "
        f"removed_branches={summary.removed_branches} "
        f"pruned_logs={summary.pruned_logs}"
    )
    if summary.warnings:
        typer.echo("  warnings:")
        for warning in summary.warnings:
            typer.echo(f"    - {warning}")


def _echo_swarm_run_summary(summary: SwarmRunSummary) -> None:
    typer.echo(
        f"Swarm: run_id={summary.run_id} status={summary.status} "
        f"cycle={summary.cycle_count} finished={summary.finished_tasks}/{summary.total_tasks} "
        f"unfinished={summary.unfinished_tasks}"
    )
    typer.echo(
        f"  base_branch={summary.base_branch or '(detached)'} "
        f"integration_branch={summary.integration_branch}"
    )
    if summary.stop_reason:
        typer.echo(f"  stop_reason={summary.stop_reason}")


def _echo_swarm_status(state: dict[str, Any]) -> None:
    run = state.get("run")
    if run is None:
        typer.echo("Swarm: none")
        return

    tasks = state.get("tasks") or []
    controls = state.get("controls") or []
    finished_count = sum(1 for task in tasks if task.get("status") == "FINISHED")
    typer.echo(
        f"Swarm: run_id={run['id']} status={run['status']} "
        f"cycle={run['cycle_count']} no_progress={run['no_progress_count']} "
        f"llm_turns={run['total_llm_turns']} tasks={finished_count}/{len(tasks)}"
    )
    typer.echo(
        f"  base_branch={run.get('base_branch') or '(detached)'} "
        f"integration_branch={run.get('integration_branch') or ''} "
        f"orchestrator={run.get('orchestrator_agent')} "
        f"verifier={run.get('verifier_agent')} "
        f"max_workers={run.get('max_total_workers')} "
        f"review_plan={bool(run.get('review_plan'))}"
    )
    if run.get("stop_reason"):
        typer.echo(f"  stop_reason={run['stop_reason']}")
    if run.get("promoted_at"):
        typer.echo(f"  promoted_at={run['promoted_at']}")
    if run.get("cleaned_at"):
        typer.echo(f"  cleaned_at={run['cleaned_at']}")

    pending_controls = [c for c in controls if c.get("status") == "PENDING"]
    if pending_controls:
        typer.echo(f"  pending_controls={len(pending_controls)}")

    if not tasks:
        typer.echo("Tasks: none")
        return

    by_task: dict[int, list[dict[str, Any]]] = {}
    for att in state.get("attempts") or []:
        tid = att.get("task_id")
        if tid is None:
            continue
        try:
            tid_int = int(tid)
        except (TypeError, ValueError):
            continue
        by_task.setdefault(tid_int, []).append(att)

    typer.echo("Tasks:")
    for task in tasks:
        worker = task.get("assigned_agent") or "-"
        verifier = task.get("verifier_agent") or "-"
        diff_part = f" diff={task['last_diff_path']}" if task.get("last_diff_path") else ""
        typer.echo(
            f"  #{task['id']} {task['task_key']} [{task['status']}] "
            f"(p={task['priority']}) {task['title']} "
            f"worker={worker} verifier={verifier} retries={task['retry_count']}{diff_part}"
        )
        has_non_ok, trail_str, error_lines = _lazy("worktrees").format_attempt_trail(
            by_task.get(int(task["id"]), []),
            max_attempts=4,
            max_error_chars=160,
            max_errors=3,
        )
        if has_non_ok:
            if trail_str:
                typer.echo(f"    attempts: {trail_str}")
            for att_no, worker_name, outcome, err_line in error_lines:
                typer.echo(
                    f"    error #{att_no} ({worker_name}, {outcome}): {err_line}"
                )


def _echo_swarm_clean_summary(summary: SwarmCleanSummary) -> None:
    typer.echo(
        f"Swarm cleaned: removed_worktrees={summary.removed_worktrees} "
        f"removed_branches={summary.removed_branches} "
        f"pruned_logs={summary.pruned_logs} "
        f"cleaned_runs={summary.cleaned_runs}"
    )
    if summary.warnings:
        typer.echo("  warnings:")
        for warning in summary.warnings:
            typer.echo(f"    - {warning}")


def _echo_ui_ready(handle: UiServerHandle) -> None:
    typer.echo(f"Rika UI listening on {handle.login_url}")
    sys.stdout.flush()


@app.command()
def council(
    task: Annotated[
        str | None,
        typer.Argument(
            help="Task brief text for Round 1 Blind Council (or read from .rika/BRIEF.md).",
        ),
    ] = None,
    allow_partial: Annotated[
        bool,
        typer.Option(
            "--allow-partial",
            help="Complete with PARTIAL_OK even if fewer than quorum agents succeed.",
        ),
    ] = False,
) -> None:
    """Run Round 1 Blind Council across enabled agents in read-only mode."""
    _reject_if_nested("council")
    summary = _run_cli_action(
        lambda: _lazy("run_council")(
            Path.cwd(), task=task, allow_partial=allow_partial
        )
    )
    _echo_round_summary(summary)


@app.command()
def critique(
    fresh: Annotated[
        bool,
        typer.Option(
            "--fresh",
            help="Archive active agent sessions and force a cold-start critique round.",
        ),
    ] = False,
    allow_partial: Annotated[
        bool,
        typer.Option(
            "--allow-partial",
            help="Complete with PARTIAL_OK even if fewer than quorum agents succeed.",
        ),
    ] = False,
) -> None:
    """Run a Blind Critique round over compiled peer deltas."""
    _reject_if_nested("critique")
    summary = _run_cli_action(
        lambda: _lazy("run_critique")(
            Path.cwd(), fresh=fresh, allow_partial=allow_partial
        )
    )
    _echo_round_summary(summary)


@app.command()
def retry(
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Bypass active agent cooldowns and retry incomplete agents.",
        ),
    ] = False,
) -> None:
    """Retry incomplete agents in the latest PARTIAL_OK or QUORUM_NOT_MET round."""
    _reject_if_nested("retry")
    summary = _run_cli_action(lambda: _lazy("run_retry")(Path.cwd(), force=force))
    _echo_round_summary(summary)


@app.command()
def lock(
    title: Annotated[
        str | None,
        typer.Option("--title", help="Canonical decision title."),
    ] = None,
    body: Annotated[
        str | None,
        typer.Option("--body", help="Canonical decision body (Markdown)."),
    ] = None,
    supersedes: Annotated[
        str | None,
        typer.Option(
            "--supersedes",
            help="Optional prior decision ID to supersede (e.g. D-1 or 1).",
        ),
    ] = None,
    edit: Annotated[
        bool,
        typer.Option(
            "--edit",
            help="Open $VISUAL or $EDITOR (falling back to notepad/vi) to author or edit the decision.",
        ),
    ] = False,
) -> None:
    """Lock a canonical decision into SQLite and regenerate `.rika/DECISIONS.md`."""
    _reject_if_nested("lock")
    result = _run_cli_action(
        lambda: _lazy("run_lock")(
            Path.cwd(),
            title=title,
            body=body,
            supersedes=supersedes,
            edit=edit,
        )
    )
    _echo_lock_result(result)


@app.command()
def bakeoff(
    spec: Annotated[
        str | None,
        typer.Argument(
            help="Optional implementation addendum appended to BRIEF.md and DECISIONS.md.",
        ),
    ] = None,
    allow_dirty: Annotated[
        bool,
        typer.Option(
            "--allow-dirty",
            help="Allow bake-off to snapshot HEAD even with uncommitted changes.",
        ),
    ] = False,
) -> None:
    """Run parallel out-of-tree git worktree bake-off across enabled agents."""
    _reject_if_nested("bakeoff")
    summary = _run_cli_action(
        lambda: _lazy("run_bakeoff")(Path.cwd(), spec=spec, allow_dirty=allow_dirty)
    )
    _echo_bakeoff_summary(summary)


@app.command()
def clean(
    all_items: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Prune all staging stream logs and scratch directories regardless of age (default prunes expired >24h logs only).",
        ),
    ] = False,
) -> None:
    """Remove bake-off worktrees, rika/* branches, and expired staging logs."""
    _reject_if_nested("clean")
    summary = _run_cli_action(lambda: _lazy("run_clean")(Path.cwd(), clean_all=all_items))
    _echo_clean_summary(summary)


@swarm_app.command("start")
def swarm_start(
    goal: Annotated[
        str | None,
        typer.Argument(
            help="Goal prompt for the swarm run (or omit to read .rika/BRIEF.md).",
        ),
    ] = None,
    from_brief: Annotated[
        bool,
        typer.Option(
            "--from-brief",
            help="Read the swarm goal explicitly from .rika/BRIEF.md.",
        ),
    ] = False,
    orchestrator: Annotated[
        str | None,
        typer.Option(
            "--orchestrator",
            help="Override configured orchestrator agent name.",
        ),
    ] = None,
    verifier: Annotated[
        str | None,
        typer.Option(
            "--verifier",
            help="Override configured default verifier agent name.",
        ),
    ] = None,
    max_workers: Annotated[
        int | None,
        typer.Option(
            "--max-workers",
            min=1,
            max=6,
            help="Override maximum concurrent worker slots (1-6).",
        ),
    ] = None,
    review_plan: Annotated[
        bool,
        typer.Option(
            "--review-plan",
            help="Pause after initial orchestrator planning for human review.",
        ),
    ] = False,
    allow_dirty: Annotated[
        bool,
        typer.Option(
            "--allow-dirty",
            help="Allow starting from a dirty working tree (snapshots HEAD only).",
        ),
    ] = False,
) -> None:
    """Start a new autonomous multi-agent swarm run."""
    _reject_if_nested("swarm start")
    if goal is not None and from_brief:
        typer.echo(
            "Error: Cannot pass both positional 'goal' and '--from-brief'.",
            err=True,
        )
        raise typer.Exit(code=2)
    summary = _run_cli_action(
        lambda: _lazy("start_swarm")(
            Path.cwd(),
            goal,
            from_brief=from_brief,
            orchestrator_agent=orchestrator,
            verifier_agent=verifier,
            max_workers=max_workers,
            review_plan=review_plan,
            allow_dirty=allow_dirty,
        )
    )
    _echo_swarm_run_summary(summary)


@swarm_app.command("status")
def swarm_status(
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Emit machine-readable swarm state JSON.",
        ),
    ] = False,
) -> None:
    """Inspect latest swarm run, tasks, controls, and board (read-only)."""
    _reject_if_nested("swarm status")
    queries_mod = _lazy("queries")
    query_error_cls = queries_mod.QueryError
    try:
        state = queries_mod.read_swarm_state(Path.cwd())
    except (
        query_error_cls,
        ValueError,
        tomllib.TOMLDecodeError,
        sqlite3.Error,
        OSError,
        KeyError,
    ) as exc:
        typer.echo(f"Domain state error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(json.dumps(state, indent=2))
        return
    _echo_swarm_status(state)


@swarm_app.command("pause")
def swarm_pause(
    immediate: Annotated[
        bool,
        typer.Option(
            "--immediate",
            help="Cancel active workers immediately instead of draining current batch.",
        ),
    ] = False,
) -> None:
    """Pause a running swarm gracefully or immediately."""
    _reject_if_nested("swarm pause")
    result = _run_cli_action(
        lambda: _lazy("pause_swarm")(Path.cwd(), immediate=immediate)
    )
    typer.echo(
        f"Swarm pause: run_id={result['run_id']} status={result['status']} "
        f"queued={result['queued']} control_id={result.get('control_id')}"
    )


@swarm_app.command("resume")
def swarm_resume() -> None:
    """Resume a paused, pausing, or interrupted swarm run."""
    _reject_if_nested("swarm resume")
    summary = _run_cli_action(lambda: _lazy("resume_swarm")(Path.cwd()))
    _echo_swarm_run_summary(summary)


@swarm_app.command("cancel")
def swarm_cancel() -> None:
    """Cancel the active or paused swarm run while keeping merged work."""
    _reject_if_nested("swarm cancel")
    result = _run_cli_action(lambda: _lazy("cancel_swarm")(Path.cwd()))
    typer.echo(
        f"Swarm cancel: run_id={result['run_id']} status={result['status']} "
        f"queued={result['queued']} control_id={result.get('control_id')}"
    )


@swarm_app.command("inject")
def swarm_inject(
    title: Annotated[
        str,
        typer.Option("--title", help="Task title (required)."),
    ],
    description: Annotated[
        str,
        typer.Option("--description", help="Detailed task description."),
    ] = "",
    task_key: Annotated[
        str | None,
        typer.Option("--task-key", help="Optional unique task key slug."),
    ] = None,
    allowed_paths: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-paths",
            help="Allowed relative path prefix (repeatable; defaults to '*').",
        ),
    ] = None,
    depends_on: Annotated[
        list[str] | None,
        typer.Option(
            "--depends-on",
            help="Upstream dependency task key (repeatable).",
        ),
    ] = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option(
            "--acceptance",
            help="Acceptance criterion (repeatable).",
        ),
    ] = None,
    preferred_agent: Annotated[
        str | None,
        typer.Option("--preferred-agent", help="Preferred worker agent name."),
    ] = None,
    priority: Annotated[
        int,
        typer.Option("--priority", help="Task scheduling priority (lower runs first)."),
    ] = 100,
) -> None:
    """Inject a new task into the active or paused swarm run."""
    _reject_if_nested("swarm inject")
    result = _run_cli_action(
        lambda: _lazy("inject_swarm_task")(
            Path.cwd(),
            title=title,
            description=description,
            allowed_paths=allowed_paths,
            depends_on=depends_on,
            acceptance_criteria=acceptance,
            preferred_agent=preferred_agent,
            priority=priority,
            task_key=task_key,
        )
    )
    task_info = result.get("task")
    task_part = (
        f" task_id={task_info['id']} task_key={task_info['task_key']}"
        if isinstance(task_info, dict)
        else ""
    )
    typer.echo(
        f"Swarm inject: run_id={result['run_id']} status={result['status']} "
        f"queued={result['queued']} control_id={result.get('control_id')}{task_part}"
    )


@swarm_app.command("override")
def swarm_override(
    task_id: Annotated[
        int,
        typer.Argument(min=1, help="Numeric swarm task ID."),
    ],
    to: Annotated[
        str,
        typer.Option(
            "--to",
            help="Target task status (QUEUED, INVALID, CANCELLED, UNFINISHED, or FINISHED).",
        ),
    ],
    reason: Annotated[
        str | None,
        typer.Option("--reason", help="Optional human override reason."),
    ] = None,
    approve_external: Annotated[
        bool,
        typer.Option(
            "--approve-external",
            help="Confirm external verification when overriding to FINISHED.",
        ),
    ] = False,
) -> None:
    """Manually override a non-active, non-FINISHED swarm task's status."""
    _reject_if_nested("swarm override")
    result = _run_cli_action(
        lambda: _lazy("override_swarm_task")(
            Path.cwd(),
            task_id,
            to_status=to,
            reason=reason,
            approve_external=approve_external,
        )
    )
    task_info = result.get("task")
    task_part = (
        f" task_id={task_info['id']} task_status={task_info['status']}"
        if isinstance(task_info, dict)
        else f" task_id={task_id}"
    )
    typer.echo(
        f"Swarm override: run_id={result['run_id']} status={result['status']} "
        f"queued={result['queued']} control_id={result.get('control_id')}{task_part}"
    )


@swarm_app.command("promote")
def swarm_promote(
    branch: Annotated[
        str | None,
        typer.Option(
            "--branch",
            help="Target branch to merge into (defaults to run base_branch).",
        ),
    ] = None,
    merge: Annotated[
        bool,
        typer.Option(
            "--merge",
            help="Create a merge commit when fast-forward merge is not possible.",
        ),
    ] = False,
    allow_partial: Annotated[
        bool,
        typer.Option(
            "--allow-partial",
            help="Allow promoting finished tasks from a non-COMPLETED run.",
        ),
    ] = False,
) -> None:
    """Validate Tier 1 checks and merge swarm integration branch into target branch."""
    _reject_if_nested("swarm promote")
    result = _run_cli_action(
        lambda: _lazy("promote_swarm")(
            Path.cwd(),
            target_branch=branch,
            merge=merge,
            allow_partial=allow_partial,
        )
    )
    typer.echo(
        f"Swarm promoted: run_id={result.run_id} target_branch={result.target_branch} "
        f"strategy={result.strategy} merged_commit={result.merged_commit[:12]}"
    )


@swarm_app.command("clean")
def swarm_clean() -> None:
    """Remove swarm worktrees, rika/swarm/* branches, and swarm staging logs."""
    _reject_if_nested("swarm clean")
    summary = _run_cli_action(lambda: _lazy("clean_swarm")(Path.cwd()))
    _echo_swarm_clean_summary(summary)


@swarm_app.command("config")
def swarm_config(
    orchestrator: Annotated[
        str | None,
        typer.Option(
            "--orchestrator",
            help="Set configured orchestrator agent name.",
        ),
    ] = None,
    verifier: Annotated[
        str | None,
        typer.Option(
            "--verifier",
            help="Set configured default verifier agent name.",
        ),
    ] = None,
    max_workers: Annotated[
        int | None,
        typer.Option(
            "--max-workers",
            min=1,
            max=6,
            help="Set maximum concurrent worker slots (1-6).",
        ),
    ] = None,
    max_concurrent_per_cli: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent-per-cli",
            min=1,
            max=4,
            help="Set maximum concurrent turns per CLI (1-4).",
        ),
    ] = None,
    test_parallel: Annotated[
        bool | None,
        typer.Option(
            "--test-parallel/--no-test-parallel",
            help="Enable or disable parallel Tier-1 checks across worktrees.",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Emit machine-readable swarm config JSON.",
        ),
    ] = False,
) -> None:
    """Read or update `[swarm]` and `[bakeoff].test_parallel` configuration."""
    _reject_if_nested("swarm config")
    if (
        orchestrator is None
        and verifier is None
        and max_workers is None
        and max_concurrent_per_cli is None
        and test_parallel is None
    ):
        cfg_dict = _run_cli_action(
            lambda: _lazy("queries").read_swarm_config(Path.cwd())
        )
    else:
        cfg_dict = _run_cli_action(
            lambda: _lazy("update_swarm_config")(
                Path.cwd(),
                orchestrator_agent=orchestrator,
                verifier_agent=verifier,
                max_concurrent_per_cli=max_concurrent_per_cli,
                max_total_workers=max_workers,
                test_parallel=test_parallel,
            )
        )
    if json_output:
        typer.echo(json.dumps(cfg_dict, indent=2))
        return
    typer.echo(
        f"Swarm config: orchestrator={cfg_dict['orchestrator_agent']} "
        f"verifier={cfg_dict['verifier_agent']} "
        f"max_total_workers={cfg_dict['max_total_workers']} "
        f"max_concurrent_per_cli={cfg_dict['max_concurrent_per_cli']} "
        f"test_parallel={bool(cfg_dict['test_parallel'])}"
    )


@memory_app.command("list")
def memory_list(
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Filter entries by kind ('convention' or 'invariant').",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Emit machine-readable domain memory JSON.",
        ),
    ] = False,
) -> None:
    """List empirical domain memory entries (read-only)."""
    _reject_if_nested("memory list")
    kind_filter: str | None = None
    if kind is not None:
        kind_filter = kind.strip().lower()
        if kind_filter not in ("convention", "invariant"):
            typer.echo(
                f"Error: invalid --kind '{kind}'. Expected 'convention' or 'invariant'.",
                err=True,
            )
            raise typer.Exit(code=2)

    queries_mod = _lazy("queries")
    state = _run_cli_action(lambda: queries_mod.read_memory_state(Path.cwd()))
    entries = list(state.get("entries") or [])
    if kind_filter is not None:
        entries = [entry for entry in entries if entry.get("kind") == kind_filter]

    payload = {
        "enabled": bool(state.get("enabled", True)),
        "count": len(entries),
        "entries": entries,
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return

    typer.echo(f"Domain memory: enabled={payload['enabled']} count={payload['count']}")
    if not entries:
        typer.echo("  (none)")
        return
    for entry in entries:
        prefixes = ", ".join(str(p) for p in (entry.get("path_prefixes") or ["*"]))
        typer.echo(
            f"  #{entry['id']} [{entry['kind']}] {entry['title']} "
            f"(scope={prefixes}, hits={entry.get('hit_count', 1)})"
        )
        typer.echo(f"    {entry['body']}")


@memory_app.command("clear")
def memory_clear(
    memory_id: Annotated[
        int | None,
        typer.Argument(
            min=1,
            help="Optional numeric memory ID to remove (clears all room memories if omitted).",
        ),
    ] = None,
) -> None:
    """Remove one or all empirical domain memory entries and sync `.rika/MEMORY.md`."""
    _reject_if_nested("memory clear")

    def _clear_action() -> int:
        queries_mod = _lazy("queries")
        resolved_root = queries_mod.resolve_repo_root(pinned_repo=Path.cwd())
        db_path = resolved_root / ".rika" / "state.sqlite"
        db = _lazy("Database")(db_path)
        db.reconcile_startup_recovery(_lazy("reap_process_tree"))
        create_time = _lazy("get_process_create_time")(os.getpid())
        with db.lease_session("memory", os.getpid(), create_time, ttl_sec=30) as token:
            cleared = db.clear_domain_memories(memory_id=memory_id, lease_token=token)
            _lazy("sync_memory_md")(resolved_root, db, lease_token=token)
        return cleared

    cleared_count = _run_cli_action(_clear_action)
    if memory_id is not None:
        typer.echo(f"Cleared domain memory #{memory_id} ({cleared_count} removed).")
    else:
        typer.echo(f"Cleared all domain memories ({cleared_count} removed).")


@app.command()
def ui(
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            min=0,
            max=65535,
            help="Loopback TCP port to bind on 127.0.0.1 (0 for ephemeral).",
        ),
    ] = None,
) -> None:
    """Serve the authenticated localhost web UI on 127.0.0.1."""
    _reject_if_nested("ui")
    _run_cli_action(
        lambda: _lazy("serve_ui")(Path.cwd(), port=port, on_ready=_echo_ui_ready)
    )


@app.command()
def mcp(
    repo: Annotated[
        Path | None,
        typer.Option(
            "--repo",
            help="Pin MCP scope to a specific Rika repository root.",
        ),
    ] = None,
    print_config: Annotated[
        bool,
        typer.Option(
            "--print-config",
            help="Print MCP server configuration JSON and exit.",
        ),
    ] = False,
) -> None:
    """Run the read-only stdio MCP server or print client configuration JSON."""
    rc = _lazy("run_stdio_server")(repo=repo, print_config=print_config)
    if rc != 0:
        raise typer.Exit(code=rc)


_SKILL_REL_PATHS: dict[tuple[str, str], tuple[str, ...]] = {
    ("project", "agents"): (".agents", "skills", "rika", "SKILL.md"),
    ("project", "gemini"): (".gemini", "skills", "rika", "SKILL.md"),
    ("project", "claude"): (".claude", "skills", "rika", "SKILL.md"),
    ("global", "agents"): (".agents", "skills", "rika", "SKILL.md"),
    ("global", "gemini"): (".gemini", "config", "skills", "rika", "SKILL.md"),
    ("global", "claude"): (".claude", "skills", "rika", "SKILL.md"),
}


def _resolve_skill_install_path(install_scope: str, target_name: str) -> Path:
    base = Path.cwd() if install_scope == "project" else _lazy("_home_dir")()
    return base.joinpath(*_SKILL_REL_PATHS[(install_scope, target_name)])


@app.command()
def skill(
    install: Annotated[
        str | None,
        typer.Option(
            "--install",
            help="Install bundled SKILL.md to 'project' or 'global' skills directory.",
        ),
    ] = None,
    target: Annotated[
        str | None,
        typer.Option(
            "--target",
            help="Target runtime when using --install ('agents', 'gemini', or 'claude'; default 'agents').",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help="Write bundled SKILL.md to an explicit file path.",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Overwrite an existing destination SKILL.md file.",
        ),
    ] = False,
) -> None:
    """Print or install the bundled Rika SKILL.md guide."""
    if install is not None or output is not None or target is not None:
        _reject_if_nested("skill")

    if output is not None and (install is not None or target is not None):
        typer.echo(
            "Error: --output cannot be combined with --install or --target.",
            err=True,
        )
        raise typer.Exit(code=2)

    if target is not None and install is None:
        typer.echo("Error: --target requires --install.", err=True)
        raise typer.Exit(code=2)

    install_scope: str | None = None
    target_name = "agents"
    if install is not None:
        install_scope = install.strip().lower()
        if install_scope not in ("project", "global"):
            typer.echo(
                f"Error: invalid --install scope '{install}'. Expected 'project' or 'global'.",
                err=True,
            )
            raise typer.Exit(code=2)
        if target is not None:
            target_name = target.strip().lower()
        if target_name not in ("agents", "gemini", "claude"):
            typer.echo(
                f"Error: invalid --target '{target}'. Expected 'agents', 'gemini', or 'claude'.",
                err=True,
            )
            raise typer.Exit(code=2)

    try:
        skill_bytes = (
            importlib.resources.files("rika")
            .joinpath("skills", "rika", "SKILL.md")
            .read_bytes()
        )
    except (OSError, FileNotFoundError) as exc:
        typer.echo(f"Error: failed to read bundled SKILL.md: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    skill_text = skill_bytes.decode("utf-8").replace("\r\n", "\n")

    if install_scope is None and output is None:
        sys.stdout.flush()
        buf = getattr(sys.stdout, "buffer", None)
        if buf is not None:
            buf.write(skill_text.encode("utf-8"))
            buf.flush()
        else:
            sys.stdout.write(skill_text)
            sys.stdout.flush()
        return

    if output is not None:
        dest_path = output
    else:
        assert install_scope is not None
        dest_path = _resolve_skill_install_path(install_scope, target_name)
    if (dest_path.exists() or dest_path.is_symlink()) and not force:
        typer.echo(
            f"Error: destination already exists: {dest_path} (pass --force to overwrite).",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        _lazy("atomic_write_text")(dest_path, skill_text)
    except OSError as exc:
        typer.echo(f"Error: failed to write {dest_path}: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Installed Rika skill to {dest_path}")


if __name__ == "__main__":
    app()
