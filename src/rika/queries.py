"""Shared Layer 1 read-only query engine, symlink containment, and secret redaction."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from rika.blackboard import (
    collect_round_manifest_entries,
    project_decisions_md,
    redact_secrets,
)
from rika.config import AGENT_NAME_RE, AgentProfileConfig, RikaConfig, get_supported_efforts, load_config
from rika.db import ReadOnlyDatabase, _is_process_alive
from rika.fs_safety import (
    SymlinkEscapeError,
    assert_contained_dir,
    assert_contained_file,
    is_link_or_junction,
    is_within,
    norm_path,
    same_real,
)

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_READ_BYTES = 10_485_760
DEFAULT_SLICE_CHARS = 50_000
MAX_SLICE_CHARS = 100_000

_ARTIFACT_FILE_RE = re.compile(r"^r(\d+)_([A-Za-z0-9_-]+)\.md$")
_SWARM_DIFF_PATH_RE = re.compile(
    r"^\.rika/artifacts/swarm_[A-Za-z0-9_-]+_t[0-9]+_a[0-9]+\.diff$"
)
_SWARM_UNREDACTED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "room_id",
        "run_id",
        "task_id",
        "task_key",
        "base_branch",
        "base_commit",
        "integration_branch",
        "integration_worktree",
        "worktree_path",
        "start_commit",
        "merged_commit",
        "last_diff_path",
        "diff_path",
        "allowed_paths",
        "allowed_paths_json",
        "depends_on",
        "depends_on_json",
        "status",
        "outcome",
        "command",
        "tier1_status",
        "tier2_verdict",
        "orchestrator_agent",
        "verifier_agent",
        "preferred_agent",
        "assigned_agent",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "applied_at",
        "promoted_at",
        "cleaned_at",
    }
)
_UNINIT_MSG = "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."


class QueryError(RuntimeError):
    """Base error for Layer 1 read-only query failures."""


class RoomNotInitializedError(QueryError):
    """Raised when `.rika/` or `.rika/state.sqlite` is missing."""


class RepoScopeError(QueryError):
    """Raised when repository path resolution fails or escapes `--repo` pin."""


class InvalidQueryParamError(QueryError):
    """Raised when query parameters or file size bounds are invalid."""


class ArtifactNotFoundError(QueryError):
    """Raised when a requested round delta, artifact, or worktree diff does not exist."""


class ForbiddenPathError(QueryError, SymlinkEscapeError):
    """Raised when a symlink escape or unsafe identifier is encountered."""


_is_link_or_junction = is_link_or_junction
_norm_path = norm_path
_is_within = is_within
_same_real = same_real


def assert_contained_rika_dir(repo_root: Path) -> tuple[Path, Path]:
    """Validate `.rika` is a non-symlink directory contained within `repo_root`."""
    repo_root = Path(repo_root)
    real_repo = Path(os.path.realpath(repo_root))
    rika_dir = repo_root / ".rika"
    real_rika = assert_contained_dir(
        rika_dir,
        real_repo,
        missing_is_ok=False,
        missing_exc=RoomNotInitializedError,
        missing_msg=_UNINIT_MSG,
        error_cls=ForbiddenPathError,
    )
    assert real_rika is not None
    return rika_dir, real_rika


def assert_contained_regular_file(
    path: Path,
    real_anchor: Path,
    *,
    missing_is_ok: bool = False,
    missing_exc: type[QueryError] = RoomNotInitializedError,
) -> Path | None:
    """Validate `path` is a non-symlink regular file contained within `real_anchor`."""
    missing_msg = _UNINIT_MSG if missing_exc is RoomNotInitializedError else None
    return assert_contained_file(
        path,
        real_anchor,
        missing_is_ok=missing_is_ok,
        missing_exc=missing_exc,
        missing_msg=missing_msg,
        error_cls=ForbiddenPathError,
    )


_assert_contained_rika_dir = assert_contained_rika_dir
_assert_contained_regular_file = assert_contained_regular_file


def _assert_contained_artifacts_dir(
    rika_dir: Path,
    real_rika: Path,
) -> tuple[Path, Path] | None:
    if _is_link_or_junction(real_rika):
        raise ForbiddenPathError(f"Symlinked .rika directory is forbidden: {real_rika}")
    artifacts_dir = rika_dir / "artifacts"
    real_artifacts = assert_contained_dir(
        artifacts_dir,
        real_rika,
        missing_is_ok=True,
        error_cls=ForbiddenPathError,
    )
    if real_artifacts is None:
        return None
    return artifacts_dir, real_artifacts


def resolve_repo_root(
    repo_path: str | None = None,
    *,
    pinned_repo: Path | None = None,
) -> Path:
    """Resolve and validate the target Rika repository root (pinned or `.git`-bounded walk-up)."""
    if pinned_repo is not None:
        try:
            raw_pin = Path(os.path.expanduser(str(pinned_repo)))
            if not raw_pin.is_dir():
                raise RepoScopeError(f"Pinned repository path is not a directory: {pinned_repo}")
            pinned_real = Path(os.path.realpath(raw_pin))
            if not pinned_real.is_dir():
                raise RepoScopeError(f"Pinned repository path is not a directory: {pinned_repo}")
        except (ValueError, OSError) as exc:
            raise RepoScopeError(f"Invalid pinned repository path '{pinned_repo}': {exc}") from exc

        if repo_path is not None and repo_path != "":
            try:
                raw_cand = Path(os.path.expanduser(repo_path))
                candidate = Path(os.path.realpath(raw_cand))
                is_dir = candidate.is_dir()
            except (ValueError, OSError) as exc:
                raise RepoScopeError(f"Invalid repository path '{repo_path}': {exc}") from exc
            if not is_dir:
                raise RepoScopeError(f"Repository path is not an existing directory: {repo_path}")
            if not _is_within(candidate, pinned_real):
                raise RepoScopeError(
                    f"Repository path '{candidate}' is outside pinned repository '{pinned_real}'."
                )

        _, real_rika = _assert_contained_rika_dir(pinned_real)
        _assert_contained_regular_file(
            pinned_real / ".rika" / "state.sqlite",
            real_rika,
            missing_is_ok=False,
            missing_exc=RoomNotInitializedError,
        )
        return pinned_real

    try:
        if repo_path is not None and repo_path != "":
            raw_start = Path(os.path.expanduser(repo_path))
        else:
            raw_start = Path.cwd()
        start = Path(os.path.realpath(raw_start))
        if not start.is_dir():
            raise RepoScopeError(f"Repository path is not an existing directory: {raw_start}")
    except (ValueError, OSError) as exc:
        raise RepoScopeError(f"Invalid repository path '{repo_path}': {exc}") from exc

    for candidate in (start, *start.parents):
        rika_candidate = candidate / ".rika"
        sqlite_candidate = rika_candidate / "state.sqlite"
        git_candidate = candidate / ".git"
        try:
            has_rika_symlink = _is_link_or_junction(rika_candidate)
            has_sqlite = sqlite_candidate.exists() or _is_link_or_junction(sqlite_candidate)
        except OSError as exc:
            raise RepoScopeError(f"Cannot inspect path '{candidate}': {exc}") from exc

        if has_rika_symlink or has_sqlite:
            _, real_rika = _assert_contained_rika_dir(candidate)
            _assert_contained_regular_file(
                sqlite_candidate,
                real_rika,
                missing_is_ok=False,
                missing_exc=RoomNotInitializedError,
            )
            return Path(os.path.realpath(candidate))

        try:
            has_git = git_candidate.exists() or _is_link_or_junction(git_candidate)
        except OSError as exc:
            raise RepoScopeError(f"Cannot inspect path '{candidate}': {exc}") from exc

        if has_git:
            raise RoomNotInitializedError(
                f"Rika domain is not initialized inside git repository '{candidate}' "
                "(missing .rika/state.sqlite). Run 'rika init' first."
            )

    raise RoomNotInitializedError(
        f"Rika domain is not initialized at or above '{start}' (missing .rika/state.sqlite). "
        "Run 'rika init' first."
    )


def load_optional_config(
    rika_dir: Path,
    *,
    real_rika: Path | None = None,
) -> RikaConfig:
    """Load `.rika/config.toml` with symlink containment, or return defaults if absent."""
    rika_dir = Path(rika_dir)
    if _is_link_or_junction(rika_dir):
        raise ForbiddenPathError(f"Symlinked .rika directory is forbidden: {rika_dir}")

    if real_rika is None:
        if not rika_dir.exists():
            return RikaConfig()
        if not rika_dir.is_dir():
            raise ForbiddenPathError(f".rika must be a directory: {rika_dir}")
        parent_real = _norm_path(rika_dir.parent)
        anchor_real = Path(os.path.realpath(rika_dir))
        if _same_real(anchor_real, parent_real) or not _is_within(anchor_real, parent_real):
            raise ForbiddenPathError(f".rika escapes parent directory: {rika_dir}")
    else:
        real_rika = Path(real_rika)
        if _is_link_or_junction(real_rika):
            raise ForbiddenPathError(f"Symlinked .rika directory is forbidden: {real_rika}")
        anchor_real = real_rika

    config_real = _assert_contained_regular_file(
        rika_dir / "config.toml",
        anchor_real,
        missing_is_ok=True,
        missing_exc=ArtifactNotFoundError,
    )
    if config_real is None:
        return RikaConfig()
    return load_config(rika_dir)


def read_contained_text(
    path: Path,
    real_anchor: Path,
    *,
    missing_is_ok: bool = False,
    max_bytes: int = MAX_READ_BYTES,
    redact: bool = True,
) -> str:
    """Read UTF-8 text from a symlink-free contained file with size guard and optional redaction."""
    real_path = _assert_contained_regular_file(
        Path(path),
        Path(real_anchor),
        missing_is_ok=missing_is_ok,
        missing_exc=ArtifactNotFoundError,
    )
    if real_path is None:
        return ""
    file_size = real_path.stat().st_size
    if file_size > max_bytes:
        raise InvalidQueryParamError(
            f"File '{path.name}' exceeds max readable size ({file_size} > {max_bytes} bytes)."
        )
    text = real_path.read_text(encoding="utf-8", errors="replace")
    return redact_secrets(text) if redact else text


def _validate_safe_identifier(value: str, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or SAFE_ID_RE.fullmatch(value) is None
        or ".." in value
    ):
        raise ForbiddenPathError(f"Unsafe {label} identifier: {value!r}")
    return value


def resolve_worktree_diff_path(
    repo_root: Path,
    run_id: str,
    agent_name: str,
) -> tuple[str, Path]:
    """Validate identifiers and `.rika/artifacts` containment, returning `(posix_rel, abs_path)`."""
    safe_run_id = _validate_safe_identifier(run_id, "run_id")
    safe_agent = _validate_safe_identifier(agent_name, "agent_name")

    repo_root = Path(repo_root)
    rika_dir, real_rika = _assert_contained_rika_dir(repo_root)

    artifacts_dir = rika_dir / "artifacts"
    if _is_link_or_junction(artifacts_dir):
        raise ForbiddenPathError(f"Symlinked artifacts directory is forbidden: {artifacts_dir}")
    if artifacts_dir.exists() and not artifacts_dir.is_dir():
        raise ForbiddenPathError(f".rika/artifacts must be a directory: {artifacts_dir}")
    real_artifacts = Path(os.path.realpath(artifacts_dir))
    if _same_real(real_artifacts, real_rika) or not _is_within(real_artifacts, real_rika):
        raise ForbiddenPathError(f".rika/artifacts escapes .rika/: {artifacts_dir}")

    filename = f"bakeoff_{safe_run_id}_{safe_agent}.diff"
    diff_abs = repo_root / ".rika" / "artifacts" / filename
    if _is_link_or_junction(diff_abs):
        raise ForbiddenPathError(f"Symlinked diff file is forbidden: {diff_abs}")
    real_diff = Path(os.path.realpath(diff_abs))
    if _same_real(real_diff, real_artifacts) or not _is_within(real_diff, real_artifacts):
        raise ForbiddenPathError(f"Worktree diff escapes .rika/artifacts/: {diff_abs}")
    if real_diff.exists() and not real_diff.is_file():
        raise ForbiddenPathError(f"Worktree diff target is not a regular file: {diff_abs}")

    return f".rika/artifacts/{filename}", diff_abs


def _validate_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidQueryParamError(f"Parameter '{name}' must be an integer >= 1.")
    return value


def _validate_slice_params(offset: int, max_chars: int | None) -> tuple[int, int | None]:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise InvalidQueryParamError("Parameter 'offset' must be an integer >= 0.")
    if max_chars is not None:
        if (
            isinstance(max_chars, bool)
            or not isinstance(max_chars, int)
            or max_chars < 1
            or max_chars > MAX_SLICE_CHARS
        ):
            raise InvalidQueryParamError(
                f"Parameter 'max_chars' must be an integer between 1 and {MAX_SLICE_CHARS} (or None)."
            )
    return offset, max_chars


def _slice_text(text: str, *, offset: int, max_chars: int | None) -> tuple[str, int, bool, int | None]:
    total_chars = len(text)
    if offset >= total_chars:
        return "", total_chars, False, None
    if max_chars is None:
        return text[offset:], total_chars, False, None
    end = min(offset + max_chars, total_chars)
    truncated = end < total_chars
    return text[offset:end], total_chars, truncated, (end if truncated else None)


def _format_round_delta(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "round_no": int(row["round_no"]),
        "attempt_no": int(row["attempt_no"]),
        "seq": int(row["seq"]),
        "delta_path": str(row["delta_path"]),
        "content_md": str(row["content_md"]),
        "created_at": str(row["created_at"]),
    }


def _prepare_db_access(repo_root: Path) -> tuple[Path, Path, Path, Path]:
    repo_root = Path(repo_root)
    rika_dir, real_rika = _assert_contained_rika_dir(repo_root)
    db_path = _assert_contained_regular_file(
        rika_dir / "state.sqlite",
        real_rika,
        missing_is_ok=False,
        missing_exc=RoomNotInitializedError,
    )
    if db_path is None:
        raise RoomNotInitializedError(_UNINIT_MSG)
    return repo_root, rika_dir, real_rika, db_path


def prepare_domain_config(
    repo_root: Path,
) -> tuple[Path, Path, Path, Path, RikaConfig]:
    """Validate `.rika/` and `state.sqlite` containment and load optional `config.toml`."""
    resolved_repo_root, rika_dir, real_rika, db_path = _prepare_db_access(repo_root)
    cfg = load_optional_config(rika_dir, real_rika=real_rika)
    return resolved_repo_root, rika_dir, real_rika, db_path, cfg


def _prepare_room_access(
    repo_root: Path,
) -> tuple[Path, Path, Path, Path, RikaConfig, tuple[Path, Path] | None]:
    repo_root, rika_dir, real_rika, db_path, cfg = prepare_domain_config(repo_root)
    artifacts_info = _assert_contained_artifacts_dir(rika_dir, real_rika)
    return repo_root, rika_dir, real_rika, db_path, cfg, artifacts_info


def _read_hot_docs(rika_dir: Path, real_rika: Path) -> tuple[str, str]:
    brief_md = read_contained_text(
        rika_dir / "BRIEF.md",
        real_rika,
        missing_is_ok=True,
        redact=True,
    )
    manifest_md = read_contained_text(
        rika_dir / "MANIFEST.md",
        real_rika,
        missing_is_ok=True,
        redact=True,
    )
    return brief_md, manifest_md


def _project_agent_summary(
    name: str,
    profile: AgentProfileConfig | None,
    row: dict[str, Any] | None,
    session: dict[str, Any] | None,
) -> dict[str, Any]:
    """Project an agent's runtime health, turns, and config provenance in memory."""
    turns = int(session["turn_count"]) if session is not None else 0
    if session is not None and profile is not None:
        sess_model = str(session.get("model") or "").strip()
        sess_effort = str(session.get("effort") or "").strip().lower()
        if (sess_model, sess_effort) != (profile.model, profile.effort):
            turns = 0

    raw_reported = row.get("reported_model") if row is not None else None
    reported_model: str | None = None
    if isinstance(raw_reported, str):
        cleaned_reported = redact_secrets(raw_reported.strip()).strip()
        if cleaned_reported:
            reported_model = cleaned_reported
    if reported_model is not None and profile is not None and row is not None:
        reported_for_model = row.get("reported_for_model")
        reported_for_effort = row.get("reported_for_effort")
        if (
            reported_for_model is not None
            and str(reported_for_model).strip() != profile.model
        ) or (
            reported_for_effort is not None
            and str(reported_for_effort).strip().lower() != profile.effort
        ):
            reported_model = None

    raw_last_error = row.get("last_error") if row is not None else None
    last_error = redact_secrets(str(raw_last_error)) if raw_last_error is not None else None
    return {
        "name": name,
        "adapter": profile.adapter if profile is not None else name,
        "enabled": bool(profile.enabled) if profile is not None else False,
        "status": str(row["status"]) if row is not None else "READY",
        "turns": turns,
        "cooldown_until": row.get("cooldown_until") if row is not None else None,
        "last_error": last_error,
        "configured_model": profile.model if profile is not None and profile.model else None,
        "configured_effort": profile.effort if profile is not None and profile.effort else None,
        "reported_model": reported_model,
        "configurable": profile is not None,
        "effort_options": list(
            get_supported_efforts(profile.adapter if profile is not None else "")
        ),
    }


