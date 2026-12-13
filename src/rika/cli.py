"""Rika CLI entrypoint (`init`, `doctor`, `status`, `council`, `critique`, `retry`, `lock`, `bakeoff`, `clean`, `ui`)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from rika.adapters import AdapterHealth, get_adapter
from rika.bakeoff import (
    BakeoffError,
    BakeoffRunSummary,
    CleanSummary,
    run_bakeoff,
    run_clean,
)
from rika.blackboard import init_blackboard
from rika.cleanliness import CleanlinessError
from rika.config import AgentProfileConfig, RikaConfig, load_config
from rika.db import Database, LeaseError, PhaseTransitionError
from rika.lock import LockError, LockResult, run_lock
from rika.orchestrator import (
    OrchestrationError,
    RoundRunSummary,
    run_council,
    run_critique,
    run_retry,
)
from rika.proc import get_process_create_time, reap_process_tree
from rika.ui_server import UiServerError, UiServerHandle, serve_ui

app = typer.Typer(
    name="rika",
    help="Rika — Deterministic multi-agent orchestration room.",
    no_args_is_help=True,
)


def _load_optional_config(rika_dir: Path) -> RikaConfig:
    config_path = rika_dir / "config.toml"
    if config_path.is_file():
        return load_config(rika_dir)
    return RikaConfig()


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
) -> tuple[str, AdapterHealth | None, str | None]:
    try:
        adapter = get_adapter(name, profile, default_cooldown_sec=default_cooldown_sec)
    except ValueError as exc:
        return name, None, str(exc)

    try:
        health = await adapter.check_health(smoke=smoke)
    except OSError as exc:
        return name, None, str(exc)
    return name, health, None


async def _probe_enabled_adapters(
    cfg: RikaConfig,
    smoke: bool,
) -> dict[str, tuple[AdapterHealth | None, str | None]]:
    tasks = [
        _probe_single_adapter(
            name=name,
            profile=profile,
            default_cooldown_sec=cfg.room.default_cooldown_sec,
            smoke=smoke,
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


@app.command()
def init() -> None:
    """Initialize `.rika/` blackboard, config, `.gitignore`, and SQLite state."""
    try:
        rika_dir = init_blackboard(Path.cwd())
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Failed to initialize Rika room: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Initialized Rika room at {rika_dir}")


@app.command()
def doctor(
    smoke: bool = typer.Option(
        False,
        "--smoke",
        help="Run a minimal read-only prompt check against found enabled adapters.",
    ),
) -> None:
    """Verify git and configured agent CLI binaries without mutating room state."""
    rika_dir = Path.cwd() / ".rika"
    try:
        cfg = _load_optional_config(rika_dir)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Failed to load configuration: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    git_ok, git_detail = _check_git_version()
    typer.echo(f"git: {'OK' if git_ok else 'MISSING/ERROR'} - {git_detail}")

    probe_results = asyncio.run(_probe_enabled_adapters(cfg, smoke=smoke))

    any_smoke_failed = False
    typer.echo("agents:")
    for name, profile in cfg.agents.items():
        if not profile.enabled:
            typer.echo(f"  {name}: DISABLED (adapter={profile.adapter})")
            continue

        health, probe_error = probe_results[name]
        if probe_error is not None:
            typer.echo(f"  {name}: ERROR - {probe_error}")
            if smoke:
                any_smoke_failed = True
            continue

        assert health is not None
        if not health.found:
            typer.echo(f"  {name}: MISSING - {health.detail}")
            continue

        version_str = health.version or "unknown"
        auth_str = _format_auth_state(health.authenticated)
        detail_suffix = f" ({health.detail})" if health.detail else ""
        typer.echo(
            f"  {name}: FOUND path={health.binary_path} version={version_str} {auth_str}{detail_suffix}"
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
    """Display room phase, latest round, active worktrees, and agent health."""
    rika_dir = Path.cwd() / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        typer.echo(
            "Rika room is not initialized (missing .rika/state.sqlite). Run 'rika init' first.",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        cfg = _load_optional_config(rika_dir)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Failed to load configuration: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)

    try:
        room = db.get_room()
    except KeyError as exc:
        typer.echo(f"Room state error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    health_rows = db.list_agent_health()
    known_agents = set(cfg.agents.keys()) | {row["agent_name"] for row in health_rows}

    if clear_cooldown is not None:
        if clear_cooldown != "all" and clear_cooldown not in known_agents:
            known_list = ", ".join(sorted(known_agents)) if known_agents else "none"
            typer.echo(
                f"Unknown agent '{clear_cooldown}'. Valid targets: all, {known_list}",
                err=True,
            )
            raise typer.Exit(code=1)

        try:
            lease_token = db.acquire_lease(
                "status",
                os.getpid(),
                get_process_create_time(os.getpid()),
                ttl_sec=30,
            )
        except LeaseError as exc:
            typer.echo(
                f"Cannot clear cooldown while another command holds the room lease: {exc}",
                err=True,
            )
            raise typer.Exit(code=1) from exc

        try:
            cleared_count = db.clear_cooldown(clear_cooldown, lease_token=lease_token)
        except LeaseError as exc:
            typer.echo(f"Failed to clear cooldown: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            try:
                db.release_lease(lease_token)
            except LeaseError:
                pass

        typer.echo(
            f"Cleared cooldown for '{clear_cooldown}' ({cleared_count} record(s) updated)."
        )
        health_rows = db.list_agent_health()

    latest_round = db.get_latest_round()
    worktrees = db.list_worktrees()
    non_cleaned_worktrees = [wt for wt in worktrees if wt["status"] != "CLEANED"]

    typer.echo(
        f"Room: phase={room['phase']} status={room['status']} "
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

    health_by_name = {row["agent_name"]: row for row in health_rows}
    ordered_agents = list(cfg.agents.keys()) + [
        row["agent_name"]
        for row in health_rows
        if row["agent_name"] not in cfg.agents
    ]

    typer.echo("Agents:")
    for name in ordered_agents:
        row = health_by_name.get(name)
        agent_status = row["status"] if row is not None else "READY"
        session = db.get_active_session(name)
        turns = session["turn_count"] if session is not None else 0
        parts = [f"  {name}: {agent_status}", f"turns={turns}"]
        profile = cfg.agents.get(name)
        if profile is not None and not profile.enabled:
            parts.append("(disabled)")
        if row is not None and row.get("cooldown_until"):
            parts.append(f"cooldown_until={row['cooldown_until']}")
        if row is not None and row.get("last_error"):
            parts.append(f"last_error={row['last_error']}")
        typer.echo(" ".join(parts))


_HANDLED_CLI_ERRORS = (
    OrchestrationError,
    BakeoffError,
    UiServerError,
    CleanlinessError,
    LockError,
    LeaseError,
    PhaseTransitionError,
    OSError,
    ValueError,
    tomllib.TOMLDecodeError,
    KeyError,
)


def _run_cli_action[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except _HANDLED_CLI_ERRORS as exc:
        typer.echo(f"Error: {exc}", err=True)
        exit_code = (
            exc.exit_code
            if isinstance(exc, (OrchestrationError, BakeoffError))
            else 1
        )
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
    summary = _run_cli_action(
        lambda: run_council(Path.cwd(), task=task, allow_partial=allow_partial)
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
    summary = _run_cli_action(
        lambda: run_critique(Path.cwd(), fresh=fresh, allow_partial=allow_partial)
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
    summary = _run_cli_action(lambda: run_retry(Path.cwd(), force=force))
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
        typer.Option("--edit", help="Open $EDITOR to author or edit the decision."),
    ] = False,
) -> None:
    """Lock a canonical decision into SQLite and regenerate `.rika/DECISIONS.md`."""
    result = _run_cli_action(
        lambda: run_lock(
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
    summary = _run_cli_action(
        lambda: run_bakeoff(Path.cwd(), spec=spec, allow_dirty=allow_dirty)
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
    summary = _run_cli_action(lambda: run_clean(Path.cwd(), clean_all=all_items))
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
    _run_cli_action(
        lambda: serve_ui(Path.cwd(), port=port, on_ready=_echo_ui_ready)
    )
