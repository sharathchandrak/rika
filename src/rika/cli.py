"""Rika CLI entrypoint (`init`, `doctor`, `status`, `council`, `critique`, `retry`, `lock`, `bakeoff`, `clean`, `ui`, `mcp`, `skill`)."""

from __future__ import annotations

import asyncio
import importlib
import importlib.resources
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
    from rika.ui_server import UiServerHandle

app = typer.Typer(
    name="rika",
    help="Rika — Deterministic multi-agent orchestration domain.",
    no_args_is_help=True,
)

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
    "get_process_create_time": ("rika.proc", "get_process_create_time"),
    "reap_process_tree": ("rika.proc", "reap_process_tree"),
    "UiServerError": ("rika.ui_server", "UiServerError"),
    "UiServerHandle": ("rika.ui_server", "UiServerHandle"),
    "serve_ui": ("rika.ui_server", "serve_ui"),
    "run_stdio_server": ("rika.mcp_server", "run_stdio_server"),
}

_HANDLED_ERROR_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("rika.orchestrator", "OrchestrationError", True),
    ("rika.bakeoff", "BakeoffError", True),
    ("rika.ui_server", "UiServerError", False),
    ("rika.cleanliness", "CleanlinessError", False),
    ("rika.lock", "LockError", False),
    ("rika.db", "LeaseError", False),
    ("rika.db", "PhaseTransitionError", False),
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
    try:
        rika_dir = _lazy("init_blackboard")(Path.cwd())
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Failed to initialize Rika domain: {exc}", err=True)
        raise typer.Exit(code=1) from exc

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
) -> None:
    """Verify git and configured agent CLI binaries without mutating domain state."""
    _reject_if_nested("doctor")
    rika_dir = Path.cwd() / ".rika"
    queries_mod = _lazy("queries")
    query_error_cls = queries_mod.QueryError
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
        if smoke and _smoke_failed(health, probe_error):
            any_smoke_failed = True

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
        db_cls = _lazy("Database")
        lease_error_cls = _lazy("LeaseError")
        reap_fn = _lazy("reap_process_tree")
        create_time_fn = _lazy("get_process_create_time")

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

        db = db_cls(db_path)
        try:
            db.reconcile_startup_recovery(reap_fn)
        except (sqlite3.Error, OSError) as exc:
            typer.echo(f"Domain state error: {exc}", err=True)
            raise typer.Exit(code=1) from exc

        try:
            lease_token = db.acquire_lease(
                "status",
                os.getpid(),
                create_time_fn(os.getpid()),
                ttl_sec=30,
            )
        except lease_error_cls as exc:
            typer.echo(
                f"Cannot clear cooldown while another command holds the domain lease: {exc}",
                err=True,
            )
            raise typer.Exit(code=1) from exc

        try:
            cleared_count = db.clear_cooldown(clear_cooldown, lease_token=lease_token)
        except lease_error_cls as exc:
            typer.echo(f"Failed to clear cooldown: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            try:
                db.release_lease(lease_token)
            except lease_error_cls:
                pass

        typer.echo(
            f"Cleared cooldown for '{clear_cooldown}' ({cleared_count} record(s) updated)."
        )

    try:
        summary = queries_mod.read_room_summary(repo_root)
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