def _build_summary_components(
    repo_root: Path,
    cfg: RikaConfig,
    ro_db: ReadOnlyDatabase,
    *,
    artifacts_info: tuple[Path, Path] | None,
) -> dict[str, Any]:
    room = ro_db.get_room()

    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    min_quorum = int(cfg.room.min_quorum)
    effective_quorum = min(min_quorum, len(enabled_agents)) if enabled_agents else 0

    health_rows = ro_db.list_agent_health()
    health_by_name = {row["agent_name"]: row for row in health_rows}
    ordered_agents = list(cfg.agents.keys()) + [
        row["agent_name"]
        for row in health_rows
        if row["agent_name"] not in cfg.agents
    ]

    agents = [
        _project_agent_summary(
            name,
            cfg.agents.get(name),
            health_by_name.get(name),
            ro_db.get_active_session(name),
        )
        for name in ordered_agents
    ]

    worktrees: list[dict[str, Any]] = []
    real_artifacts = artifacts_info[1] if artifacts_info is not None else None
    for wt in ro_db.list_worktrees():
        wt_dict = dict(wt)
        diff_path: str | None = None
        has_diff = False
        if wt_dict.get("status") != "CLEANED" and real_artifacts is not None:
            try:
                rel_diff, abs_diff = resolve_worktree_diff_path(
                    repo_root,
                    str(wt_dict.get("run_id") or ""),
                    str(wt_dict.get("agent_name") or ""),
                )
                real_diff = _assert_contained_regular_file(
                    abs_diff,
                    real_artifacts,
                    missing_is_ok=True,
                    missing_exc=ArtifactNotFoundError,
                )
            except ForbiddenPathError:
                rel_diff = None
                real_diff = None
            if real_diff is not None and rel_diff is not None:
                diff_path = rel_diff
                has_diff = True
        wt_dict["diff_path"] = diff_path
        wt_dict["has_diff"] = has_diff
        worktrees.append(wt_dict)

    return {
        "room": room,
        "quorum": {
            "min_quorum": min_quorum,
            "effective_quorum": effective_quorum,
        },
        "agents": agents,
        "worktrees": worktrees,
    }


def read_room_summary(repo_root: Path) -> dict[str, Any]:
    """Read compact room status, quorum, agent health, and active worktrees in one snapshot."""
    repo_root, _, _, db_path, cfg, artifacts_info = _prepare_room_access(repo_root)
    resolved_root_str = str(Path(os.path.realpath(repo_root)))

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        summary = _build_summary_components(repo_root, cfg, ro_db, artifacts_info=artifacts_info)
        decision_count = ro_db.count_decisions()
        latest_round = ro_db.get_latest_round()

    active_worktrees = [wt for wt in summary["worktrees"] if wt.get("status") != "CLEANED"]
    return {
        "repo_root": resolved_root_str,
        "room": summary["room"],
        "quorum": summary["quorum"],
        "decision_count": decision_count,
        "latest_round": latest_round,
        "agents": summary["agents"],
        "active_worktrees": active_worktrees,
    }


def read_hot_context(repo_root: Path) -> dict[str, Any]:
    """Read room summary plus brief, canonical SQLite decisions, manifest, and latest delta."""
    repo_root, rika_dir, real_rika, db_path, cfg, artifacts_info = _prepare_room_access(repo_root)
    resolved_root_str = str(Path(os.path.realpath(repo_root)))
    brief_md, manifest_md = _read_hot_docs(rika_dir, real_rika)

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        summary = _build_summary_components(repo_root, cfg, ro_db, artifacts_info=artifacts_info)
        decision_count = ro_db.count_decisions()
        latest_round = ro_db.get_latest_round()
        decisions = ro_db.list_decisions()
        latest_delta_row = ro_db.get_latest_round_delta()

    decisions_md = project_decisions_md(decisions, cfg.budgets.decisions_max_chars)
    latest_delta = _format_round_delta(latest_delta_row) if latest_delta_row is not None else None
    active_worktrees = [wt for wt in summary["worktrees"] if wt.get("status") != "CLEANED"]

    return {
        "repo_root": resolved_root_str,
        "room": summary["room"],
        "quorum": summary["quorum"],
        "decision_count": decision_count,
        "latest_round": latest_round,
        "agents": summary["agents"],
        "active_worktrees": active_worktrees,
        "brief_md": brief_md,
        "decisions_md": decisions_md,
        "manifest_md": manifest_md,
        "latest_delta": latest_delta,
    }


def _collect_room_state_in_snapshot(
    *,
    repo_root: Path,
    rika_dir: Path,
    cfg: RikaConfig,
    artifacts_info: tuple[Path, Path] | None,
    ro_db: ReadOnlyDatabase,
    brief_md: str,
    manifest_md: str,
) -> dict[str, Any]:
    """Collect the `12`-key room state payload using an already-open `ro_db` snapshot."""
    summary = _build_summary_components(repo_root, cfg, ro_db, artifacts_info=artifacts_info)
    decisions = ro_db.list_decisions()
    rounds = sorted(ro_db.list_rounds(), key=lambda r: int(r["round_no"]))
    events = ro_db.list_events()
    round_agents = ro_db.list_round_agents()
    lease_active = ro_db.is_lease_active()
    total_turns_by_agent = ro_db.count_agent_total_turns()
    active_by_agent: dict[str, dict[str, Any]] = {}
    for row in ro_db.list_active_processes():
        agent_name = str(row["agent_name"])
        if agent_name in active_by_agent:
            continue
        if _is_process_alive(int(row["pid"]), row["process_create_time"]):
            active_by_agent[agent_name] = row

    for agent in summary["agents"]:
        proc_row = active_by_agent.get(agent["name"])
        agent["is_running"] = proc_row is not None
        agent["active_command"] = (
            str(proc_row["command"])
            if proc_row is not None and proc_row.get("command") is not None
            else None
        )
        agent["total_turns"] = max(
            int(agent["turns"]),
            int(total_turns_by_agent.get(agent["name"], 0)),
        )

    decisions_md = project_decisions_md(decisions, cfg.budgets.decisions_max_chars)

    registered_rounds = {int(r["round_no"]) for r in rounds}
    artifacts: list[dict[str, Any]] = []
    if artifacts_info is not None:
        artifacts_dir, real_artifacts = artifacts_info
        for rel_entry in collect_round_manifest_entries(rika_dir, max_round=sys.maxsize):
            filename = Path(rel_entry).name
            match = _ARTIFACT_FILE_RE.fullmatch(filename)
            if match is None:
                continue
            round_no = int(match.group(1))
            agent_name = match.group(2)
            if round_no < 1 or round_no not in registered_rounds:
                continue
            if agent_name.lower() == "rika" or (
                agent_name not in cfg.agents
                and (round_no, agent_name) not in round_agents
            ):
                continue
            try:
                _assert_contained_regular_file(
                    artifacts_dir / filename,
                    real_artifacts,
                    missing_is_ok=False,
                    missing_exc=ArtifactNotFoundError,
                )
            except (ForbiddenPathError, ArtifactNotFoundError):
                continue
            artifacts.append(
                {
                    "round_no": round_no,
                    "agent_name": agent_name,
                    "path": rel_entry,
                }
            )

    return {
        "room": summary["room"],
        "quorum": summary["quorum"],
        "lease_active": lease_active,
        "brief_md": brief_md,
        "decisions_md": decisions_md,
        "manifest_md": manifest_md,
        "decisions": decisions,
        "agents": summary["agents"],
        "rounds": rounds,
        "events": events,
        "artifacts": artifacts,
        "worktrees": summary["worktrees"],
    }


def collect_room_state(repo_root: Path) -> dict[str, Any]:
    """Assemble full `v0.1.0`-compatible room state payload in a single read-only snapshot."""
    repo_root, rika_dir, real_rika, db_path, cfg, artifacts_info = _prepare_room_access(repo_root)
    brief_md, manifest_md = _read_hot_docs(rika_dir, real_rika)

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        return _collect_room_state_in_snapshot(
            repo_root=repo_root,
            rika_dir=rika_dir,
            cfg=cfg,
            artifacts_info=artifacts_info,
            ro_db=ro_db,
            brief_md=brief_md,
            manifest_md=manifest_md,
        )


def read_round_delta(repo_root: Path, round_no: int) -> dict[str, Any]:
    """Read the latest compiled `round_deltas` row for `round_no`."""
    round_no = _validate_positive_int(round_no, "round_no")
    _, _, _, db_path = _prepare_db_access(repo_root)

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        row = ro_db.get_round_delta(round_no)
    if row is None:
        raise ArtifactNotFoundError(f"Round delta not found for round {round_no}.")
    return _format_round_delta(row)


def read_registered_artifact(
    repo_root: Path,
    round_no: int,
    agent_name: str,
    *,
    offset: int = 0,
    max_chars: int | None = DEFAULT_SLICE_CHARS,
) -> dict[str, Any]:
    """Read a redacted, symlink-contained registered cold artifact slice."""
    round_no = _validate_positive_int(round_no, "round_no")
    if (
        not isinstance(agent_name, str)
        or not agent_name
        or AGENT_NAME_RE.fullmatch(agent_name) is None
    ):
        raise InvalidQueryParamError(
            "Parameter 'agent_name' must match ^[A-Za-z0-9_-]+$."
        )
    offset, max_chars = _validate_slice_params(offset, max_chars)

    filename = f"r{round_no}_{agent_name}.md"
    if _ARTIFACT_FILE_RE.fullmatch(filename) is None:
        raise InvalidQueryParamError(f"Invalid artifact identifier: {filename}")

    _, _, _, db_path, cfg, artifacts_info = _prepare_room_access(repo_root)

    if agent_name.lower() == "rika":
        raise ArtifactNotFoundError("System author 'rika' has no registered agent artifact.")

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        if ro_db.get_round(round_no) is None:
            raise ArtifactNotFoundError(f"Round {round_no} is not registered.")
        is_registered = (agent_name in cfg.agents) or ro_db.has_round_agent(round_no, agent_name)
    if not is_registered:
        raise ArtifactNotFoundError(
            f"Artifact for round {round_no} and agent '{agent_name}' is not registered."
        )

    if artifacts_info is None:
        raise ArtifactNotFoundError(f"Artifact not found: .rika/artifacts/{filename}")

    artifacts_dir, real_artifacts = artifacts_info
    text = read_contained_text(
        artifacts_dir / filename,
        real_artifacts,
        missing_is_ok=False,
        max_bytes=MAX_READ_BYTES,
        redact=True,
    )
    sliced, total_chars, truncated, next_offset = _slice_text(
        text, offset=offset, max_chars=max_chars
    )
    return {
        "round_no": round_no,
        "agent_name": agent_name,
        "path": f".rika/artifacts/{filename}",
        "content": sliced,
        "offset": offset,
        "total_chars": total_chars,
        "truncated": truncated,
        "next_offset": next_offset,
    }


def read_worktree_diff(
    repo_root: Path,
    worktree_id: int,
    *,
    offset: int = 0,
    max_chars: int | None = DEFAULT_SLICE_CHARS,
) -> dict[str, Any]:
    """Read a redacted, symlink-contained active bake-off worktree `.diff` slice."""
    worktree_id = _validate_positive_int(worktree_id, "worktree_id")
    offset, max_chars = _validate_slice_params(offset, max_chars)

    repo_root, rika_dir, real_rika, db_path = _prepare_db_access(repo_root)
    artifacts_info = _assert_contained_artifacts_dir(rika_dir, real_rika)

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        wt = ro_db.get_worktree(worktree_id)
    if wt is None or wt.get("status") == "CLEANED":
        raise ArtifactNotFoundError(f"Worktree diff not found for worktree_id={worktree_id}.")

    run_id = str(wt.get("run_id") or "")
    agent_name = str(wt.get("agent_name") or "")
    rel_diff, abs_diff = resolve_worktree_diff_path(repo_root, run_id, agent_name)

    if artifacts_info is None:
        raise ArtifactNotFoundError(f"Worktree diff not found: {rel_diff}")

    _, real_artifacts = artifacts_info
    text = read_contained_text(
        abs_diff,
        real_artifacts,
        missing_is_ok=False,
        max_bytes=MAX_READ_BYTES,
        redact=True,
    )
    sliced, total_chars, truncated, next_offset = _slice_text(
        text, offset=offset, max_chars=max_chars
    )
    return {
        "worktree_id": int(wt["id"]),
        "run_id": run_id,
        "agent_name": agent_name,
        "status": str(wt["status"]),
        "branch_name": str(wt["branch_name"]),
        "check_exit_code": wt.get("check_exit_code"),
        "check_summary": wt.get("check_summary"),
        "path": rel_diff,
        "content": sliced,
        "offset": offset,
        "total_chars": total_chars,
        "truncated": truncated,
        "next_offset": next_offset,
    }


def _redact_swarm_value(value: Any, *, key: str | None = None) -> Any:
    if key is not None and key in _SWARM_UNREDACTED_KEYS:
        return value
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_swarm_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_swarm_value(v, key=str(k)) for k, v in value.items()}
    return value


def _read_swarm_state_in_snapshot(
    ro_db: ReadOnlyDatabase,
    *,
    board_md: str,
) -> dict[str, Any]:
    """Read the `5`-key swarm state payload using an already-open `ro_db` snapshot."""
    run = ro_db.get_latest_swarm_run()
    if run is None:
        tasks: list[dict[str, Any]] = []
        controls: list[dict[str, Any]] = []
        attempts: list[dict[str, Any]] = []
    else:
        run_id = str(run["id"])
        tasks = ro_db.list_swarm_tasks(run_id)
        controls = ro_db.list_swarm_controls(run_id)
        attempts = ro_db.list_swarm_task_attempts(run_id)

    return {
        "run": _redact_swarm_value(run) if run is not None else None,
        "tasks": [_redact_swarm_value(task) for task in tasks],
        "controls": [_redact_swarm_value(ctrl) for ctrl in controls],
        "attempts": [_redact_swarm_value(att) for att in attempts],
        "board_md": board_md,
    }


def read_swarm_state(repo_root: Path) -> dict[str, Any]:
    """Read the latest swarm run, tasks, controls, attempts, and board in one snapshot."""
    _, rika_dir, real_rika, db_path = _prepare_db_access(repo_root)
    board_md = read_contained_text(
        rika_dir / "SWARM_BOARD.md",
        real_rika,
        missing_is_ok=True,
        redact=True,
    )

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        return _read_swarm_state_in_snapshot(ro_db, board_md=board_md)


def read_swarm_config(repo_root: Path) -> dict[str, Any]:
    """Read swarm configuration and `bakeoff.test_parallel` without writing to SQLite."""
    _, _, _, _, cfg = prepare_domain_config(repo_root)
    return {
        **cfg.swarm.model_dump(),
        "test_parallel": bool(cfg.bakeoff.test_parallel),
    }


def read_memory_state(repo_root: Path) -> dict[str, Any]:
    """Read empirical domain memories and memory configuration for `repo_root`."""
    _, rika_dir, real_rika, db_path = _prepare_db_access(repo_root)
    cfg = load_optional_config(rika_dir, real_rika=real_rika)
    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        entries = ro_db.list_domain_memories()
    redacted_entries = [_redact_swarm_value(entry) for entry in entries]
    return {
        "entries": redacted_entries,
        "count": len(redacted_entries),
        "enabled": bool(cfg.memory.enabled),
    }


def _read_consistent_ui_bundle(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read room and swarm states together inside a single read-only SQLite snapshot."""
    repo_root, rika_dir, real_rika, db_path, cfg, artifacts_info = _prepare_room_access(repo_root)
    brief_md, manifest_md = _read_hot_docs(rika_dir, real_rika)
    board_md = read_contained_text(
        rika_dir / "SWARM_BOARD.md",
        real_rika,
        missing_is_ok=True,
        redact=True,
    )
    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        room_state = _collect_room_state_in_snapshot(
            repo_root=repo_root,
            rika_dir=rika_dir,
            cfg=cfg,
            artifacts_info=artifacts_info,
            ro_db=ro_db,
            brief_md=brief_md,
            manifest_md=manifest_md,
        )
        swarm_state = _read_swarm_state_in_snapshot(ro_db, board_md=board_md)
    return room_state, swarm_state


def read_swarm_task_diff(
    repo_root: Path,
    task_id: int,
    *,
    offset: int = 0,
    max_chars: int | None = DEFAULT_SLICE_CHARS,
) -> dict[str, Any]:
    """Read a redacted, symlink-contained `.diff` slice for a swarm task."""
    task_id = _validate_positive_int(task_id, "task_id")
    offset, max_chars = _validate_slice_params(offset, max_chars)

    _, rika_dir, real_rika, db_path = _prepare_db_access(repo_root)
    artifacts_info = _assert_contained_artifacts_dir(rika_dir, real_rika)

    with ReadOnlyDatabase(db_path).snapshot() as ro_db:
        task = ro_db.get_swarm_task(task_id)
        if task is None:
            raise ArtifactNotFoundError(f"Swarm task {task_id} not found.")
        raw_diff_path = task.get("last_diff_path")
        if not isinstance(raw_diff_path, str) or not raw_diff_path.strip():
            attempts = ro_db.list_swarm_task_attempts(
                str(task["run_id"]), task_id=task_id
            )
            raw_diff_path = None
            for att in reversed(attempts):
                cand = att.get("diff_path")
                if isinstance(cand, str) and cand.strip():
                    raw_diff_path = cand
                    break

    if not isinstance(raw_diff_path, str) or not raw_diff_path.strip():
        raise ArtifactNotFoundError(
            f"Swarm task diff not found for task_id={task_id}."
        )

    if (
        "\\" in raw_diff_path
        or ".." in raw_diff_path
        or _SWARM_DIFF_PATH_RE.fullmatch(raw_diff_path) is None
    ):
        raise ForbiddenPathError(f"Unsafe swarm diff path: {raw_diff_path!r}")

    if artifacts_info is None:
        raise ArtifactNotFoundError(f"Swarm task diff not found: {raw_diff_path}")

    artifacts_dir, real_artifacts = artifacts_info
    filename = raw_diff_path.rsplit("/", 1)[-1]
    text = read_contained_text(
        artifacts_dir / filename,
        real_artifacts,
        missing_is_ok=False,
        max_bytes=MAX_READ_BYTES,
        redact=True,
    )
    sliced, total_chars, truncated, next_offset = _slice_text(
        text, offset=offset, max_chars=max_chars
    )
    return {
        "task_id": task_id,
        "path": raw_diff_path,
        "offset": offset,
        "total_chars": total_chars,
        "returned_chars": len(sliced),
        "truncated": truncated,
        "next_offset": next_offset,
        "content": sliced,
    }


def check_swarm_phase_compatibility(
    db: Any,
    *,
    command: str,
    error_cls: type[Exception] = QueryError,
    room_id: str = "default",
) -> None:
    """Block incompatible room commands when an active or unfinished swarm run exists."""
    with db.connect() as conn:
        if command == "swarm":
            has_rounds = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rounds'"
                ).fetchone()
                is not None
            )
            if has_rounds:
                running_round = conn.execute(
                    """
                    SELECT round_no, mode FROM rounds
                    WHERE room_id = ? AND status = 'RUNNING'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (room_id,),
                ).fetchone()
                if running_round is not None:
                    raise error_cls(
                        f"Cannot start swarm while round {running_round['round_no']} "
                        f"({running_round['mode']}) is RUNNING."
                    )

        has_swarm_runs = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'swarm_runs'"
            ).fetchone()
            is not None
        )
        if not has_swarm_runs:
            return

        active_row = conn.execute(
            """
            SELECT id, status FROM swarm_runs
            WHERE room_id = ? AND status IN ('RUNNING', 'PAUSING')
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (room_id,),
        ).fetchone()
        if active_row is not None and command in (
            "council",
            "critique",
            "retry",
            "bakeoff",
            "swarm",
        ):
            raise error_cls(
                f"Cannot run '{command}' while swarm run '{active_row['id']}' is "
                f"{active_row['status']}; pause or cancel the swarm first."
            )

        if command not in ("council", "critique", "swarm"):
            return

        cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(swarm_runs)").fetchall()
        }
        if "cleaned_at" in cols and "promoted_at" in cols:
            unfinished_row = conn.execute(
                """
                SELECT id, status FROM swarm_runs
                WHERE room_id = ?
                  AND status IN ('PAUSED', 'INTERRUPTED')
                  AND cleaned_at IS NULL
                  AND promoted_at IS NULL
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (room_id,),
            ).fetchone()
        else:
            unfinished_row = conn.execute(
                """
                SELECT id, status FROM swarm_runs
                WHERE room_id = ?
                  AND status IN ('PAUSED', 'INTERRUPTED')
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (room_id,),
            ).fetchone()
        if unfinished_row is not None:
            raise error_cls(
                f"Cannot run '{command}' while unfinished swarm run "
                f"'{unfinished_row['id']}' ({unfinished_row['status']}) exists; "
                "run 'rika swarm resume', 'promote', or 'clean' first."
            )


__all__ = [
    "AGENT_NAME_RE",
    "ArtifactNotFoundError",
    "DEFAULT_SLICE_CHARS",
    "ForbiddenPathError",
    "InvalidQueryParamError",
    "MAX_READ_BYTES",
    "MAX_SLICE_CHARS",
    "QueryError",
    "RepoScopeError",
    "RoomNotInitializedError",
    "SAFE_ID_RE",
    "assert_contained_regular_file",
    "assert_contained_rika_dir",
    "check_swarm_phase_compatibility",
    "collect_room_state",
    "load_optional_config",
    "prepare_domain_config",
    "read_contained_text",
    "read_hot_context",
    "read_memory_state",
    "read_registered_artifact",
    "read_room_summary",
    "read_round_delta",
    "read_swarm_config",
    "read_swarm_state",
    "read_swarm_task_diff",
    "read_worktree_diff",
    "resolve_repo_root",
    "resolve_worktree_diff_path",
]
