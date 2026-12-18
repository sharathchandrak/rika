"""Autonomous multi-CLI Swarm Coordinator, Two-Tier Verifier Gate, and Human Controls."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from rika import queries, worktrees
from rika.adapters import BaseAdapter, StreamEvent, TurnResult
from rika.blackboard import (
    atomic_write_text,
    get_staging_root,
    get_worktree_root,
    is_placeholder_brief,
    redact_secrets,
)
from rika.cleanliness import (
    capture_cleanliness_snapshot,
    verify_cleanliness_unchanged,
)
from rika.compiler import _truncate_unicode_safe
from rika.config import (
    MAX_CONCURRENT_PER_CLI_CAP,
    MAX_TOTAL_WORKERS_CAP,
    RikaConfig,
    save_config,
)
from rika.db import UTC_FORMAT, Database, LeaseError, ReadOnlyDatabase
from rika.fs_safety import (
    assert_contained_dir,
    assert_contained_file,
    is_link_or_junction,
)
from rika.memory import (
    compile_task_handoff_md,
    harvest_merge_memories,
    load_prompt_memory,
    sync_memory_md,
)
from rika.proc import get_process_create_time, is_process_alive, reap_process_tree
from rika.prompts import (
    build_swarm_orchestrator_prompt,
    build_swarm_verifier_prompt,
    build_swarm_worker_prompt,
)
from rika.swarm_schemas import (
    SwarmPlanTask,
    SwarmSchemaError,
    SwarmVerdictBlock,
    _validate_kahn_dag,
    extract_swarm_plan,
    extract_swarm_verdict,
    path_within_allowed_prefixes,
    paths_conflict,
    validate_allowed_paths,
    validate_swarm_plan_against_state,
)

_UNSET: Any = object()
_HEARTBEAT_INTERVAL_SEC = worktrees.DEFAULT_HEARTBEAT_INTERVAL_SEC
_LEASE_TTL_SEC = worktrees.DEFAULT_LEASE_TTL_SEC
_MAX_GOAL_CHARS = 100_000
_MAX_ORCHESTRATOR_PARSE_RETRIES = 1
_MAX_VERIFIER_PARSE_RETRIES = 1
_MAX_COOLDOWN_POLL_SLICE_SEC = 0.5
_MANUAL_OVERRIDE_HANDOFF_NOTE = "[Manually overridden to FINISHED; no automated merge diff]"

_TASK_WT_DIR_RE = re.compile(r"^t\d+_a\d+$")
_FORBIDDEN_META_SEGMENTS = frozenset({".git", ".rika"})
_FORBIDDEN_INDEX_MODES = frozenset({"120000", "160000"})
_TIER1_CAPTURE_MAX_CHARS = 65_536
_TIER1_FAILURE_PAIR_LIMIT = 50
_TIER1_SKIP_SEGMENTS = frozenset(
    {".venv", "venv", "node_modules", ".pytest_cache", "__pycache__", ".git", ".rika"}
)
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TIER1_FAILED_NODE_RE = re.compile(r"^\s*FAILED\s+(.+?)::(.+?)(?:\s+-\s+.*)?$")
_TIER1_ERROR_COLLECT_RE = re.compile(r"^\s*ERROR\s+collecting\s+(.+?)(?:\s+-\s+.*)?$")
_TIER1_TRACE_FILE_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+\d+')
_TIER1_LINE_COL_RE = re.compile(r"^\s*((?:[A-Za-z]:)?[^:\r\n]+?):\d+(?::\d+)?:")
_LEADING_PASS_SUMMARY_RE = re.compile(
    r"^(?:(?:lint_cmd|test_cmd|bootstrap_cmd):\s*PASS(?:\s*\(.*?\))?;\s*)+"
)
_EDITABLE_TASK_STATUSES = frozenset({"QUEUED", "REDO", "UNFINISHED", "INTERRUPTED"})
_ALLOWED_OVERRIDE_STATUSES = frozenset(
    {"QUEUED", "INVALID", "CANCELLED", "UNFINISHED", "FINISHED"}
)
_PREVENT_NEW_START_STATUSES = frozenset({"RUNNING", "PAUSING"})
_RECOVERABLE_RUN_STATUSES = frozenset({"RUNNING", "PAUSING", "PAUSED", "INTERRUPTED"})

_GIT_ADD_EXCLUDES: tuple[str, ...] = (
    ":(exclude).pytest_cache",
    ":(exclude,glob)**/.pytest_cache/**",
    ":(exclude)__pycache__",
    ":(exclude,glob)**/__pycache__/**",
    ":(exclude)*.pyc",
)

RoleType = Literal["orchestrator", "worker", "verifier"]


class SwarmError(RuntimeError):
    """Raised when swarm preconditions, controls, git operations, or execution fail."""

    def __init__(self, message: str, exit_code: int = 1, status_code: int = 400) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.status_code = status_code


@dataclass(slots=True)
class SwarmRunSummary:
    """Aggregate summary returned by `start_swarm`, `resume_swarm`, and coordinator."""

    run_id: str
    status: str
    base_branch: str
    integration_branch: str
    cycle_count: int
    total_tasks: int
    finished_tasks: int
    unfinished_tasks: int
    stop_reason: str | None


@dataclass(slots=True)
class SwarmPromoteResult:
    """Result returned by `promote_swarm` after merging integration work."""

    run_id: str
    target_branch: str
    merged_commit: str
    strategy: Literal["ff-only", "merge"]


@dataclass(slots=True)
class SwarmCleanSummary:
    """Summary of cleaned swarm worktrees, branches, staging logs, and runs."""

    removed_worktrees: int
    removed_branches: int
    pruned_logs: int
    cleaned_runs: int
    warnings: list[str]


@dataclass(slots=True)
class WorkerDiffCommitResult:
    """Outcome of pre-test worker diff validation and branch commit."""

    ok: bool
    commit_sha: str | None = None
    diff_rel: str | None = None
    diff_abs: Path | None = None
    diff_text: str = ""
    error: str | None = None
    empty_diff: bool = False
    violating_paths: tuple[str, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(UTC_FORMAT)


def _parse_utc(value: str) -> datetime:
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _open_initialized_domain(repo_root: Path) -> tuple[Path, Path, Path, Database]:
    """Validate `.rika/` + `state.sqlite` containment and return `(repo_root, rika_dir, real_rika, db)`."""
    repo_root = Path(repo_root)
    try:
        rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
        db_path = queries.assert_contained_regular_file(
            rika_dir / "state.sqlite",
            real_rika,
            missing_is_ok=False,
            missing_exc=queries.RoomNotInitializedError,
        )
    except queries.RoomNotInitializedError as exc:
        raise SwarmError(str(exc), status_code=404) from exc
    if db_path is None:
        raise SwarmError(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first.",
            status_code=404,
        )
    return repo_root, rika_dir, real_rika, Database(db_path)


def _recover_and_open_domain(repo_root: Path) -> tuple[Path, Path, Path, Database]:
    """Open initialized domain and run mandatory crash recovery before reading swarm state."""
    repo_root, rika_dir, real_rika, db = _open_initialized_domain(repo_root)
    db.reconcile_startup_recovery(reap_process_tree)
    return repo_root, rika_dir, real_rika, db


def _build_run_summary(run: dict[str, Any], tasks: list[dict[str, Any]]) -> SwarmRunSummary:
    finished = sum(1 for t in tasks if t["status"] == "FINISHED")
    unfinished = sum(1 for t in tasks if t["status"] != "FINISHED")
    return SwarmRunSummary(
        run_id=str(run["id"]),
        status=str(run["status"]),
        base_branch=str(run["base_branch"]),
        integration_branch=str(run["integration_branch"]),
        cycle_count=int(run["cycle_count"]),
        total_tasks=len(tasks),
        finished_tasks=finished,
        unfinished_tasks=unfinished,
        stop_reason=run.get("stop_reason"),
    )


def _is_ignored_artifact_rel_path(raw_path: str) -> bool:
    """Return True if `raw_path` points to `.pytest_cache/`, `__pycache__/`, or `*.pyc`."""
    norm = raw_path.replace("\\", "/").strip("/")
    if not norm:
        return False
    segments = [seg for seg in norm.split("/") if seg]
    if any(seg in (".pytest_cache", "__pycache__") for seg in segments):
        return True
    return segments[-1].lower().endswith(".pyc")


def parse_porcelain_z_paths(
    raw_bytes: bytes, *, include_ignored: bool = False
) -> list[str]:
    """Parse `git status --porcelain=v1 -z -uall` bytes, returning all affected paths."""
    if not raw_bytes:
        return []
    tokens = [tok for tok in raw_bytes.split(b"\x00") if tok]
    paths: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx].decode("utf-8", errors="replace")
        idx += 1
        if len(entry) < 4 or entry[2] != " ":
            continue
        xy = entry[:2]
        first_path = entry[3:]
        candidates = [first_path]
        if ("R" in xy or "C" in xy) and idx < len(tokens):
            second_path = tokens[idx].decode("utf-8", errors="replace")
            idx += 1
            if second_path:
                candidates.append(second_path)
        for cand in candidates:
            if cand and (include_ignored or not _is_ignored_artifact_rel_path(cand)):
                paths.append(cand)
    return list(dict.fromkeys(paths))


def _has_forbidden_segment(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").rstrip("/")
    if not norm or norm.startswith("/") or "//" in norm or ":" in norm:
        return True
    for seg in norm.split("/"):
        if seg in ("", ".", "..") or seg.casefold() in _FORBIDDEN_META_SEGMENTS:
            return True
    return False


def _inspect_worktree_path_security(
    worktree_path: Path,
    rel_path: str,
) -> str | None:
    """Validate path containment, non-symlink/junction segments, and no nested `.git`."""
    if _has_forbidden_segment(rel_path):
        return f"Forbidden metadata or unsafe path: {rel_path!r}"

    norm_rel = rel_path.replace("\\", "/").rstrip("/")
    parts = [seg for seg in norm_rel.split("/") if seg]
    cur = worktree_path
    for part in parts:
        cur = cur / part
        if is_link_or_junction(cur):
            return f"Symlink or directory junction is forbidden: {rel_path!r}"
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            # Deletions or non-existent intermediate paths on disk are checked by index validation.
            break
        except OSError as exc:
            return f"Cannot inspect path {rel_path!r}: {exc}"
        if stat.S_ISLNK(st.st_mode):
            return f"Symlink entry is forbidden: {rel_path!r}"
        if stat.S_ISDIR(st.st_mode):
            nested_git = cur / ".git"
            if nested_git.exists() or is_link_or_junction(nested_git):
                return f"Nested git repository is forbidden: {rel_path!r}"

    return None


def _parse_cached_raw_z(raw_bytes: bytes) -> list[tuple[str, str, str]]:
    """Parse `git diff --cached --raw --no-renames -z HEAD` into `(new_mode, status, path)` tuples."""
    if not raw_bytes:
        return []
    tokens = [tok for tok in raw_bytes.split(b"\x00") if tok]
    entries: list[tuple[str, str, str]] = []
    idx = 0
    while idx + 1 < len(tokens):
        meta = tokens[idx].decode("utf-8", errors="replace")
        path = tokens[idx + 1].decode("utf-8", errors="replace")
        idx += 2
        if not meta.startswith(":"):
            continue
        fields = meta[1:].split(" ")
        if len(fields) < 5:
            continue
        new_mode = fields[1]
        status = fields[4]
        entries.append((new_mode, status, path))
    return entries


def _parse_ls_files_stage_z(raw_bytes: bytes) -> list[tuple[str, str]]:
    """Parse `git ls-files --stage -z` into `(mode, path)` tuples."""
    if not raw_bytes:
        return []
    entries: list[tuple[str, str]] = []
    for raw_entry in raw_bytes.split(b"\x00"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        meta_bytes, _, path_bytes = raw_entry.partition(b"\t")
        mode = meta_bytes.split(b" ", 1)[0].decode("ascii", errors="replace")
        path = path_bytes.decode("utf-8", errors="replace")
        entries.append((mode, path))
    return entries


def _validate_staged_index_entries(
    worktree_path: Path,
    allowed_paths: list[str],
    *,
    env: dict[str, str] | None,
    require_non_empty: bool,
) -> tuple[bool, str | None, tuple[str, ...]]:
    """Validate staged diff entries vs HEAD for security first, then non-ignored OOS scope."""
    names_proc = worktrees.run_git(
        worktree_path,
        ["-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z", "HEAD"],
        env=env,
        text=False,
    )
    if names_proc.returncode != 0:
        detail = names_proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"git diff --cached --name-only failed: {detail}", ()

    changed_names = [
        tok.decode("utf-8", errors="replace")
        for tok in names_proc.stdout.split(b"\x00")
        if tok
    ]
    if require_non_empty and not changed_names:
        return (
            False,
            "No committable changes remain after excluding cache/bytecode artifacts",
            (),
        )
    if not changed_names:
        return True, None, ()

    raw_proc = worktrees.run_git(
        worktree_path,
        ["-c", "core.quotepath=false", "diff", "--cached", "--raw", "--no-renames", "-z", "HEAD"],
        env=env,
        text=False,
    )
    if raw_proc.returncode != 0:
        detail = raw_proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"git diff --cached --raw failed: {detail}", ()

    raw_entries = _parse_cached_raw_z(raw_proc.stdout)

    changed_set = set(changed_names)
    stage_proc = worktrees.run_git(
        worktree_path,
        ["-c", "core.quotepath=false", "ls-files", "--stage", "-z"],
        env=env,
        text=False,
    )
    if stage_proc.returncode != 0:
        detail = stage_proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"git ls-files --stage failed: {detail}", ()

    stage_entries = _parse_ls_files_stage_z(stage_proc.stdout)

    # Security checks run unconditionally across ALL touched entries strictly before OOS scope checks.
    for rel in changed_names:
        if _has_forbidden_segment(rel):
            return False, f"Forbidden metadata or unsafe staged path: {rel!r}", ()
    for new_mode, _status, path in raw_entries:
        if _has_forbidden_segment(path):
            return False, f"Forbidden metadata or unsafe staged path: {path!r}", ()
        if new_mode in _FORBIDDEN_INDEX_MODES:
            return False, f"Symlink (120000) or gitlink (160000) change is forbidden: {path!r}", ()
    for mode, path in stage_entries:
        # Filter strictly to worker-touched paths so pre-existing HEAD symlinks/submodules never false-fail.
        if path in changed_set and mode in _FORBIDDEN_INDEX_MODES:
            return False, f"Symlink (120000) or gitlink (160000) entry is forbidden: {path!r}", ()

    # Collect non-ignored out-of-scope staged entries after all security checks pass.
    oos_set: set[str] = set()
    for p in (*changed_names, *(path for _, _, path in raw_entries)):
        if not _is_ignored_artifact_rel_path(p) and not path_within_allowed_prefixes(
            p, allowed_paths
        ):
            oos_set.add(p)

    return True, None, tuple(sorted(oos_set))


def _resolve_swarm_diff_artifact_path(
    repo_root: Path,
    run_id: str,
    task_id: int,
    attempt_no: int,
) -> tuple[str, Path]:
    """Validate containment of `.rika/artifacts/swarm_<run>_t<id>_a<att>.diff`."""
    safe_run = queries._validate_safe_identifier(run_id, "run_id")
    rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
    artifacts_dir = rika_dir / "artifacts"
    if is_link_or_junction(artifacts_dir):
        raise SwarmError(f"Symlinked artifacts directory is forbidden: {artifacts_dir}")
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    real_artifacts = assert_contained_dir(
        artifacts_dir,
        real_rika,
        missing_is_ok=False,
        error_cls=SwarmError,
    )
    assert real_artifacts is not None
    filename = f"swarm_{safe_run}_t{int(task_id)}_a{int(attempt_no)}.diff"
    diff_abs = artifacts_dir / filename
    assert_contained_file(
        diff_abs,
        real_artifacts,
        missing_is_ok=True,
        error_cls=SwarmError,
    )
    return f".rika/artifacts/{filename}", diff_abs


def _persist_redacted_swarm_diff(
    *,
    repo_root: Path,
    raw_diff: str,
    run_id: str,
    task_id: int,
    attempt_no: int,
    db: Database,
    lease_token: str,
) -> tuple[str, Path, str]:
    redacted_diff = redact_secrets(raw_diff)
    diff_rel, diff_abs = _resolve_swarm_diff_artifact_path(
        repo_root, run_id, task_id, attempt_no
    )
    with db.connect() as conn:
        db.assert_lease_held(conn, lease_token)
    atomic_write_text(diff_abs, redacted_diff)
    return diff_rel, diff_abs, redacted_diff


def _write_redacted_swarm_diff(
    *,
    repo_root: Path,
    worktree_path: Path,
    base_commit: str,
    run_id: str,
    task_id: int,
    attempt_no: int,
    db: Database,
    lease_token: str,
    timeout: float | None = None,
) -> tuple[str, Path, str]:
    try:
        diff_proc = worktrees.run_git(
            worktree_path,
            ["-c", "core.quotepath=false", "diff", f"{base_commit}..HEAD"],
            timeout=timeout,
        )
    except (worktrees.WorktreeOpError, OSError) as exc:
        raise SwarmError(f"git diff {base_commit}..HEAD failed: {exc}") from exc
    if diff_proc.returncode != 0:
        detail = diff_proc.stderr.strip() or diff_proc.stdout.strip() or f"exit={diff_proc.returncode}"
        raise SwarmError(f"git diff {base_commit}..HEAD failed: {detail}")

    return _persist_redacted_swarm_diff(
        repo_root=repo_root,
        raw_diff=diff_proc.stdout,
        run_id=run_id,
        task_id=task_id,
        attempt_no=attempt_no,
        db=db,
        lease_token=lease_token,
    )


async def _write_redacted_swarm_diff_async(
    *,
    repo_root: Path,
    worktree_path: Path,
    base_commit: str,
    run_id: str,
    task_id: int,
    attempt_no: int,
    db: Database,
    lease_token: str,
    timeout: float = 5.0,
) -> tuple[str, Path, str]:
    try:
        diff_proc = await worktrees.run_git_async(
            worktree_path,
            ["-c", "core.quotepath=false", "diff", f"{base_commit}..HEAD"],
            timeout=timeout,
        )
    except (worktrees.WorktreeOpError, OSError) as exc:
        raise SwarmError(f"git diff {base_commit}..HEAD failed: {exc}") from exc
    if diff_proc.returncode != 0:
        detail = diff_proc.stderr.strip() or diff_proc.stdout.strip() or f"exit={diff_proc.returncode}"
        raise SwarmError(f"git diff {base_commit}..HEAD failed: {detail}")

    return _persist_redacted_swarm_diff(
        repo_root=repo_root,
        raw_diff=diff_proc.stdout,
        run_id=run_id,
        task_id=task_id,
        attempt_no=attempt_no,
        db=db,
        lease_token=lease_token,
    )


def validate_and_commit_worker_diff(
    *,
    repo_root: Path,
    worktree_path: Path,
    start_commit: str,
    allowed_paths: list[str],
    run_id: str,
    task_id: int,
    attempt_no: int,
    db: Database,
    lease_token: str,
    task_key: str = "",
    commit_message: str | None = None,
) -> WorkerDiffCommitResult:
    """Validate worker changes against scope/safety rules and commit BEFORE Tier 1 checks."""
    if is_link_or_junction(worktree_path):
        return WorkerDiffCommitResult(
            ok=False, error=f"Symlinked worker worktree is forbidden: {worktree_path}"
        )

    head_proc = worktrees.run_git(worktree_path, ["rev-parse", "--verify", "HEAD"])
    if head_proc.returncode != 0 or head_proc.stdout.strip() != start_commit:
        return WorkerDiffCommitResult(
            ok=False,
            error="Worker must not run git commit; leave edits uncommitted",
        )

    status_proc = worktrees.run_git(
        worktree_path,
        ["-c", "core.quotepath=false", "status", "--porcelain=v1", "-z", "-uall"],
        text=False,
    )
    if status_proc.returncode != 0:
        detail = status_proc.stderr.decode("utf-8", errors="replace").strip()
        return WorkerDiffCommitResult(
            ok=False, error=f"git status failed in worker worktree: {detail}"
        )

    affected_all = parse_porcelain_z_paths(status_proc.stdout, include_ignored=True)

    # 1. Inspect ALL working-tree paths (including ignored artifacts) for security issues FIRST.
    sec_violations: list[str] = []
    for rel in affected_all:
        err = _inspect_worktree_path_security(worktree_path, rel)
        if err is not None:
            sec_violations.append(err)
    if sec_violations:
        return WorkerDiffCommitResult(
            ok=False,
            error="; ".join(sec_violations),
            empty_diff=False,
            violating_paths=(),
        )

    # 2. Inspect pre-staged index security strictly before any OOS scope rejection.
    wt_stage_ok, wt_stage_err, pre_staged_oos = _validate_staged_index_entries(
        worktree_path, allowed_paths, env=None, require_non_empty=False
    )
    if not wt_stage_ok:
        return WorkerDiffCommitResult(
            ok=False,
            error=wt_stage_err,
            empty_diff=False,
            violating_paths=(),
        )

    # 3. Collect non-ignored working-tree + pre-staged OOS paths, or report clean empty diff.
    affected_committable = [
        rel for rel in affected_all if not _is_ignored_artifact_rel_path(rel)
    ]
    wt_oos = [
        rel
        for rel in affected_committable
        if not path_within_allowed_prefixes(rel, allowed_paths)
    ]
    oos_paths = tuple(sorted(set(wt_oos) | set(pre_staged_oos)))
    if oos_paths:
        return WorkerDiffCommitResult(
            ok=False,
            error="; ".join(
                f"Path outside task allowed_paths ({allowed_paths}): {p!r}"
                for p in oos_paths
            ),
            empty_diff=False,
            violating_paths=oos_paths,
        )

    if not affected_committable:
        return WorkerDiffCommitResult(
            ok=False,
            error="Worker produced empty diff (no committable file changes)",
            empty_diff=True,
            violating_paths=(),
        )

    # 4. Validate clean staging into an isolated temporary index initialized from HEAD.
    with tempfile.TemporaryDirectory(prefix="rika_swarm_idx_") as tmp_dir:
        tmp_index = Path(tmp_dir) / "index"
        tmp_env = {**os.environ, "GIT_INDEX_FILE": str(tmp_index)}

        read_proc = worktrees.run_git(worktree_path, ["read-tree", "HEAD"], env=tmp_env)
        if read_proc.returncode != 0:
            detail = read_proc.stderr.strip() or f"exit={read_proc.returncode}"
            return WorkerDiffCommitResult(ok=False, error=f"git read-tree HEAD failed: {detail}")

        add_proc = worktrees.run_git(
            worktree_path,
            ["add", "-A", "--", ".", *_GIT_ADD_EXCLUDES],
            env=tmp_env,
        )
        if add_proc.returncode != 0:
            detail = add_proc.stderr.strip() or f"exit={add_proc.returncode}"
            return WorkerDiffCommitResult(
                ok=False, error=f"Failed to stage candidate changes in temp index: {detail}"
            )

        temp_ok, temp_err, temp_oos = _validate_staged_index_entries(
            worktree_path, allowed_paths, env=tmp_env, require_non_empty=True
        )
        if not temp_ok:
            is_empty = (
                temp_err == "No committable changes remain after excluding cache/bytecode artifacts"
            )
            return WorkerDiffCommitResult(
                ok=False,
                error=temp_err,
                empty_diff=is_empty,
                violating_paths=(),
            )
        if temp_oos:
            return WorkerDiffCommitResult(
                ok=False,
                error="; ".join(
                    f"Staged path outside allowed_paths ({allowed_paths}): {p!r}"
                    for p in temp_oos
                ),
                empty_diff=False,
                violating_paths=temp_oos,
            )

    # Stage & commit into the worker branch BEFORE Tier 1 checks execute
    wt_add = worktrees.run_git(
        worktree_path,
        ["add", "-A", "--", ".", *_GIT_ADD_EXCLUDES],
    )
    if wt_add.returncode != 0:
        detail = wt_add.stderr.strip() or f"exit={wt_add.returncode}"
        return WorkerDiffCommitResult(ok=False, error=f"git add failed: {detail}")

    with db.connect() as conn:
        db.assert_lease_held(conn, lease_token)

    key_part = f" ({task_key})" if task_key else ""
    msg = commit_message or f"rika(swarm): {run_id} task {task_id}{key_part} attempt {attempt_no}"
    commit_proc = worktrees.run_git(
        worktree_path,
        ["-c", "user.name=Rika", "-c", "user.email=rika@local", "commit", "-m", msg],
    )
    if commit_proc.returncode != 0:
        detail = commit_proc.stderr.strip() or commit_proc.stdout.strip() or f"exit={commit_proc.returncode}"
        return WorkerDiffCommitResult(ok=False, error=f"git commit failed: {detail}")

    new_head_proc = worktrees.run_git(worktree_path, ["rev-parse", "--verify", "HEAD"])
    if new_head_proc.returncode != 0 or not new_head_proc.stdout.strip():
        return WorkerDiffCommitResult(ok=False, error="Failed to resolve committed worker HEAD")
    commit_sha = new_head_proc.stdout.strip()

    diff_rel, diff_abs, redacted_diff = _write_redacted_swarm_diff(
        repo_root=repo_root,
        worktree_path=worktree_path,
        base_commit=start_commit,
        run_id=run_id,
        task_id=task_id,
        attempt_no=attempt_no,
        db=db,
        lease_token=lease_token,
    )
    return WorkerDiffCommitResult(
        ok=True,
        commit_sha=commit_sha,
        diff_rel=diff_rel,
        diff_abs=diff_abs,
        diff_text=redacted_diff,
    )


def _bound_head_tail(text: str, max_chars: int = _TIER1_CAPTURE_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n... [truncated] ...\n"
    if max_chars <= len(marker) + 2:
        return text[:max_chars]
    half = (max_chars - len(marker)) // 2
    tail_len = max_chars - len(marker) - half
    return f"{text[:half]}{marker}{text[-tail_len:]}"


def _strip_leading_pass_summaries(summary: str) -> str:
    return _LEADING_PASS_SUMMARY_RE.sub("", summary).lstrip()


def _resolve_contained_tier1_file(
    raw_path: str,
    worktree_path: Path,
    real_wt: Path,
    wt_prefixes: tuple[str, ...],
) -> str | None:
    cand = raw_path.strip().strip("'\"").replace("\\", "/")
    if not cand or "\x00" in cand:
        return None
    cand_cf = cand.casefold()
    for pref in wt_prefixes:
        pref_slash = f"{pref}/"
        if cand_cf.startswith(pref_slash.casefold()):
            cand = cand[len(pref_slash) :]
            break
    while cand.startswith("./"):
        cand = cand[2:]
    if not cand or cand.startswith("/") or ":" in cand:
        return None
    parts = [seg for seg in cand.split("/") if seg]
    if not parts or any(
        seg in (".", "..") or seg.casefold() in _TIER1_SKIP_SEGMENTS for seg in parts
    ):
        return None

    cur = worktree_path
    for seg in parts:
        cur = cur / seg
        if is_link_or_junction(cur):
            return None
    try:
        real_file = assert_contained_file(cur, real_wt, missing_is_ok=False)
    except (OSError, ValueError):
        return None
    if real_file is None:
        return None
    try:
        return real_file.relative_to(real_wt).as_posix()
    except ValueError:
        return None


def parse_tier1_failures(text: str, worktree_path: Path) -> list[tuple[str, str]]:
    """Extract canonical `(rel_posix_path, node_token)` failure pairs from Tier 1 output."""
    if not text:
        return []
    worktree_path = Path(worktree_path)
    if is_link_or_junction(worktree_path) or not worktree_path.is_dir():
        return []
    real_wt = Path(os.path.realpath(worktree_path))
    wt_prefixes = tuple(
        dict.fromkeys(
            p
            for p in (
                str(worktree_path).replace("\\", "/").rstrip("/"),
                str(real_wt).replace("\\", "/").rstrip("/"),
            )
            if p
        )
    )

    clean = _ANSI_CSI_RE.sub("", text)
    raw_pairs: set[tuple[str, str]] = set()
    files_with_node_or_collect: set[str] = set()

    for line in clean.splitlines():
        if not line.strip():
            continue
        m_node = _TIER1_FAILED_NODE_RE.match(line)
        if m_node is not None:
            rel = _resolve_contained_tier1_file(
                m_node.group(1), worktree_path, real_wt, wt_prefixes
            )
            node = m_node.group(2).strip()
            if rel is not None and node:
                raw_pairs.add((rel, node))
                files_with_node_or_collect.add(rel.casefold())
            continue

        m_collect = _TIER1_ERROR_COLLECT_RE.match(line)
        if m_collect is not None:
            rel = _resolve_contained_tier1_file(
                m_collect.group(1), worktree_path, real_wt, wt_prefixes
            )
            if rel is not None:
                raw_pairs.add((rel, "collect"))
                files_with_node_or_collect.add(rel.casefold())
            continue

        m_trace = _TIER1_TRACE_FILE_RE.search(line)
        if m_trace is not None:
            rel = _resolve_contained_tier1_file(
                m_trace.group(1), worktree_path, real_wt, wt_prefixes
            )
            if rel is not None:
                raw_pairs.add((rel, "line_error"))
            continue

        m_line_col = _TIER1_LINE_COL_RE.match(line)
        if m_line_col is not None:
            rel = _resolve_contained_tier1_file(
                m_line_col.group(1), worktree_path, real_wt, wt_prefixes
            )
            if rel is not None:
                raw_pairs.add((rel, "line_error"))

    filtered = [
        (rel, node)
        for (rel, node) in raw_pairs
        if not (node == "line_error" and rel.casefold() in files_with_node_or_collect)
    ]
    return sorted(filtered)[:_TIER1_FAILURE_PAIR_LIMIT]


def filter_oos_failures(
    pairs: list[tuple[str, str]], allowed_paths: list[str]
) -> list[tuple[str, str]]:
    """Filter parsed Tier 1 failure pairs to those outside `allowed_paths`."""
    return [
        (rel, node)
        for (rel, node) in pairs
        if not path_within_allowed_prefixes(rel, allowed_paths)
    ]


def _format_scope_prefix(tag: str, paths: list[str]) -> str:
    """Format `[TAG paths=<csv>]` bounded `<= 200` chars (first path) / `100` csv for extras."""
    unique = sorted({p.strip() for p in paths if p and p.strip()})
    if not unique:
        return f"[{tag}]"
    header = f"[{tag} paths="
    trailer = "]"
    max_first_len = max(1, 200 - len(header) - len(trailer))
    csv = unique[0][:max_first_len]
    for extra in unique[1:]:
        candidate = f"{csv},{extra}"
        if len(candidate) > 100 or len(header) + len(candidate) + len(trailer) > 200:
            break
        csv = candidate
    return f"{header}{csv}{trailer}"


def render_swarm_board_md(
    repo_root: Path,
    run: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    attempts: list[dict[str, Any]] | None = None,
    max_chars: int = 6000,
) -> str:
    """Render bounded, secret-redacted `.rika/SWARM_BOARD.md` from SQLite state."""
    if max_chars <= 0:
        return ""
    repo_root = Path(repo_root)
    try:
        cfg = queries.load_optional_config(repo_root / ".rika")
    except (queries.QueryError, OSError, ValueError):
        cfg = RikaConfig()

    tier1_configured = bool(cfg.bakeoff.lint_cmd or cfg.bakeoff.test_cmd)
    tier1_badge = "CONFIGURED" if tier1_configured else "NONE_CONFIGURED"

    counts: dict[str, int] = {}
    for task in tasks:
        st = str(task.get("status") or "QUEUED")
        counts[st] = counts.get(st, 0) + 1

    count_summary = ", ".join(
        f"{st}={counts[st]}"
        for st in (
            "QUEUED",
            "RUNNING",
            "VERIFYING",
            "REDO",
            "UNFINISHED",
            "INTERRUPTED",
            "FINISHED",
            "INVALID",
            "CANCELLED",
        )
        if counts.get(st, 0) > 0
    ) or "none"

    header_lines = [
        "# Swarm Board",
        "",
        f"- **Run:** `{run.get('id', '')}` | **Status:** `{run.get('status', '')}`",
        f"- **Base Branch:** `{run.get('base_branch', '')}` | **Integration Branch:** `{run.get('integration_branch', '')}`",
        (
            f"- **Cycle:** {run.get('cycle_count', 0)} | **No-Progress:** {run.get('no_progress_count', 0)} "
            f"| **LLM Turns:** {run.get('total_llm_turns', 0)} | **Tier 1 Checks:** `{tier1_badge}`"
        ),
        (
            f"- **Orchestrator:** `{run.get('orchestrator_agent', '')}` | **Default Verifier:** `{run.get('verifier_agent', '')}` "
            f"| **Max Workers:** {run.get('max_total_workers', 0)} | **Review Plan:** {bool(run.get('review_plan'))}"
        ),
        f"- **Task Counts ({len(tasks)} total):** {count_summary}",
    ]
    stop_reason = run.get("stop_reason")
    if isinstance(stop_reason, str) and stop_reason.strip():
        header_lines.append(f"- **Stop Reason:** {redact_secrets(stop_reason.strip())}")

    header_block = "\n".join(header_lines) + "\n\n## Tasks\n"
    if not tasks:
        doc = redact_secrets(header_block + "\n_No tasks planned yet._\n")
        return doc[:max_chars]

    attempts_by_task: dict[int, list[dict[str, Any]]] = {}
    if attempts:
        for att in attempts:
            raw_tid = att.get("task_id")
            if raw_tid is None:
                continue
            try:
                tid_key = int(raw_tid)
            except (TypeError, ValueError):
                continue
            attempts_by_task.setdefault(tid_key, []).append(att)

    sorted_tasks = sorted(
        tasks,
        key=lambda t: (int(t.get("priority", 100)), int(t.get("id", 0))),
    )
    task_blocks: list[str] = []
    for task in sorted_tasks:
        tid = task.get("id", "?")
        tkey = task.get("task_key", "")
        status = task.get("status", "")
        title = redact_secrets(str(task.get("title", "")).strip())
        priority = task.get("priority", 100)
        allowed = ", ".join(str(p) for p in (task.get("allowed_paths") or [])) or "*"
        deps = ", ".join(str(d) for d in (task.get("depends_on") or [])) or "none"
        assigned = task.get("assigned_agent") or "-"
        verifier = task.get("verifier_agent") or "-"
        cross = task.get("cross_cli_verified")
        badge = ""
        if cross == 0:
            badge = " [SELF_VERIFIED]"
        elif cross == 1:
            badge = " [CROSS_CLI]"
        merged = task.get("merged_commit")
        commit_part = f" commit={str(merged)[:8]}" if merged else ""
        lines = [
            f"- **#{tid} `{tkey}`** [{status}]{badge} (p={priority}) — {title}",
            (
                f"  - paths=`{allowed}` deps=`{deps}` worker=`{assigned}` verifier=`{verifier}` "
                f"retries={task.get('retry_count', 0)} rate_limits={task.get('rate_limit_count', 0)}{commit_part}"
            ),
        ]
        diff_path = task.get("last_diff_path")
        if diff_path:
            lines.append(f"  - diff=`{diff_path}`")
        fb = task.get("last_feedback")
        raw_fb_norm = ""
        if isinstance(fb, str) and fb.strip():
            raw_fb_norm = " ".join(redact_secrets(fb.strip()).split())
            fb_clean = raw_fb_norm
            if len(fb_clean) > 200:
                fb_clean = fb_clean[:197] + "..."
            lines.append(f"  - feedback: {fb_clean}")
        if isinstance(tid, int) or (isinstance(tid, str) and tid.isdigit()):
            task_atts = attempts_by_task.get(int(tid), [])
        else:
            task_atts = []
        if task_atts:
            has_non_ok, trail_str, err_lines = worktrees.format_attempt_trail(
                task_atts, max_attempts=4, max_error_chars=160, max_errors=3
            )
            if has_non_ok:
                if trail_str:
                    lines.append(f"  - attempts: {trail_str}")
                if err_lines:
                    last_att_no, last_worker, _, last_err_line = err_lines[-1]
                    latest_failed_raw = ""
                    for att_row in sorted(
                        task_atts,
                        key=lambda a: (int(a.get("attempt_no") or 0), int(a.get("id") or 0)),
                    ):
                        if str(att_row.get("outcome") or "").strip().upper() in ("OK", "RUNNING"):
                            continue
                        raw_detail = att_row.get("error_detail")
                        if isinstance(raw_detail, str) and raw_detail.strip():
                            latest_failed_raw = " ".join(redact_secrets(raw_detail.strip()).split())
                    if not raw_fb_norm or latest_failed_raw != raw_fb_norm:
                        lines.append(
                            f"  - last_error: #{last_att_no} ({last_worker}): {last_err_line}"
                        )
        task_blocks.append("\n".join(lines))

    kept_blocks: list[str] = []
    for blk in task_blocks:
        candidate = header_block + "\n" + "\n".join([*kept_blocks, blk]) + "\n"
        if len(candidate) <= max_chars:
            kept_blocks.append(blk)
        else:
            break

    if kept_blocks:
        omitted = len(task_blocks) - len(kept_blocks)
        suffix = f"\n_...({omitted} more task(s) truncated)_\n" if omitted > 0 else "\n"
        doc = header_block + "\n" + "\n".join(kept_blocks) + suffix
        if len(doc) > max_chars:
            doc = header_block + "\n" + "\n".join(kept_blocks) + "\n"
    else:
        doc = header_block

    redacted = redact_secrets(doc)
    return redacted[:max_chars] if len(redacted) > max_chars else redacted


def _write_swarm_board(
    repo_root: Path,
    cfg: RikaConfig,
    db: Database,
    run_id: str,
    lease_token: str | None,
    *,
    verify_lease: bool = True,
) -> None:
    if verify_lease:
        assert lease_token is not None
        db.verify_lease_held(lease_token)
    run = db.get_swarm_run(run_id)
    if run is None:
        return
    tasks = db.list_swarm_tasks(run_id)
    attempts = db.list_swarm_task_attempts(run_id)
    board_md = render_swarm_board_md(
        repo_root,
        run,
        tasks,
        attempts=attempts,
        max_chars=cfg.budgets.swarm_board_max_chars,
    )
    rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
    board_path = rika_dir / "SWARM_BOARD.md"
    assert_contained_file(board_path, real_rika, missing_is_ok=True, error_cls=SwarmError)
    atomic_write_text(board_path, board_md)


def _resolve_worktree_git_dir(wt_path: Path) -> Path | None:
    """Resolve `.git` directory for `wt_path` (supporting linked worktree `gitdir:` files)."""
    dot_git = wt_path / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            first_line = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
        except (OSError, IndexError):
            return None
        if first_line.lower().startswith("gitdir:"):
            raw_target = first_line.split(":", 1)[1].strip()
            target = Path(raw_target)
            if not target.is_absolute():
                target = (wt_path / target).resolve()
            return target if target.is_dir() else None
    return None


def _reset_git_worktree_clean(
    wt_path: Path,
    *,
    abort_ops: bool = False,
    timeout: float | None = None,
) -> None:
    """Abort optional in-progress git operations and reset/clean `wt_path` to HEAD."""
    aborted_any = False
    try:
        if abort_ops:
            git_dir = _resolve_worktree_git_dir(wt_path)
            if git_dir is None:
                aborted_any = True
                for op in ("rebase", "merge", "cherry-pick"):
                    worktrees.run_git(wt_path, [op, "--abort"], timeout=timeout)
            else:
                if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
                    worktrees.run_git(wt_path, ["rebase", "--abort"], timeout=timeout)
                    aborted_any = True
                if (git_dir / "MERGE_HEAD").exists():
                    worktrees.run_git(wt_path, ["merge", "--abort"], timeout=timeout)
                    aborted_any = True
                if (git_dir / "CHERRY_PICK_HEAD").exists():
                    worktrees.run_git(wt_path, ["cherry-pick", "--abort"], timeout=timeout)
                    aborted_any = True

        if not aborted_any:
            status_proc = worktrees.run_git(
                wt_path,
                ["-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
                timeout=timeout,
            )
            if status_proc.returncode == 0 and not status_proc.stdout.strip():
                return

        reset_proc = worktrees.run_git(wt_path, ["reset", "--hard", "HEAD"], timeout=timeout)
        if reset_proc.returncode != 0:
            detail = reset_proc.stderr.strip() or reset_proc.stdout.strip() or f"exit={reset_proc.returncode}"
            raise SwarmError(f"git reset --hard HEAD failed in '{wt_path}': {detail}")
        clean_proc = worktrees.run_git(wt_path, ["clean", "-fd"], timeout=timeout)
        if clean_proc.returncode != 0:
            detail = clean_proc.stderr.strip() or clean_proc.stdout.strip() or f"exit={clean_proc.returncode}"
            raise SwarmError(f"git clean -fd failed in '{wt_path}': {detail}")
    except (worktrees.WorktreeOpError, OSError) as exc:
        raise SwarmError(f"Failed to reset git worktree '{wt_path}': {exc}") from exc


def _resolve_validated_integration_wt(
    repo_root: Path,
    cfg: RikaConfig,
    run: dict[str, Any],
) -> tuple[Path, Path, Path]:
    """Validate and return `(wt_base, swarm_wt_root, integration_wt)` for `run`."""
    run_id = str(run["id"])
    try:
        wt_base = get_worktree_root(repo_root, cfg.bakeoff.worktree_root)
    except (ValueError, OSError) as exc:
        raise SwarmError(str(exc)) from exc

    swarm_wt_root = wt_base / f"swarm_{run_id}"
    if is_link_or_junction(swarm_wt_root):
        raise SwarmError(f"Symlinked swarm worktree root is forbidden: {swarm_wt_root}")
    worktrees.ensure_within_root(
        swarm_wt_root, wt_base, f"Swarm worktree root for '{run_id}'", error_cls=SwarmError
    )

    raw_int_wt = str(run.get("integration_worktree") or "").strip()
    integration_wt = Path(raw_int_wt) if raw_int_wt else (swarm_wt_root / "integration")
    if is_link_or_junction(integration_wt):
        raise SwarmError(f"Symlinked integration worktree is forbidden: {integration_wt}")
    worktrees.ensure_within_root(
        integration_wt, wt_base, "Integration worktree", error_cls=SwarmError
    )
    if not integration_wt.is_dir() or not (integration_wt / ".git").exists():
        raise SwarmError(f"Integration worktree is missing or invalid: {integration_wt}")
    return wt_base, swarm_wt_root, integration_wt


def reconcile_swarm_git_recovery(
    repo_root: Path,
    cfg: RikaConfig,
    db: Database,
    *,
    lease_token: str | None = None,
    allow_cancelled: bool = False,
    fast_teardown: bool = False,
) -> None:
    """Clean stale integration state and leftover `t*_a*` worker worktrees for active/interrupted runs."""
    repo_root = Path(repo_root)
    if lease_token is not None:
        db.verify_lease_held(lease_token)

    run = db.get_latest_swarm_run()
    if run is None:
        return
    run_status = str(run["status"])
    is_recoverable = run_status in _RECOVERABLE_RUN_STATUSES or (
        allow_cancelled
        and run_status == "CANCELLED"
        and run.get("cleaned_at") is None
        and run.get("promoted_at") is None
    )
    if not is_recoverable:
        return

    run_id = str(run["id"])
    wt_base, swarm_wt_root, integration_wt = _resolve_validated_integration_wt(
        repo_root, cfg, run
    )
    git_timeout = 1.5 if fast_teardown else None
    _reset_git_worktree_clean(integration_wt, abort_ops=True, timeout=git_timeout)

    candidate_dirs: list[Path] = []
    if swarm_wt_root.is_dir() and not is_link_or_junction(swarm_wt_root):
        for entry in sorted(swarm_wt_root.iterdir()):
            if entry.name == "integration":
                continue
            if _TASK_WT_DIR_RE.fullmatch(entry.name):
                candidate_dirs.append(entry)

    for att in db.list_swarm_task_attempts(run_id):
        if att.get("outcome") != "INTERRUPTED":
            continue
        raw_wt = str(att.get("worktree_path") or "").strip()
        if not raw_wt:
            continue
        wt_path = Path(raw_wt)
        if is_link_or_junction(wt_path):
            candidate_dirs.append(wt_path)
            continue
        try:
            worktrees.ensure_within_root(
                wt_path, wt_base, "Interrupted worker worktree", error_cls=SwarmError
            )
        except SwarmError:
            continue
        if wt_path != integration_wt:
            candidate_dirs.append(wt_path)

    warnings: list[str] = []
    seen_norm: set[str] = set()
    rm_kwargs: dict[str, Any] = (
        {"git_timeout": 1.5, "retries": 1, "retry_delay_sec": 0.0}
        if fast_teardown
        else {}
    )
    for wt_path in candidate_dirs:
        key = os.path.normcase(os.path.abspath(str(wt_path)))
        if key in seen_norm:
            continue
        seen_norm.add(key)
        if is_link_or_junction(wt_path):
            try:
                wt_path.unlink()
            except OSError:
                shutil.rmtree(wt_path, ignore_errors=True)
            continue
        worktrees.remove_worktree_entry(
            repo_root,
            wt_path,
            f"swarm_{run_id}",
            warnings,
            run_git_fn=worktrees.run_git,
            **rm_kwargs,
        )

    need_prune = bool(seen_norm)
    if not need_prune:
        wt_meta = repo_root / ".git" / "worktrees"
        if wt_meta.is_dir():
            for entry in wt_meta.iterdir():
                gitdir_file = entry / "gitdir"
                if not gitdir_file.is_file():
                    need_prune = True
                    break
                target = Path(gitdir_file.read_text(encoding="utf-8", errors="replace").strip())
                if not target.exists():
                    need_prune = True
                    break
    if need_prune:
        prune_kwargs: dict[str, Any] = {"timeout": 1.5} if fast_teardown else {}
        try:
            worktrees.run_git(repo_root, ["worktree", "prune"], **prune_kwargs)
        except (worktrees.WorktreeOpError, SwarmError, OSError):
            pass

    branch_prefix = f"rika/swarm/{run_id}/"
    ref_prefix = f"refs/heads/{branch_prefix}"
    branch_git_kwargs: dict[str, Any] = {"timeout": 1.5} if fast_teardown else {}
    try:
        refs_proc = worktrees.run_git(
            repo_root,
            ["for-each-ref", "--format=%(refname:short)", ref_prefix],
            **branch_git_kwargs,
        )
    except (worktrees.WorktreeOpError, SwarmError, OSError):
        refs_proc = None
    if refs_proc is not None and refs_proc.returncode == 0:
        for raw_line in refs_proc.stdout.splitlines():
            branch_name = raw_line.strip()
            if not branch_name.startswith(branch_prefix):
                continue
            suffix = branch_name[len(branch_prefix) :]
            if suffix == "integration" or not _TASK_WT_DIR_RE.fullmatch(suffix):
                continue
            if (swarm_wt_root / suffix).exists():
                continue
            try:
                worktrees.run_git(
                    repo_root, ["branch", "-D", branch_name], **branch_git_kwargs
                )
            except (worktrees.WorktreeOpError, SwarmError, OSError):
                pass


def _agent_health_rank(health: dict[str, Any]) -> int:
    """Rank healthy agents (`0`) strictly ahead of `ERROR` agents (`1`)."""
    return 1 if str(health.get("status") or "").upper() == "ERROR" else 0


def select_verifier_agent(
    cfg: RikaConfig,
    db: Database,
    *,
    worker_agent: str,
    preferred_verifier: str | None = None,
    exclude_agents: set[str] | None = None,
    allow_self_on_single_healthy: bool = True,
    active_cli_counts: dict[str, int] | None = None,
    max_concurrent_per_cli: int = 1,
    now_utc: datetime | None = None,
) -> tuple[str | None, bool]:
    """Pick `(verifier_agent, is_cross_cli_verified)` respecting cooldowns, load, and peer exclusions."""
    now = now_utc or _utc_now()
    excluded = exclude_agents or set()
    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    if not enabled_agents:
        return None, False

    health_by_agent = {
        name: db.get_agent_health(name, now_utc=now) for name in enabled_agents
    }
    healthy_set = {
        name
        for name, health in health_by_agent.items()
        if health.get("cooldown_until") is None
    }
    preferred = preferred_verifier or cfg.swarm.verifier_agent
    counts = active_cli_counts or {}
    per_cli_cap = max(1, int(max_concurrent_per_cli))

    cross_candidates: list[tuple[int, int, int, int, int, str]] = []
    for idx, peer in enumerate(enabled_agents):
        if peer == worker_agent or peer not in healthy_set or peer in excluded:
            continue
        health_rank = _agent_health_rank(health_by_agent[peer])
        active_count = counts.get(peer, 0)
        tier_busy = 0 if active_count < per_cli_cap else 1
        pref_rank = 0 if preferred and peer == preferred else 1
        cross_candidates.append(
            (health_rank, tier_busy, active_count, pref_rank, idx, peer)
        )

    if cross_candidates:
        cross_candidates.sort()
        return cross_candidates[0][5], True

    # Single-CLI SELF_VERIFIED fallback when only one CLI is enabled or globally healthy (pre-failover)
    is_single_cli_room = len(enabled_agents) == 1
    is_single_healthy_global = len(healthy_set) == 1 and worker_agent in healthy_set
    if (
        allow_self_on_single_healthy
        and worker_agent in healthy_set
        and worker_agent not in excluded
        and (is_single_cli_room or (is_single_healthy_global and not excluded))
    ):
        return worker_agent, False

    return None, False


def _resolve_goal_markdown(
    rika_dir: Path,
    real_rika: Path,
    goal: str | None,
    *,
    from_brief: bool,
) -> str:
    if goal is not None and from_brief:
        raise SwarmError("Cannot pass both 'goal' and 'from_brief=True'.", status_code=400)

    if from_brief or goal is None:
        try:
            brief_md = queries.read_contained_text(
                rika_dir / "BRIEF.md",
                real_rika,
                missing_is_ok=True,
                redact=False,
            )
        except queries.QueryError as exc:
            raise SwarmError(str(exc), status_code=400) from exc
        if not (rika_dir / "BRIEF.md").is_file() or is_placeholder_brief(brief_md):
            raise SwarmError(
                "Missing or placeholder .rika/BRIEF.md; pass an explicit goal or populate BRIEF.md.",
                status_code=400,
            )
        if len(brief_md) > _MAX_GOAL_CHARS:
            raise SwarmError(
                f"Goal exceeds maximum length ({len(brief_md)} > {_MAX_GOAL_CHARS}).",
                status_code=400,
            )
        return brief_md

    if not isinstance(goal, str) or not goal.strip() or is_placeholder_brief(goal):
        raise SwarmError(
            "Swarm goal must not be empty or placeholder '# Brief'.",
            status_code=400,
        )
    if len(goal) > _MAX_GOAL_CHARS:
        raise SwarmError(
            f"Goal exceeds maximum length ({len(goal)} > {_MAX_GOAL_CHARS}).",
            status_code=400,
        )
    return goal


def _resolve_swarm_roles_and_workers(
    cfg: RikaConfig,
    *,
    orchestrator_agent: str | None,
    verifier_agent: str | None,
    max_workers: int | None,
) -> tuple[str, str, int]:
    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    if not enabled_agents:
        raise SwarmError("No enabled agents configured in .rika/config.toml.", status_code=400)

    orch = orchestrator_agent if orchestrator_agent is not None else cfg.swarm.orchestrator_agent
    if orch not in cfg.agents:
        raise SwarmError(f"Unknown orchestrator agent: {orch!r}", status_code=400)
    if not cfg.agents[orch].enabled:
        if orchestrator_agent is not None or not cfg.swarm.orchestrator_failover:
            raise SwarmError(f"Orchestrator agent '{orch}' is disabled.", status_code=400)
        orch = enabled_agents[0]

    ver = verifier_agent if verifier_agent is not None else cfg.swarm.verifier_agent
    if ver not in cfg.agents:
        raise SwarmError(f"Unknown verifier agent: {ver!r}", status_code=400)
    if verifier_agent is not None and not cfg.agents[ver].enabled:
        raise SwarmError(f"Verifier agent '{ver}' is disabled.", status_code=400)

    if max_workers is not None:
        if (
            isinstance(max_workers, bool)
            or not isinstance(max_workers, int)
            or max_workers < 1
            or max_workers > MAX_TOTAL_WORKERS_CAP
        ):
            raise SwarmError(
                f"max_workers must be an integer between 1 and {MAX_TOTAL_WORKERS_CAP}.",
                status_code=400,
            )
        resolved_workers = int(max_workers)
    else:
        resolved_workers = max(
            1, min(int(cfg.swarm.max_total_workers), MAX_TOTAL_WORKERS_CAP)
        )

    return orch, ver, resolved_workers


def prepare_swarm_start(
    repo_root: Path,
    goal: str | None = None,
    *,
    from_brief: bool = False,
    orchestrator_agent: str | None = None,
    verifier_agent: str | None = None,
    max_workers: int | None = None,
    review_plan: bool = False,
    allow_dirty: bool = False,
    hold_lease: bool = False,
) -> tuple[str, str | None, dict[str, Any]]:
    """Validate preconditions, create swarm integration worktree + DB row, and optionally hold lease."""
    repo_root, rika_dir, real_rika, db = _recover_and_open_domain(repo_root)

    try:
        lease_token = db.acquire_lease(
            command="swarm",
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        )
    except LeaseError as exc:
        raise SwarmError(f"Could not acquire domain lease: {exc}", status_code=409) from exc

    released = False
    try:
        queries.check_swarm_phase_compatibility(
            db,
            command="swarm",
            error_cls=functools.partial(SwarmError, status_code=409),
        )
        room = db.get_room()
        if room["status"] == "ERROR":
            raise SwarmError(
                "Cannot start swarm while domain status is ERROR. "
                "Resolve repository cleanliness issues and run 'rika critique' first "
                "(or 'rika lock' then 'rika critique' if in BAKEOFF).",
                status_code=400,
            )

        goal_md = _resolve_goal_markdown(rika_dir, real_rika, goal, from_brief=from_brief)
        cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)

        orch_agent, ver_agent, resolved_workers = _resolve_swarm_roles_and_workers(
            cfg,
            orchestrator_agent=orchestrator_agent,
            verifier_agent=verifier_agent,
            max_workers=max_workers,
        )

        base_commit = worktrees.verify_git_repo_with_head(repo_root, error_cls=SwarmError)
        worktrees.check_working_tree_cleanliness(
            repo_root,
            base_commit,
            allow_dirty=allow_dirty,
            error_cls=SwarmError,
        )
        branch_proc = worktrees.run_git(repo_root, ["branch", "--show-current"])
        base_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""

        now = _utc_now()
        run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        try:
            wt_base = get_worktree_root(repo_root, cfg.bakeoff.worktree_root)
        except (ValueError, OSError) as exc:
            raise SwarmError(str(exc), status_code=400) from exc

        swarm_wt_root = worktrees.ensure_within_root(
            wt_base / f"swarm_{run_id}",
            wt_base,
            f"Swarm worktree root for '{run_id}'",
            error_cls=SwarmError,
        )
        integration_branch = f"rika/swarm/{run_id}/integration"
        integration_wt = worktrees.ensure_within_root(
            swarm_wt_root / "integration",
            swarm_wt_root,
            "Integration worktree",
            error_cls=SwarmError,
        )

        swarm_wt_root.mkdir(parents=True, exist_ok=True)
        add_proc = worktrees.run_git(
            repo_root,
            ["worktree", "add", "-b", integration_branch, str(integration_wt), base_commit],
        )
        if add_proc.returncode != 0:
            detail = add_proc.stderr.strip() or add_proc.stdout.strip() or f"exit={add_proc.returncode}"
            worktrees.rollback_created_worktrees(
                repo_root,
                [],
                swarm_wt_root,
                f"swarm_{run_id}",
                [],
                run_git_fn=worktrees.run_git,
                error_cls=SwarmError,
            )
            raise SwarmError(f"Failed to create integration worktree: {detail}")

        run_row: dict[str, Any] | None = None
        try:
            orch_profile = cfg.agents[orch_agent]
            run_row = db.create_swarm_run(
                run_id=run_id,
                goal_md=goal_md,
                base_branch=base_branch,
                base_commit=base_commit,
                integration_branch=integration_branch,
                integration_worktree=str(integration_wt),
                orchestrator_agent=orch_agent,
                verifier_agent=ver_agent,
                max_total_workers=resolved_workers,
                review_plan=review_plan,
                orchestrator_decisions_rev=int(room["decisions_rev"]),
                orchestrator_model=orch_profile.model,
                orchestrator_effort=orch_profile.effort,
                lease_token=lease_token,
            )
            _write_swarm_board(repo_root, cfg, db, run_id, lease_token)
        except BaseException as exc:
            try:
                worktrees.rollback_created_worktrees(
                    repo_root,
                    [(integration_branch, integration_wt)],
                    swarm_wt_root,
                    f"swarm_{run_id}",
                    [],
                    run_git_fn=worktrees.run_git,
                    error_cls=SwarmError,
                )
            finally:
                if run_row is not None:
                    reason = redact_secrets(f"Swarm startup failed: {exc!r}")
                    try:
                        db.recover_aborted_swarm_run(
                            run_id,
                            status="FAILED",
                            stop_reason=reason,
                            lease_token=lease_token,
                        )
                    except (LeaseError, sqlite3.Error, KeyError):
                        pass
            raise

        if not hold_lease:
            db.release_lease(lease_token)
            released = True
            return run_id, None, run_row
        return run_id, lease_token, run_row
    except BaseException:
        if not released:
            try:
                db.release_lease(lease_token)
            except LeaseError:
                pass
        raise


def prepare_swarm_resume(
    repo_root: Path,
    *,
    hold_lease: bool = False,
) -> tuple[str, str | None, dict[str, Any], bool]:
    """Resume a `PAUSED`, `INTERRUPTED`, or `PAUSING` swarm run and optionally hold `'swarm'` lease."""
    repo_root, rika_dir, _, db = _recover_and_open_domain(repo_root)
    latest = db.get_latest_swarm_run()
    if latest is None:
        raise SwarmError("No swarm run found to resume.", status_code=404)

    run_id = str(latest["id"])
    status = str(latest["status"])
    if status == "RUNNING":
        raise SwarmError("Swarm run is already RUNNING.", status_code=409)

    if status == "PAUSING":
        try:
            _, _, _ = db.submit_swarm_control(run_id, "RESUME")
            updated = db.get_swarm_run(run_id) or latest
            return run_id, None, updated, True
        except KeyError as exc:
            raise SwarmError(str(exc), status_code=404) from exc
        except (ValueError, LeaseError) as exc:
            re_read = db.get_latest_swarm_run()
            if re_read is None:
                raise SwarmError(f"Swarm run not found: {run_id}", status_code=404) from exc
            latest = re_read
            run_id = str(latest["id"])
            status = str(latest["status"])
            if status == "RUNNING":
                raise SwarmError("Swarm run is already RUNNING.", status_code=409) from exc
            if status == "PAUSING":
                raise SwarmError(str(exc), status_code=409) from exc

    if latest.get("cleaned_at") is not None or status in ("COMPLETED", "FAILED", "CANCELLED"):
        raise SwarmError(
            f"Cannot resume swarm run '{run_id}' (status={status}, cleaned={latest.get('cleaned_at') is not None}).",
            status_code=400,
        )
    if not hold_lease:
        return run_id, None, latest, False

    try:
        lease_token = db.acquire_lease(
            command="swarm",
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        )
    except LeaseError as exc:
        raise SwarmError(f"Could not acquire domain lease: {exc}", status_code=409) from exc

    released = False
    try:
        run = db.get_swarm_run(run_id)
        if run is None:
            raise SwarmError(f"Swarm run not found: {run_id}", status_code=404)
        cur_status = str(run["status"])
        if cur_status == "RUNNING":
            raise SwarmError("Swarm run is already RUNNING.", status_code=409)
        if run.get("cleaned_at") is not None or cur_status in ("COMPLETED", "FAILED", "CANCELLED"):
            raise SwarmError(f"Cannot resume swarm run '{run_id}' ({cur_status}).", status_code=400)

        cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
        reconcile_swarm_git_recovery(repo_root, cfg, db, lease_token=lease_token)

        for task in db.list_swarm_tasks(run_id):
            if task["status"] == "INTERRUPTED":
                db.update_swarm_task(
                    int(task["id"]),
                    status="QUEUED",
                    remediate=False,
                    lease_token=lease_token,
                )

        no_progress = int(run["no_progress_count"])
        scope_grace_used = int(run.get("scope_grace_used", 0))
        if no_progress >= cfg.swarm.no_progress_cycle_limit:
            no_progress = 0
            scope_grace_used = 0

        updated_run = db.update_swarm_run(
            run_id,
            status="RUNNING",
            stop_reason=None,
            finished_at=None,
            no_progress_count=no_progress,
            scope_grace_used=scope_grace_used,
            lease_token=lease_token,
        )
        _write_swarm_board(repo_root, cfg, db, run_id, lease_token)

        if not hold_lease:
            db.release_lease(lease_token)
            released = True
            return run_id, None, updated_run, False
        return run_id, lease_token, updated_run, False
    except BaseException:
        if not released:
            try:
                db.release_lease(lease_token)
            except LeaseError:
                pass
        raise


def _validate_dag_with_overlay(
    existing_tasks: list[dict[str, Any]],
    *,
    new_task: dict[str, Any] | None = None,
    replace_task_id: int | None = None,
    replace_depends_on: list[str] | None = None,
    max_total_tasks: int | None = None,
) -> None:
    """Validate duplicate task keys, `max_total_tasks`, and Kahn topological DAG."""
    all_tasks: dict[str, dict[str, Any]] = {}
    for row in existing_tasks:
        tkey = str(row["task_key"])
        deps = list(row.get("depends_on") or [])
        if replace_task_id is not None and int(row["id"]) == replace_task_id and replace_depends_on is not None:
            deps = list(replace_depends_on)
        all_tasks[tkey] = {
            "task_key": tkey,
            "status": str(row["status"]),
            "depends_on": deps,
        }

    if new_task is not None:
        new_key = str(new_task["task_key"])
        if new_key in all_tasks:
            raise SwarmSchemaError(f"Duplicate task_key '{new_key}' already exists")
        all_tasks[new_key] = {
            "task_key": new_key,
            "status": str(new_task.get("status", "QUEUED")),
            "depends_on": list(new_task.get("depends_on") or []),
        }

    if max_total_tasks is not None and len(all_tasks) > max_total_tasks:
        raise SwarmSchemaError(
            f"Total tasks ({len(all_tasks)}) exceeds max_total_tasks ({max_total_tasks})"
        )

    _validate_kahn_dag(all_tasks)


def _execute_control_with_idle_lease(
    repo_root: Path,
    command: str,
    *,
    task_id: int | None = None,
    payload: dict[str, Any] | None = None,
    precheck_fn: Callable[[Database, RikaConfig, dict[str, Any]], None] | None = None,
    live_result_fn: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
    idle_apply_fn: Callable[[Database, RikaConfig, dict[str, Any], str], dict[str, Any]],
) -> dict[str, Any]:
    """Route a human control atomically to live queue OR idle `swarm_ctrl` lease with race retry."""
    repo_root, rika_dir, _, db = _recover_and_open_domain(repo_root)
    cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)

    for attempt in range(2):
        latest = db.get_latest_swarm_run()
        if latest is None:
            raise SwarmError("No swarm run found.", status_code=404)
        run_id = str(latest["id"])

        if precheck_fn is not None:
            precheck_fn(db, cfg, latest)

        try:
            queued, ctrl_id, ctrl_or_run = db.submit_swarm_control(
                run_id,
                command,
                task_id=task_id,
                payload=payload,
            )
        except KeyError as exc:
            raise SwarmError(str(exc), status_code=404) from exc
        except ValueError as exc:
            raise SwarmError(str(exc), status_code=400) from exc
        except LeaseError as exc:
            raise SwarmError(str(exc), status_code=409) from exc

        if queued:
            assert ctrl_id is not None
            if live_result_fn is not None:
                return live_result_fn(latest, ctrl_id)
            return {
                "run_id": run_id,
                "queued": True,
                "control_id": ctrl_id,
                "task": None,
                "status": "PENDING",
            }

        # Idle path (`queued == False`): acquire `swarm_ctrl` lease FIRST and re-check inside!
        try:
            with db.lease_session(
                "swarm_ctrl",
                os.getpid(),
                get_process_create_time(os.getpid()),
                ttl_sec=_LEASE_TTL_SEC,
            ) as ctrl_token:
                fresh_run = db.get_swarm_run(run_id)
                if fresh_run is None:
                    raise SwarmError(f"Unknown swarm run: {run_id}", status_code=404)
                fresh_status = str(fresh_run["status"])
                if fresh_status in ("COMPLETED", "FAILED", "CANCELLED"):
                    raise SwarmError(
                        f"Swarm run {run_id} is terminal ({fresh_status})", status_code=400
                    )
                if fresh_status in _PREVENT_NEW_START_STATUSES:
                    raise SwarmError(
                        f"Swarm run {run_id} transitioned to {fresh_status}", status_code=409
                    )
                return idle_apply_fn(db, cfg, fresh_run, ctrl_token)
        except LeaseError as exc:
            with db.connect() as conn:
                lease_row = conn.execute(
                    "SELECT command FROM leases WHERE room_id = 'default'"
                ).fetchone()
            if attempt == 0 and lease_row is not None and lease_row["command"] == "swarm":
                continue
            raise SwarmError(f"Could not acquire control lease: {exc}", status_code=409) from exc

    raise SwarmError("Failed to submit swarm control after race retry.", status_code=409)


def pause_swarm(repo_root: Path, *, immediate: bool = False) -> dict[str, Any]:
    """Request graceful `PAUSE` or immediate `PAUSE_IMMEDIATE` on a live swarm run."""
    _, _, _, db = _recover_and_open_domain(repo_root)
    latest = db.get_latest_swarm_run()
    if latest is None:
        raise SwarmError("No swarm run found.", status_code=404)

    run_id = str(latest["id"])
    cmd = "PAUSE_IMMEDIATE" if immediate else "PAUSE"
    try:
        queued, ctrl_id, _ = db.submit_swarm_control(run_id, cmd)
    except KeyError as exc:
        raise SwarmError(str(exc), status_code=404) from exc
    except ValueError as exc:
        raise SwarmError(str(exc), status_code=400) from exc
    except LeaseError as exc:
        raise SwarmError(str(exc), status_code=409) from exc

    updated_run = db.get_swarm_run(run_id) or latest
    return {
        "run_id": run_id,
        "status": str(updated_run["status"]),
        "queued": queued,
        "control_id": ctrl_id,
    }


def _apply_cancel_to_db(
    repo_root: Path,
    cfg: RikaConfig,
    db: Database,
    run_id: str,
    lease_token: str,
) -> None:
    for task in db.list_swarm_tasks(run_id):
        if task["status"] != "FINISHED":
            db.update_swarm_task(
                int(task["id"]), status="CANCELLED", lease_token=lease_token
            )
    for att in db.list_swarm_task_attempts(run_id):
        if att["outcome"] == "RUNNING":
            db.finish_swarm_attempt(
                int(att["id"]),
                lease_token=lease_token,
                outcome="INTERRUPTED",
                error_detail=worktrees.bound_summary(
                    "Cancelled by user",
                    max_chars=cfg.budgets.swarm_feedback_max_chars,
                ),
            )
    now_str = _format_utc(_utc_now())
    db.update_swarm_run(
        run_id,
        status="CANCELLED",
        finished_at=now_str,
        stop_reason="Cancelled by user",
        lease_token=lease_token,
    )
    _write_swarm_board(repo_root, cfg, db, run_id, lease_token)


def cancel_swarm(repo_root: Path) -> dict[str, Any]:
    """Cancel a live or idle swarm run while preserving already-merged `FINISHED` tasks."""
    repo_path = Path(repo_root)

    def _idle_apply(
        db: Database, cfg: RikaConfig, run: dict[str, Any], ctrl_token: str
    ) -> dict[str, Any]:
        run_id = str(run["id"])
        _apply_cancel_to_db(repo_path, cfg, db, run_id, ctrl_token)
        ctrl_id = db.record_applied_swarm_control(run_id, "CANCEL", lease_token=ctrl_token)
        try:
            reconcile_swarm_git_recovery(
                repo_path,
                cfg,
                db,
                lease_token=ctrl_token,
                allow_cancelled=True,
                fast_teardown=True,
            )
        except LeaseError:
            raise
        except (SwarmError, worktrees.WorktreeOpError, OSError):
            pass
        return {
            "run_id": run_id,
            "status": "CANCELLED",
            "queued": False,
            "control_id": ctrl_id,
        }

    return _execute_control_with_idle_lease(
        repo_path,
        "CANCEL",
        live_result_fn=lambda run, ctrl_id: {
            "run_id": str(run["id"]),
            "status": str(run["status"]),
            "queued": True,
            "control_id": ctrl_id,
        },
        idle_apply_fn=_idle_apply,
    )


def inject_swarm_task(
    repo_root: Path,
    *,
    title: str,
    description: str = "",
    allowed_paths: list[str] | None = None,
    depends_on: list[str] | None = None,
    acceptance_criteria: list[str] | None = None,
    preferred_agent: str | None = None,
    priority: int = 100,
    task_key: str | None = None,
) -> dict[str, Any]:
    """Inject a new task into a live (queued `PENDING`) or idle (applied immediately) swarm run."""
    repo_path = Path(repo_root)
    raw_paths = ["*"] if allowed_paths is None else allowed_paths
    raw_key = (task_key.strip() if isinstance(task_key, str) else "") or f"inj-{secrets.token_hex(4)}"

    try:
        norm_paths = validate_allowed_paths(raw_paths)
        plan_task = SwarmPlanTask(
            key=raw_key,
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria or [],
            allowed_paths=norm_paths,
            depends_on=depends_on or [],
            preferred_agent=preferred_agent,
            priority=priority,
        )
    except (SwarmSchemaError, ValidationError, ValueError) as exc:
        raise SwarmError(f"Invalid task payload: {exc}", status_code=400) from exc

    payload: dict[str, Any] = {
        "task_key": plan_task.key,
        "title": plan_task.title,
        "description": plan_task.description,
        "acceptance_criteria": plan_task.acceptance_criteria,
        "allowed_paths": plan_task.allowed_paths,
        "depends_on": plan_task.depends_on,
        "preferred_agent": plan_task.preferred_agent,
        "priority": plan_task.priority,
    }

    def _precheck(_db: Database, cfg: RikaConfig, _run: dict[str, Any]) -> None:
        if plan_task.preferred_agent is not None and plan_task.preferred_agent not in cfg.agents:
            raise SwarmError(
                f"Unknown preferred_agent: {plan_task.preferred_agent!r}",
                status_code=400,
            )

    def _idle_apply(
        db: Database, cfg: RikaConfig, run: dict[str, Any], ctrl_token: str
    ) -> dict[str, Any]:
        run_id = str(run["id"])
        existing_tasks = db.list_swarm_tasks(run_id)
        try:
            _validate_dag_with_overlay(
                existing_tasks,
                new_task=payload,
                max_total_tasks=cfg.swarm.max_total_tasks,
            )
        except SwarmSchemaError as exc:
            raise SwarmError(str(exc), status_code=400) from exc

        inserted = db.upsert_swarm_tasks(
            run_id,
            new_tasks=[payload],
            updates=[],
            lease_token=ctrl_token,
            feedback_max_chars=cfg.budgets.swarm_feedback_max_chars,
        )
        db.update_swarm_run(run_id, orchestrator_session_id=None, lease_token=ctrl_token)
        task_row = inserted[0]
        ctrl_id = db.record_applied_swarm_control(
            run_id,
            "INJECT",
            task_id=int(task_row["id"]),
            payload=payload,
            lease_token=ctrl_token,
        )
        _write_swarm_board(repo_path, cfg, db, run_id, ctrl_token)
        return {
            "run_id": run_id,
            "queued": False,
            "control_id": ctrl_id,
            "task": task_row,
            "status": "APPLIED",
        }

    return _execute_control_with_idle_lease(
        repo_path,
        "INJECT",
        payload=payload,
        precheck_fn=_precheck,
        idle_apply_fn=_idle_apply,
    )


def _validate_edit_payload(
    *,
    title: Any,
    description: Any,
    allowed_paths: Any,
    depends_on: Any,
    acceptance_criteria: Any,
    preferred_agent: Any,
    priority: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if title is not _UNSET:
        if not isinstance(title, str) or not title.strip():
            raise SwarmError("Task title must be a non-empty string.", status_code=400)
        payload["title"] = title.strip()
    if description is not _UNSET:
        if not isinstance(description, str):
            raise SwarmError("Task description must be a string.", status_code=400)
        payload["description"] = description
    if allowed_paths is not _UNSET:
        try:
            payload["allowed_paths"] = validate_allowed_paths(allowed_paths)
        except SwarmSchemaError as exc:
            raise SwarmError(str(exc), status_code=400) from exc
    if depends_on is not _UNSET:
        if not isinstance(depends_on, list):
            raise SwarmError("depends_on must be a list of strings.", status_code=400)
        cleaned_deps: list[str] = []
        for item in depends_on:
            if not isinstance(item, str) or not item.strip():
                raise SwarmError("depends_on items must be non-empty strings.", status_code=400)
            cleaned_deps.append(item.strip())
        payload["depends_on"] = list(dict.fromkeys(cleaned_deps))
    if acceptance_criteria is not _UNSET:
        if not isinstance(acceptance_criteria, list):
            raise SwarmError("acceptance_criteria must be a list of strings.", status_code=400)
        cleaned_ac: list[str] = []
        for item in acceptance_criteria:
            if not isinstance(item, str):
                raise SwarmError("acceptance_criteria items must be strings.", status_code=400)
            if item.strip():
                cleaned_ac.append(item.strip())
        payload["acceptance_criteria"] = cleaned_ac
    if preferred_agent is not _UNSET:
        if preferred_agent is None:
            payload["preferred_agent"] = None
        elif isinstance(preferred_agent, str):
            cleaned_pa = preferred_agent.strip()
            payload["preferred_agent"] = cleaned_pa or None
        else:
            raise SwarmError("preferred_agent must be a string or None.", status_code=400)
    if priority is not _UNSET:
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise SwarmError("priority must be an integer.", status_code=400)
        payload["priority"] = int(priority)

    if not payload:
        raise SwarmError("At least one editable task field must be supplied.", status_code=400)
    return payload


def _assert_task_editable(task: dict[str, Any] | None, task_id: int) -> dict[str, Any]:
    if task is None:
        raise SwarmError(f"Swarm task {task_id} not found.", status_code=404)
    st = str(task["status"])
    if st in ("RUNNING", "VERIFYING", "FINISHED"):
        raise SwarmError(
            f"Cannot edit task {task_id} while status is {st}.",
            status_code=409,
        )
    if st not in _EDITABLE_TASK_STATUSES:
        raise SwarmError(
            f"Cannot edit task {task_id} in terminal status {st}.",
            status_code=400,
        )
    return task


def edit_swarm_task(
    repo_root: Path,
    task_id: int,
    *,
    title: Any = _UNSET,
    description: Any = _UNSET,
    allowed_paths: Any = _UNSET,
    depends_on: Any = _UNSET,
    acceptance_criteria: Any = _UNSET,
    preferred_agent: Any = _UNSET,
    priority: Any = _UNSET,
) -> dict[str, Any]:
    """Edit an idle task's fields without resetting `no_progress_count`."""
    repo_path = Path(repo_root)
    payload = _validate_edit_payload(
        title=title,
        description=description,
        allowed_paths=allowed_paths,
        depends_on=depends_on,
        acceptance_criteria=acceptance_criteria,
        preferred_agent=preferred_agent,
        priority=priority,
    )

    def _precheck(db: Database, cfg: RikaConfig, run: dict[str, Any]) -> None:
        run_id = str(run["id"])
        pa = payload.get("preferred_agent")
        if pa is not None and pa not in cfg.agents:
            raise SwarmError(f"Unknown preferred_agent: {pa!r}", status_code=400)
        _assert_task_editable(db.get_swarm_task(task_id, run_id), task_id)

    def _idle_apply(
        db: Database, cfg: RikaConfig, run: dict[str, Any], ctrl_token: str
    ) -> dict[str, Any]:
        run_id = str(run["id"])
        _assert_task_editable(db.get_swarm_task(task_id, run_id), task_id)
        if "depends_on" in payload:
            existing_tasks = db.list_swarm_tasks(run_id)
            try:
                _validate_dag_with_overlay(
                    existing_tasks,
                    replace_task_id=task_id,
                    replace_depends_on=payload["depends_on"],
                )
            except SwarmSchemaError as exc:
                raise SwarmError(str(exc), status_code=400) from exc

        updated = db.update_swarm_task(task_id, lease_token=ctrl_token, **payload)
        db.update_swarm_run(run_id, orchestrator_session_id=None, lease_token=ctrl_token)
        ctrl_id = db.record_applied_swarm_control(
            run_id,
            "EDIT",
            task_id=task_id,
            payload=payload,
            lease_token=ctrl_token,
        )
        _write_swarm_board(repo_path, cfg, db, run_id, ctrl_token)
        return {
            "run_id": run_id,
            "queued": False,
            "control_id": ctrl_id,
            "task": updated,
            "status": "APPLIED",
        }

    return _execute_control_with_idle_lease(
        repo_path,
        "EDIT",
        task_id=task_id,
        payload=payload,
        precheck_fn=_precheck,
        idle_apply_fn=_idle_apply,
    )


def _assert_task_overridable(task: dict[str, Any] | None, task_id: int) -> dict[str, Any]:
    if task is None:
        raise SwarmError(f"Swarm task {task_id} not found.", status_code=404)
    st = str(task["status"])
    if st in ("RUNNING", "VERIFYING"):
        raise SwarmError(
            f"Cannot override task {task_id} while status is {st}; pause --immediate or cancel first.",
            status_code=409,
        )
    if st == "FINISHED":
        raise SwarmError(
            "Cannot mutate merged FINISHED task; use inject for follow-up rework.",
            status_code=409,
        )
    return task


def _build_override_update_fields(
    task: dict[str, Any],
    *,
    to_status: str,
    reason: str | None,
    feedback_max_chars: int,
) -> dict[str, Any]:
    updates: dict[str, Any] = {"status": to_status}
    reason_clean = reason.strip() if isinstance(reason, str) and reason.strip() else ""
    existing_fb = str(task.get("last_feedback") or "").strip()

    if to_status == "FINISHED":
        updates["merged_commit"] = None
        updates["verifier_agent"] = None
        updates["cross_cli_verified"] = 0
        manual_note = f"[MANUAL: {reason_clean or 'Human override'}]"
        combined = f"{existing_fb}\n{manual_note}".strip() if existing_fb else manual_note
        updates["last_feedback"] = redact_secrets(combined)[: max(0, feedback_max_chars)]
    else:
        if to_status == "QUEUED" and task["status"] in ("REDO", "UNFINISHED", "INTERRUPTED"):
            updates["retry_count"] = 0
        if reason_clean:
            note = f"[OVERRIDE -> {to_status}: {reason_clean}]"
            combined = f"{existing_fb}\n{note}".strip() if existing_fb else note
            updates["last_feedback"] = redact_secrets(combined)[: max(0, feedback_max_chars)]
    return updates


def override_swarm_task(
    repo_root: Path,
    task_id: int,
    *,
    to_status: str,
    reason: str | None = None,
    approve_external: bool = False,
) -> dict[str, Any]:
    """Manually override a non-active, non-FINISHED swarm task's status."""
    repo_path = Path(repo_root)
    if to_status not in _ALLOWED_OVERRIDE_STATUSES:
        raise SwarmError(
            f"Invalid override status {to_status!r}; expected one of {sorted(_ALLOWED_OVERRIDE_STATUSES)}.",
            status_code=400,
        )
    if to_status == "FINISHED" and not approve_external:
        raise SwarmError(
            "Overriding a task to FINISHED requires approve_external=True.",
            status_code=400,
        )

    payload = {
        "to_status": to_status,
        "reason": reason,
        "approve_external": bool(approve_external),
    }

    def _precheck(db: Database, _cfg: RikaConfig, run: dict[str, Any]) -> None:
        _assert_task_overridable(db.get_swarm_task(task_id, str(run["id"])), task_id)

    def _idle_apply(
        db: Database, cfg: RikaConfig, run: dict[str, Any], ctrl_token: str
    ) -> dict[str, Any]:
        run_id = str(run["id"])
        task = _assert_task_overridable(db.get_swarm_task(task_id, run_id), task_id)
        updates = _build_override_update_fields(
            task,
            to_status=to_status,
            reason=reason,
            feedback_max_chars=cfg.budgets.swarm_feedback_max_chars,
        )
        updated = db.update_swarm_task(
            task_id,
            lease_token=ctrl_token,
            remediate=(to_status == "QUEUED"),
            **updates,
        )
        db.update_swarm_run(run_id, orchestrator_session_id=None, lease_token=ctrl_token)
        ctrl_id = db.record_applied_swarm_control(
            run_id,
            "OVERRIDE",
            task_id=task_id,
            payload=payload,
            lease_token=ctrl_token,
        )
        _write_swarm_board(repo_path, cfg, db, run_id, ctrl_token)
        return {
            "run_id": run_id,
            "queued": False,
            "control_id": ctrl_id,
            "task": updated,
            "status": "APPLIED",
        }

    return _execute_control_with_idle_lease(
        repo_path,
        "OVERRIDE",
        task_id=task_id,
        payload=payload,
        precheck_fn=_precheck,
        idle_apply_fn=_idle_apply,
    )


def update_swarm_config(
    repo_root: Path,
    *,
    orchestrator_agent: str | None = None,
    verifier_agent: str | None = None,
    max_concurrent_per_cli: int | None = None,
    max_total_workers: int | None = None,
    test_parallel: bool | None = None,
) -> dict[str, Any]:
    """Update `[swarm]` / `[bakeoff].test_parallel` settings in `.rika/config.toml` when not live."""
    if (
        orchestrator_agent is None
        and verifier_agent is None
        and max_concurrent_per_cli is None
        and max_total_workers is None
        and test_parallel is None
    ):
        raise SwarmError("At least one swarm config field must be provided.", status_code=400)

    for role_label, candidate in (
        ("orchestrator_agent", orchestrator_agent),
        ("verifier_agent", verifier_agent),
    ):
        if candidate is not None:
            if not isinstance(candidate, str):
                raise SwarmError(f"Invalid {role_label}: {candidate!r}", status_code=400)
            if candidate.lower() in ("health-check", "rika"):
                raise SwarmError(f"Agent name '{candidate}' is reserved.", status_code=400)

    if max_concurrent_per_cli is not None and (
        isinstance(max_concurrent_per_cli, bool)
        or not isinstance(max_concurrent_per_cli, int)
        or max_concurrent_per_cli < 1
        or max_concurrent_per_cli > MAX_CONCURRENT_PER_CLI_CAP
    ):
        raise SwarmError(
            f"max_concurrent_per_cli must be an integer between 1 and {MAX_CONCURRENT_PER_CLI_CAP}.",
            status_code=400,
        )

    if max_total_workers is not None and (
        isinstance(max_total_workers, bool)
        or not isinstance(max_total_workers, int)
        or max_total_workers < 1
        or max_total_workers > MAX_TOTAL_WORKERS_CAP
    ):
        raise SwarmError(
            f"max_total_workers must be an integer between 1 and {MAX_TOTAL_WORKERS_CAP}.",
            status_code=400,
        )

    if test_parallel is not None and not isinstance(test_parallel, bool):
        raise SwarmError("test_parallel must be a boolean.", status_code=400)

    _, rika_dir, _, db = _recover_and_open_domain(repo_root)
    latest = db.get_latest_swarm_run()
    if latest is not None and latest["status"] in _PREVENT_NEW_START_STATUSES:
        raise SwarmError(
            f"Cannot update swarm config while swarm run '{latest['id']}' is {latest['status']}.",
            status_code=409,
        )

    try:
        with db.lease_session(
            "swarm_ctrl",
            os.getpid(),
            get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        ):
            latest_inside = db.get_latest_swarm_run()
            if latest_inside is not None and latest_inside["status"] in _PREVENT_NEW_START_STATUSES:
                raise SwarmError(
                    f"Cannot update swarm config while swarm run '{latest_inside['id']}' is {latest_inside['status']}.",
                    status_code=409,
                )
            cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
            swarm_updates: dict[str, Any] = {}
            if orchestrator_agent is not None:
                if orchestrator_agent not in cfg.agents:
                    raise SwarmError(
                        f"Unknown orchestrator_agent: {orchestrator_agent!r}",
                        status_code=400,
                    )
                if not cfg.agents[orchestrator_agent].enabled:
                    raise SwarmError(
                        f"Orchestrator agent '{orchestrator_agent}' is disabled.",
                        status_code=400,
                    )
                swarm_updates["orchestrator_agent"] = orchestrator_agent
            if verifier_agent is not None:
                if verifier_agent not in cfg.agents:
                    raise SwarmError(
                        f"Unknown verifier_agent: {verifier_agent!r}",
                        status_code=400,
                    )
                if not cfg.agents[verifier_agent].enabled:
                    raise SwarmError(
                        f"Verifier agent '{verifier_agent}' is disabled.",
                        status_code=400,
                    )
                swarm_updates["verifier_agent"] = verifier_agent
            if max_concurrent_per_cli is not None:
                swarm_updates["max_concurrent_per_cli"] = int(max_concurrent_per_cli)
            if max_total_workers is not None:
                swarm_updates["max_total_workers"] = int(max_total_workers)

            updated_swarm = (
                cfg.swarm.model_copy(update=swarm_updates) if swarm_updates else cfg.swarm
            )
            updated_bakeoff = (
                cfg.bakeoff.model_copy(update={"test_parallel": bool(test_parallel)})
                if test_parallel is not None
                else cfg.bakeoff
            )
            updated_cfg = cfg.model_copy(
                update={"swarm": updated_swarm, "bakeoff": updated_bakeoff}
            )
            save_config(rika_dir, updated_cfg)
            return {
                **updated_swarm.model_dump(),
                "test_parallel": bool(updated_bakeoff.test_parallel),
            }
    except LeaseError as exc:
        raise SwarmError(f"Could not acquire control lease: {exc}", status_code=409) from exc


def promote_swarm(
    repo_root: Path,
    *,
    target_branch: str | None = None,
    merge: bool = False,
    allow_partial: bool = False,
) -> SwarmPromoteResult:
    """Validate Tier 1 checks in integration worktree and merge into `repo_root`'s target branch."""
    repo_root, rika_dir, _, db = _recover_and_open_domain(repo_root)
    try:
        with db.lease_session(
            "swarm_ctrl",
            os.getpid(),
            get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        ) as ctrl_token:
            cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
            run = db.get_latest_swarm_run()
            if run is None:
                raise SwarmError("No swarm run found to promote.", status_code=404)

            run_id = str(run["id"])
            status = str(run["status"])
            if status in _PREVENT_NEW_START_STATUSES:
                raise SwarmError(
                    f"Cannot promote while swarm run '{run_id}' is {status}.",
                    status_code=409,
                )
            if run.get("cleaned_at") is not None:
                raise SwarmError(
                    f"Swarm run '{run_id}' has already been cleaned.",
                    status_code=400,
                )
            if status != "COMPLETED" and not allow_partial:
                raise SwarmError(
                    f"Swarm run '{run_id}' is {status}; pass --allow-partial to promote finished tasks.",
                    status_code=400,
                )

            tasks = db.list_swarm_tasks(run_id)
            if not any(t["status"] == "FINISHED" for t in tasks):
                raise SwarmError(
                    f"Swarm run '{run_id}' has 0 FINISHED tasks to promote.",
                    status_code=400,
                )

            reconcile_swarm_git_recovery(repo_root, cfg, db, lease_token=ctrl_token)
            _, _, integration_wt = _resolve_validated_integration_wt(repo_root, cfg, run)
            _reset_git_worktree_clean(integration_wt, abort_ops=True)

            head_commit = worktrees.verify_git_repo_with_head(repo_root, error_cls=SwarmError)
            worktrees.check_working_tree_cleanliness(
                repo_root, head_commit, allow_dirty=False, error_cls=SwarmError
            )
            cur_proc = worktrees.run_git(repo_root, ["branch", "--show-current"])
            current_branch = cur_proc.stdout.strip() if cur_proc.returncode == 0 else ""
            if not current_branch:
                raise SwarmError(
                    "Repository HEAD is detached; checkout the target branch before promoting.",
                    status_code=400,
                )
            resolved_target = (
                target_branch.strip() if isinstance(target_branch, str) and target_branch.strip() else ""
            ) or str(run.get("base_branch") or "").strip()
            if not resolved_target:
                raise SwarmError(
                    "No target branch recorded; pass --branch explicitly.",
                    status_code=400,
                )
            if current_branch != resolved_target:
                raise SwarmError(
                    f"Repository is checked out on '{current_branch}', expected '{resolved_target}'; "
                    f"checkout '{resolved_target}' or pass --branch '{current_branch}'.",
                    status_code=400,
                )

            # Run optional bootstrap_cmd + Tier 1 checks inside integration_worktree
            slot_env = {**os.environ, "RIKA_AGENT_SLOT": "0", "RIKA_PORT_OFFSET": "0"}
            if cfg.bakeoff.bootstrap_cmd:
                ok_bs, _, bs_summary, _ = asyncio.run(
                    worktrees.run_single_check_step(
                        "bootstrap_cmd",
                        cfg.bakeoff.bootstrap_cmd,
                        cwd=integration_wt,
                        agent_name="rika",
                        stream_log_path=None,
                        timeout_sec=float(cfg.bakeoff.command_timeout_sec),
                        slot_env=slot_env,
                        db=db,
                        lease_token=ctrl_token,
                        command="swarm",
                        unset_env=("RIKA_NESTED",),
                        error_cls=SwarmError,
                    )
                )
                if not ok_bs:
                    _reset_git_worktree_clean(integration_wt)
                    raise SwarmError(
                        f"Pre-promote bootstrap_cmd failed in integration worktree: {bs_summary}",
                        status_code=400,
                    )

            tier1_status, _, tier1_summary, _ = asyncio.run(
                worktrees.run_verification_checks(
                    cwd=integration_wt,
                    agent_name="rika",
                    stream_log_path=None,
                    lint_cmd=cfg.bakeoff.lint_cmd,
                    test_cmd=cfg.bakeoff.test_cmd,
                    check_timeout_sec=float(cfg.bakeoff.command_timeout_sec),
                    slot_env=slot_env,
                    check_lock=None,
                    db=db,
                    lease_token=ctrl_token,
                    command="swarm",
                    error_cls=SwarmError,
                )
            )
            if tier1_status == "FAILED":
                _reset_git_worktree_clean(integration_wt)
                raise SwarmError(
                    f"Pre-promote Tier 1 checks failed in integration worktree: {tier1_summary}",
                    status_code=400,
                )
            _reset_git_worktree_clean(integration_wt)

            integration_branch = str(run["integration_branch"])
            strategy: Literal["ff-only", "merge"] = "merge" if merge else "ff-only"
            if not merge:
                ff_proc = worktrees.run_git(
                    repo_root, ["merge", "--ff-only", integration_branch]
                )
                if ff_proc.returncode != 0:
                    detail = ff_proc.stderr.strip() or ff_proc.stdout.strip() or f"exit={ff_proc.returncode}"
                    raise SwarmError(
                        f"Fast-forward merge from '{integration_branch}' into '{resolved_target}' failed "
                        f"(target branch moved ahead). Re-run with --merge to create a merge commit: {detail}",
                        status_code=409,
                    )
            else:
                merge_proc = worktrees.run_git(
                    repo_root,
                    [
                        "-c",
                        "user.name=Rika",
                        "-c",
                        "user.email=rika@local",
                        "merge",
                        "--no-edit",
                        "-m",
                        f"Merge swarm run {run_id} ({integration_branch})",
                        integration_branch,
                    ],
                )
                if merge_proc.returncode != 0:
                    detail = merge_proc.stderr.strip() or merge_proc.stdout.strip() or f"exit={merge_proc.returncode}"
                    git_dir = _resolve_worktree_git_dir(repo_root)
                    if git_dir is None or (git_dir / "MERGE_HEAD").exists():
                        abort_proc = worktrees.run_git(repo_root, ["merge", "--abort"])
                        if abort_proc.returncode != 0:
                            abort_detail = (
                                abort_proc.stderr.strip()
                                or abort_proc.stdout.strip()
                                or f"exit={abort_proc.returncode}"
                            )
                            detail = f"{detail}; merge --abort failed: {abort_detail}"
                    raise SwarmError(
                        f"Merge conflict promoting '{integration_branch}' into '{resolved_target}'; aborted cleanly: {detail}",
                        status_code=409,
                    )

            merged_head = worktrees.run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
            merged_commit = merged_head.stdout.strip()
            db.update_swarm_run(
                run_id,
                promoted_at=_format_utc(_utc_now()),
                lease_token=ctrl_token,
            )
            _write_swarm_board(repo_root, cfg, db, run_id, ctrl_token)
            return SwarmPromoteResult(
                run_id=run_id,
                target_branch=resolved_target,
                merged_commit=merged_commit,
                strategy=strategy,
            )
    except LeaseError as exc:
        raise SwarmError(f"Could not acquire control lease: {exc}", status_code=409) from exc


def _cleanup_swarm_branches(
    repo_root: Path,
    db_branches: list[str],
    warnings: list[str],
) -> int:
    """Delete only `rika/swarm/*` branches, never touching other `rika/*` branches."""
    current_branch: str | None = None
    git_branches: list[str] = []
    try:
        cur_proc = worktrees.run_git(repo_root, ["branch", "--show-current"])
        if cur_proc.returncode == 0:
            current_branch = cur_proc.stdout.strip() or None
        list_proc = worktrees.run_git(repo_root, ["branch", "--list", "rika/swarm/*"])
        if list_proc.returncode == 0:
            git_branches, star_branch = worktrees.parse_branch_list(list_proc.stdout)
            if current_branch is None:
                current_branch = star_branch
    except OSError as exc:
        warnings.append(f"Failed to list swarm git branches: {exc}")
        return 0

    candidates = list(dict.fromkeys([*db_branches, *git_branches]))
    removed_branches = 0
    for branch in candidates:
        if not branch.startswith("rika/swarm/"):
            continue
        if current_branch is not None and branch == current_branch:
            warnings.append(f"Skipped deleting currently checked-out swarm branch '{branch}'.")
            continue
        try:
            del_proc = worktrees.run_git(repo_root, ["branch", "-D", branch])
        except OSError as exc:
            warnings.append(f"Failed to delete swarm branch '{branch}': {exc}")
            continue
        if del_proc.returncode == 0:
            removed_branches += 1
        elif "not found" not in (del_proc.stderr or "").lower():
            detail = del_proc.stderr.strip() or del_proc.stdout.strip() or f"exit={del_proc.returncode}"
            warnings.append(f"Failed to delete swarm branch '{branch}': {detail}")
    return removed_branches


def clean_swarm(repo_root: Path) -> SwarmCleanSummary:
    """Remove swarm worktrees, `rika/swarm/*` branches, and `swarm_*` staging logs/dirs."""
    repo_root, rika_dir, _, db = _recover_and_open_domain(repo_root)
    try:
        with db.lease_session(
            "swarm_ctrl",
            os.getpid(),
            get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        ) as ctrl_token:
            cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
            warnings: list[str] = []

            with db.connect() as conn:
                runs = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM swarm_runs WHERE room_id = 'default' ORDER BY started_at ASC, rowid ASC"
                    ).fetchall()
                ]

            for run in runs:
                if run["status"] in _PREVENT_NEW_START_STATUSES:
                    raise SwarmError(
                        f"Cannot clean while swarm run '{run['id']}' is {run['status']}; pause or cancel it first.",
                        status_code=409,
                    )

            try:
                wt_base = get_worktree_root(repo_root, cfg.bakeoff.worktree_root)
            except (ValueError, OSError) as exc:
                raise SwarmError(str(exc), status_code=400) from exc

            removed_worktrees = 0
            removed_paths: set[str] = set()

            def _remove_wt_target(wt_path: Path, run_dir_name: str) -> None:
                nonlocal removed_worktrees
                key = os.path.normcase(os.path.abspath(str(wt_path)))
                if key in removed_paths:
                    return
                removed_paths.add(key)
                if is_link_or_junction(wt_path):
                    try:
                        wt_path.unlink()
                        removed_worktrees += 1
                    except OSError as exc:
                        warnings.append(f"Failed to remove symlinked worktree '{wt_path}': {exc}")
                    return
                if worktrees.remove_worktree_entry(
                    repo_root,
                    wt_path,
                    run_dir_name,
                    warnings,
                    run_git_fn=worktrees.run_git,
                ):
                    removed_worktrees += 1

            for run in runs:
                run_id = str(run["id"])
                swarm_dir = wt_base / f"swarm_{run_id}"
                if swarm_dir.is_dir() and not is_link_or_junction(swarm_dir):
                    for child in sorted(swarm_dir.iterdir()):
                        _remove_wt_target(child, f"swarm_{run_id}")
                raw_int = str(run.get("integration_worktree") or "").strip()
                if raw_int:
                    int_path = Path(raw_int)
                    try:
                        worktrees.ensure_within_root(
                            int_path, wt_base, "Integration worktree", error_cls=SwarmError
                        )
                        _remove_wt_target(int_path, f"swarm_{run_id}")
                    except SwarmError:
                        pass
                for att in db.list_swarm_task_attempts(run_id):
                    raw_att = str(att.get("worktree_path") or "").strip()
                    if not raw_att:
                        continue
                    att_path = Path(raw_att)
                    try:
                        worktrees.ensure_within_root(
                            att_path, wt_base, "Worker worktree", error_cls=SwarmError
                        )
                        _remove_wt_target(att_path, f"swarm_{run_id}")
                    except SwarmError:
                        pass

            if wt_base.is_dir() and not is_link_or_junction(wt_base):
                for entry in sorted(wt_base.iterdir()):
                    if entry.name.startswith("swarm_") and entry.is_dir() and not is_link_or_junction(entry):
                        for child in sorted(entry.iterdir()):
                            _remove_wt_target(child, entry.name)
                        try:
                            if entry.is_dir() and not any(entry.iterdir()):
                                entry.rmdir()
                        except OSError:
                            pass

            worktrees.run_git(repo_root, ["worktree", "prune"])

            # Delete ONLY `rika/swarm/*` branches (never non-swarm `rika/*` branches)
            removed_branches = _cleanup_swarm_branches(
                repo_root,
                [
                    str(run["integration_branch"])
                    for run in runs
                    if str(run.get("integration_branch") or "").startswith("rika/swarm/")
                ],
                warnings,
            )

            # Remove `swarm_*` staging stream logs and staging directories
            pruned_logs = 0
            staging_root = get_staging_root(repo_root)
            streams_dir = staging_root / "streams"
            if streams_dir.is_dir() and not is_link_or_junction(streams_dir):
                for item in sorted(streams_dir.glob("swarm_*.ndjson")):
                    if is_link_or_junction(item) or item.is_file():
                        try:
                            worktrees._unlink_symlink_or_junction(item)
                            pruned_logs += 1
                        except OSError as exc:
                            warnings.append(f"Failed to remove swarm stream log '{item}': {exc}")
            if staging_root.is_dir() and not is_link_or_junction(staging_root):
                for entry in sorted(staging_root.iterdir()):
                    if not entry.name.startswith("swarm_"):
                        continue
                    if is_link_or_junction(entry):
                        try:
                            worktrees._unlink_symlink_or_junction(entry)
                            pruned_logs += 1
                        except OSError as exc:
                            warnings.append(f"Failed to remove symlinked swarm staging entry '{entry}': {exc}")
                        continue
                    if entry.is_dir():
                        try:
                            shutil.rmtree(entry, ignore_errors=False)
                            pruned_logs += 1
                        except OSError:
                            shutil.rmtree(entry, ignore_errors=True)
                            if entry.exists():
                                warnings.append(f"Failed to remove swarm staging dir '{entry}'")
                            else:
                                pruned_logs += 1

            now_str = _format_utc(_utc_now())
            cleaned_runs = 0
            for run in runs:
                run_id = str(run["id"])
                fields: dict[str, Any] = {}
                if run["status"] in ("PAUSED", "INTERRUPTED"):
                    for task in db.list_swarm_tasks(run_id):
                        if task["status"] != "FINISHED":
                            db.update_swarm_task(
                                int(task["id"]), status="CANCELLED", lease_token=ctrl_token
                            )
                    fields["status"] = "CANCELLED"
                    fields["finished_at"] = run.get("finished_at") or now_str
                    fields["stop_reason"] = run.get("stop_reason") or "Cleaned by user"
                if run.get("cleaned_at") is None:
                    fields["cleaned_at"] = now_str
                    cleaned_runs += 1
                if fields:
                    db.update_swarm_run(run_id, lease_token=ctrl_token, **fields)

            latest = db.get_latest_swarm_run()
            if latest is not None:
                _write_swarm_board(repo_root, cfg, db, str(latest["id"]), ctrl_token)

            return SwarmCleanSummary(
                removed_worktrees=removed_worktrees,
                removed_branches=removed_branches,
                pruned_logs=pruned_logs,
                cleaned_runs=cleaned_runs,
                warnings=warnings,
            )
    except LeaseError as exc:
        raise SwarmError(f"Could not acquire control lease: {exc}", status_code=409) from exc


async def _run_adapter_turn(
    adapter: BaseAdapter,
    *,
    executable: str,
    agent_name: str,
    prompt: str,
    cwd: Path,
    staging_dir: Path,
    stream_log_path: Path,
    mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
    session_id: str | None,
    timeout_sec: int,
    env: dict[str, str] | None,
    db: Database,
    lease_token: str,
    task_id: int | None,
    role: RoleType,
    on_event: Callable[[StreamEvent], None] | None,
) -> TurnResult:
    """Invoke `adapter.run_turn` with conditional `task_id`/`role` and `StreamEvent` backfill."""
    tracker = worktrees.ProcessTracker(
        db,
        executable=executable,
        agent_name=agent_name,
        command="swarm",
        lease_token=lease_token,
        task_id=task_id,
        role=role,
    )

    def _wrapped_on_event(ev: StreamEvent) -> None:
        if on_event is None:
            return
        updates: dict[str, Any] = {}
        if ev.task_id is None and task_id is not None:
            updates["task_id"] = task_id
        if ev.role is None:
            updates["role"] = role
        patched = ev.model_copy(update=updates) if updates else ev
        on_event(patched)

    call_kwargs: dict[str, Any] = {
        "prompt": prompt,
        "cwd": cwd,
        "staging_dir": staging_dir,
        "stream_log_path": stream_log_path,
        "mode": mode,
        "session_id": session_id,
        "timeout_sec": timeout_sec,
        "env": env,
        "on_event": _wrapped_on_event if on_event is not None else None,
        "on_spawn": tracker.on_spawn,
        "task_id": task_id,
        "role": role,
    }
    try:
        try:
            sig = inspect.signature(adapter.run_turn)
            params = sig.parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            filtered = (
                call_kwargs
                if has_var_kw
                else {k: v for k, v in call_kwargs.items() if k in params}
            )
        except (TypeError, ValueError):
            filtered = call_kwargs
        return await adapter.run_turn(**filtered)
    finally:
        tracker.unregister()


def _format_lifecycle_detail(
    role: RoleType,
    stage: str,
    *,
    status: str | None = None,
) -> str:
    if status:
        return f"{role.title()} {stage}: {status}"[:120]
    return f"{role.title()} {stage}"[:120]


def _consume_task_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        try:
            task.exception()
        except BaseException:
            pass


def _build_task_handoff_context(
    task: dict[str, Any],
    all_tasks: list[dict[str, Any]],
    *,
    budget: int,
) -> str:
    """Build bounded handoff context from immediate `FINISHED` `depends_on` upstreams."""
    if budget <= 0:
        return ""

    raw_deps = [str(d).strip() for d in (task.get("depends_on") or []) if str(d).strip()]
    if not raw_deps:
        return ""
    deps = list(dict.fromkeys(raw_deps))
    tasks_by_key = {str(t.get("task_key") or ""): t for t in all_tasks}

    candidates: list[tuple[int, int, str]] = []
    for decl_idx, dep_key in enumerate(deps):
        up = tasks_by_key.get(dep_key)
        if up is None or str(up.get("status")) != "FINISHED":
            continue
        raw_handoff = str(up.get("handoff_md") or "").strip()
        if raw_handoff:
            block = raw_handoff
        else:
            is_manual_override = (
                up.get("merged_commit") is None
                or "[MANUAL:" in str(up.get("last_feedback") or "")
            )
            if is_manual_override:
                title = str(up.get("title") or "").strip()
                header = f"- Upstream `{dep_key}`" + (f" ({title})" if title else "") + ":"
                block = f"{header}\n  - {_MANUAL_OVERRIDE_HANDOFF_NOTE}"
            else:
                block = compile_task_handoff_md(
                    up,
                    "",
                    verifier_summary=str(up.get("last_feedback") or ""),
                )
        if block:
            candidates.append((decl_idx, int(up.get("id") or 0), block))

    if not candidates:
        return ""

    by_newest = sorted(candidates, key=lambda item: (-item[1], item[0]))
    selected: list[tuple[int, int, str]] = []
    used_len = 0
    for item in by_newest:
        sep = 2 if selected else 0
        if used_len + sep + len(item[2]) <= budget:
            selected.append(item)
            used_len += sep + len(item[2])

    selected.sort(key=lambda item: item[0])
    rendered = "\n\n".join(item[2] for item in selected)
    omitted = len(candidates) - len(selected)
    if omitted > 0:
        note = f"... ({omitted} upstream handoff(s) omitted due to budget)"
        with_note = f"{rendered}\n\n{note}" if rendered else note
        if len(with_note) <= budget:
            rendered = with_note
        elif not rendered:
            rendered = _truncate_unicode_safe(note, budget)

    if len(rendered) > budget:
        rendered = _truncate_unicode_safe(rendered, budget)
    return rendered


class _SwarmRuntime:
    """In-memory coordinator state for one `execute_swarm_coordinator` invocation."""

    def __init__(
        self,
        *,
        repo_root: Path,
        rika_dir: Path,
        real_rika: Path,
        cfg: RikaConfig,
        db: Database,
        run_id: str,
        lease_token: str,
        wake_event: asyncio.Event,
        on_event: Callable[[StreamEvent], None] | None,
    ) -> None:
        self.repo_root = repo_root
        self.rika_dir = rika_dir
        self.real_rika = real_rika
        self.cfg = cfg
        self.db = db
        self.run_id = run_id
        self.lease_token = lease_token
        self.wake_event = wake_event
        self.on_event = on_event

        run = db.get_swarm_run(run_id)
        if run is None:
            raise SwarmError(f"Swarm run not found: {run_id}", status_code=404)

        self.run_base_commit = str(run.get("base_commit") or "")
        self.wt_base, self.swarm_wt_root, self.integration_wt = _resolve_validated_integration_wt(
            repo_root, cfg, run
        )
        self.staging_root = get_staging_root(repo_root)
        self.streams_dir = self.staging_root / "streams"
        self.streams_dir.mkdir(parents=True, exist_ok=True)
        self.run_staging_dir = self.staging_root / f"swarm_{run_id}"
        self.run_staging_dir.mkdir(parents=True, exist_ok=True)

        enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
        self.adapters = worktrees.prepare_ready_adapters(
            cfg, enabled_agents, error_cls=SwarmError
        )
        self.effective_per_cli_cap: int = max(
            1, min(int(self.cfg.swarm.max_concurrent_per_cli), MAX_CONCURRENT_PER_CLI_CAP)
        )
        self.cli_semaphores: dict[str, asyncio.Semaphore] = {
            name: asyncio.Semaphore(self.effective_per_cli_cap)
            for name in cfg.agents
        }
        self.active_cli_counts: dict[str, int] = {name: 0 for name in cfg.agents}
        self.cli_dispatch_counts: dict[str, int] = {name: 0 for name in cfg.agents}
        for att in self.db.list_swarm_task_attempts(self.run_id):
            worker = str(att.get("worker_agent") or "").strip()
            if not worker or str(att.get("outcome") or "").upper() == "RATE_LIMITED":
                continue
            self.cli_dispatch_counts[worker] = self.cli_dispatch_counts.get(worker, 0) + 1

        self.cli_consecutive_worker_errors: dict[str, int] = {
            name: 0 for name in cfg.agents
        }
        self.run_excluded_workers: set[str] = set()
        self.cli_consecutive_verifier_errors: dict[str, int] = {
            name: 0 for name in cfg.agents
        }
        self.run_excluded_verifiers: set[str] = set()
        self._last_dispatch_saw_ready: bool = False
        self.cli_avail_event: asyncio.Event = asyncio.Event()

        max_workers = max(1, min(int(run["max_total_workers"]), MAX_TOTAL_WORKERS_CAP))
        self.slot_queue: asyncio.Queue[int] = asyncio.Queue()
        for slot in range(max_workers):
            self.slot_queue.put_nowait(slot)

        self.merge_lock = asyncio.Lock()
        self.worktree_lock = asyncio.Lock()
        self.check_lock: asyncio.Lock | None = (
            None if cfg.bakeoff.test_parallel else asyncio.Lock()
        )
        self.wall_start = time.monotonic()

        self.total_llm_turns = int(run["total_llm_turns"])
        self.cycle_count = int(run["cycle_count"])
        self.no_progress_count = int(run["no_progress_count"])
        self.scope_grace_used = int(run.get("scope_grace_used", 0))
        self.cycle_merged_count = 0
        self.cycle_dispatched = False
        self.cycle_scope_escalated = False
        self.orch_failure_context: str | None = None

        self.active_worker_tasks: dict[asyncio.Task[None], int] = {}
        self.abort_mode: Literal["PAUSE_IMMEDIATE", "CANCEL"] | None = None
        self.abort_ctrl_id: int | None = None
        self._aborted_cleanup = False
        self.limit_interrupted_reason: str | None = None
        self.heartbeat_task: asyncio.Task[None] | None = None
        self.teardown_start: float | None = None
        self.worker_drain_timed_out: bool = False
        self.teardown_cancelled: bool = False

    def _effective_worker_agents(self) -> list[str]:
        enabled = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        if not enabled:
            return []
        return [name for name in enabled if name not in self.run_excluded_workers] or enabled

    def _bound_error_detail(self, detail: str | None) -> str | None:
        if detail is None:
            return None
        stripped = detail.strip()
        if not stripped:
            return None
        return worktrees.bound_summary(
            stripped, max_chars=self.cfg.budgets.swarm_feedback_max_chars
        )

    def _latch_aborted_cleanup(self) -> None:
        self._aborted_cleanup = True
        self.cli_avail_event.set()

    def _decrement_active_cli_count(self, agent_name: str) -> None:
        self.active_cli_counts[agent_name] = max(
            0, self.active_cli_counts.get(agent_name, 1) - 1
        )
        self.cli_avail_event.set()

    def _record_worker_dispatch(self, worker_agent: str) -> None:
        self.cli_dispatch_counts[worker_agent] = (
            self.cli_dispatch_counts.get(worker_agent, 0) + 1
        )

    def _record_role_turn_success(
        self, role: Literal["worker", "verifier"], agent_name: str
    ) -> None:
        if role == "worker":
            self.cli_consecutive_worker_errors[agent_name] = 0
        else:
            self.cli_consecutive_verifier_errors[agent_name] = 0

    def _record_role_turn_error(
        self, role: Literal["worker", "verifier"], agent_name: str
    ) -> None:
        enabled = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        if role == "worker":
            err_map = self.cli_consecutive_worker_errors
            excluded_set = self.run_excluded_workers
        else:
            err_map = self.cli_consecutive_verifier_errors
            excluded_set = self.run_excluded_verifiers

        err_map[agent_name] = err_map.get(agent_name, 0) + 1
        if err_map[agent_name] >= 2:
            if any(name != agent_name and name not in excluded_set for name in enabled):
                excluded_set.add(agent_name)

    async def _auto_heal_stale_error_agents(self) -> None:
        """Probe enabled `ERROR` agents (zero-token `smoke=False`) and reset healthy ones."""
        enabled = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        stale_targets: list[str] = []
        for name in enabled:
            health = self.db.get_agent_health(name)
            if (
                str(health.get("status") or "").upper() == "ERROR"
                and health.get("cooldown_until") is None
            ):
                stale_targets.append(name)
        if not stale_targets:
            return

        async def _heal_one(agent_name: str) -> None:
            try:
                adapter, _ = self._get_adapter_tuple(agent_name)
                res = await adapter.check_health(smoke=False)
            except (ValueError, OSError, SwarmError):
                return
            if (
                not self._is_teardown_active()
                and res.found is True
                and res.authenticated is True
            ):
                self.db.clear_cooldown(agent_name, lease_token=self.lease_token)

        await asyncio.gather(*(_heal_one(name) for name in stale_targets))

    def _is_teardown_active(self) -> bool:
        return (
            self.abort_mode is not None
            or self._aborted_cleanup
            or (self.heartbeat_task is not None and self.heartbeat_task.done())
        )

    async def _cancel_and_drain_workers(
        self, *, timeout: float = 0.25
    ) -> tuple[bool, bool]:
        """Cancel active worker tasks and drain up to `timeout`s; return `(timed_out, cancelled)`."""
        pending_workers: list[asyncio.Task[Any]] = []
        for task in list(self.active_worker_tasks):
            if task.done():
                _consume_task_exception(task)
            else:
                task.cancel()
                pending_workers.append(task)
        if not pending_workers:
            return False, False
        try:
            done_w, pending_w = await asyncio.wait(pending_workers, timeout=timeout)
        except asyncio.CancelledError:
            for task in pending_workers:
                if task.done():
                    _consume_task_exception(task)
                else:
                    task.add_done_callback(_consume_task_exception)
            return False, True
        for task in done_w:
            _consume_task_exception(task)
        if pending_w:
            for task in pending_w:
                task.add_done_callback(_consume_task_exception)
            return True, False
        return False, False

    def _remaining_wall_sec(self) -> float:
        return float(self.cfg.swarm.max_wall_time_sec) - (time.monotonic() - self.wall_start)

    def _can_spend_llm_turn(self) -> tuple[bool, str | None]:
        if self.total_llm_turns >= self.cfg.swarm.max_total_llm_turns:
            return False, f"Reached max_total_llm_turns ({self.cfg.swarm.max_total_llm_turns})"
        if self._remaining_wall_sec() <= 0.0:
            return False, f"Reached max_wall_time_sec ({self.cfg.swarm.max_wall_time_sec}s)"
        return True, None

    def _reserve_llm_turn(self) -> tuple[bool, str | None]:
        ok, reason = self._can_spend_llm_turn()
        if not ok:
            self.limit_interrupted_reason = reason
            return False, reason
        self.total_llm_turns += 1
        self.db.update_swarm_run(
            self.run_id,
            total_llm_turns=self.total_llm_turns,
            lease_token=self.lease_token,
        )
        return True, None

    def _emit_event(
        self,
        *,
        stream_log_path: Path | None,
        agent_name: str,
        kind: Literal["stdout", "stderr", "status", "tool"] = "status",
        text: str,
        activity: Any = None,
        detail: str | None = None,
        sub_activity: str | None = None,
        task_id: int | None = None,
        role: RoleType | None = None,
    ) -> None:
        worktrees.emit_lifecycle_event(
            stream_log_path=stream_log_path,
            agent_name=agent_name,
            kind=kind,
            text=text,
            activity=activity,
            detail=detail,
            sub_activity=sub_activity,
            task_id=task_id,
            role=role,
            on_event=self.on_event,
        )

    def _write_board(self) -> None:
        _write_swarm_board(self.repo_root, self.cfg, self.db, self.run_id, self.lease_token)

    def _read_decisions_md(self) -> str:
        try:
            return queries.read_contained_text(
                self.rika_dir / "DECISIONS.md",
                self.real_rika,
                missing_is_ok=True,
                redact=True,
            )
        except queries.QueryError:
            return ""

    def _read_task_diff_text(self, rel_diff: str | None) -> str:
        if not rel_diff:
            return ""
        try:
            artifacts_dir = self.rika_dir / "artifacts"
            if not artifacts_dir.is_dir():
                return ""
            return queries.read_contained_text(
                self.repo_root / rel_diff,
                artifacts_dir,
                missing_is_ok=True,
                redact=True,
            )
        except (queries.QueryError, OSError):
            return ""

    def _get_adapter_tuple(self, agent_name: str) -> tuple[BaseAdapter, str]:
        pair = self.adapters.get(agent_name)
        if pair is None:
            pair = worktrees.prepare_ready_adapters(
                self.cfg, [agent_name], error_cls=SwarmError
            )[agent_name]
            self.adapters[agent_name] = pair
        return pair

    async def _reap_active_swarm_subprocesses(self) -> None:
        rows = self.db.list_active_processes()
        targets = [
            row
            for row in rows
            if row.get("command") == "swarm"
            or str(row.get("command") or "").startswith("swarm:")
        ]
        if not targets:
            return

        async def _reap_one(row: dict[str, Any]) -> None:
            pid = int(row["pid"])
            pgid = row.get("pgid")
            pct = row.get("process_create_time")
            reaped = await asyncio.to_thread(reap_process_tree, pid, pgid, pct)
            try:
                self.db.unregister_process(pid, lease_token=self.lease_token)
            except LeaseError:
                if reaped or not await asyncio.to_thread(is_process_alive, pid, pct):
                    try:
                        self.db.unregister_process(pid, lease_token=None)
                    except sqlite3.Error:
                        pass
            except sqlite3.Error:
                pass

        await asyncio.gather(*(_reap_one(row) for row in targets), return_exceptions=True)

    def _apply_pending_inject(self, ctrl: dict[str, Any]) -> None:
        ctrl_id = int(ctrl["id"])
        payload = dict(ctrl.get("payload") or {})
        try:
            norm_paths = validate_allowed_paths(payload.get("allowed_paths") or ["*"])
            plan_task = SwarmPlanTask(
                key=str(payload.get("task_key") or f"inj-{secrets.token_hex(4)}"),
                title=str(payload.get("title") or ""),
                description=str(payload.get("description") or ""),
                acceptance_criteria=list(payload.get("acceptance_criteria") or []),
                allowed_paths=norm_paths,
                depends_on=list(payload.get("depends_on") or []),
                preferred_agent=payload.get("preferred_agent"),
                priority=int(payload.get("priority", 100)),
            )
            task_dict = {
                "task_key": plan_task.key,
                "title": plan_task.title,
                "description": plan_task.description,
                "acceptance_criteria": plan_task.acceptance_criteria,
                "allowed_paths": plan_task.allowed_paths,
                "depends_on": plan_task.depends_on,
                "preferred_agent": plan_task.preferred_agent,
                "priority": plan_task.priority,
            }
            if (
                plan_task.preferred_agent is not None
                and plan_task.preferred_agent not in self.cfg.agents
            ):
                raise SwarmSchemaError(
                    f"Unknown preferred_agent: {plan_task.preferred_agent!r}"
                )
            existing = self.db.list_swarm_tasks(self.run_id)
            _validate_dag_with_overlay(
                existing,
                new_task=task_dict,
                max_total_tasks=self.cfg.swarm.max_total_tasks,
            )
            self.db.upsert_swarm_tasks(
                self.run_id,
                new_tasks=[task_dict],
                updates=[],
                lease_token=self.lease_token,
                feedback_max_chars=self.cfg.budgets.swarm_feedback_max_chars,
            )
            self.db.update_swarm_run(
                self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
            )
            self.db.resolve_swarm_control(
                ctrl_id, "APPLIED", lease_token=self.lease_token
            )
            self._write_board()
        except (SwarmSchemaError, ValidationError, ValueError, sqlite3.Error) as exc:
            self.db.resolve_swarm_control(
                ctrl_id,
                "REJECTED",
                error_detail=str(exc),
                lease_token=self.lease_token,
            )

    def _apply_pending_edit(self, ctrl: dict[str, Any]) -> None:
        ctrl_id = int(ctrl["id"])
        task_id = ctrl.get("task_id")
        payload = dict(ctrl.get("payload") or {})
        try:
            if task_id is None:
                raise SwarmSchemaError("EDIT control missing task_id")
            task = self.db.get_swarm_task(int(task_id), self.run_id)
            _assert_task_editable(task, int(task_id))
            if "allowed_paths" in payload:
                payload["allowed_paths"] = validate_allowed_paths(payload["allowed_paths"])
            if "depends_on" in payload:
                _validate_dag_with_overlay(
                    self.db.list_swarm_tasks(self.run_id),
                    replace_task_id=int(task_id),
                    replace_depends_on=payload["depends_on"],
                )
            self.db.update_swarm_task(
                int(task_id), lease_token=self.lease_token, **payload
            )
            self.db.update_swarm_run(
                self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
            )
            self.db.resolve_swarm_control(
                ctrl_id, "APPLIED", lease_token=self.lease_token
            )
            self._write_board()
        except (SwarmError, SwarmSchemaError, ValueError, sqlite3.Error) as exc:
            self.db.resolve_swarm_control(
                ctrl_id,
                "REJECTED",
                error_detail=str(exc),
                lease_token=self.lease_token,
            )

    def _apply_pending_override(self, ctrl: dict[str, Any]) -> None:
        ctrl_id = int(ctrl["id"])
        task_id = ctrl.get("task_id")
        payload = dict(ctrl.get("payload") or {})
        try:
            if task_id is None:
                raise SwarmSchemaError("OVERRIDE control missing task_id")
            task = _assert_task_overridable(
                self.db.get_swarm_task(int(task_id), self.run_id), int(task_id)
            )
            to_status = str(payload.get("to_status") or "")
            if to_status not in _ALLOWED_OVERRIDE_STATUSES:
                raise SwarmSchemaError(f"Invalid override status: {to_status!r}")
            approve_external = bool(payload.get("approve_external", False))
            if to_status == "FINISHED" and not approve_external:
                raise SwarmSchemaError("OVERRIDE to FINISHED requires approve_external=True")
            updates = _build_override_update_fields(
                task,
                to_status=to_status,
                reason=payload.get("reason"),
                feedback_max_chars=self.cfg.budgets.swarm_feedback_max_chars,
            )
            self.db.update_swarm_task(
                int(task_id),
                lease_token=self.lease_token,
                remediate=(to_status == "QUEUED"),
                **updates,
            )
            self.db.update_swarm_run(
                self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
            )
            self.db.resolve_swarm_control(
                ctrl_id, "APPLIED", lease_token=self.lease_token
            )
            self._write_board()
        except (SwarmError, SwarmSchemaError, ValueError, sqlite3.Error) as exc:
            self.db.resolve_swarm_control(
                ctrl_id,
                "REJECTED",
                error_detail=str(exc),
                lease_token=self.lease_token,
            )

    def _has_abort_control(self) -> bool:
        return any(
            str(ctrl.get("command")) in ("CANCEL", "PAUSE_IMMEDIATE")
            for ctrl in self.db.list_pending_swarm_controls(self.run_id)
        )

    def _process_pending_controls(self) -> None:
        """Process all `PENDING` controls in FIFO order, latching `abort_mode` on cancel/immediate."""
        self.wake_event.clear()
        pending = self.db.list_pending_swarm_controls(self.run_id)
        for ctrl in pending:
            ctrl_id = int(ctrl["id"])
            cmd = str(ctrl["command"])
            if cmd == "PAUSE":
                # PAUSE status (`PAUSING`) was set atomically by submit_swarm_control
                self.db.resolve_swarm_control(
                    ctrl_id, "APPLIED", lease_token=self.lease_token
                )
            elif cmd == "PAUSE_IMMEDIATE":
                if self.abort_mode != "CANCEL":
                    self.abort_mode = "PAUSE_IMMEDIATE"
                    self.abort_ctrl_id = ctrl_id
                    self._latch_aborted_cleanup()
                else:
                    self.db.resolve_swarm_control(
                        ctrl_id,
                        "REJECTED",
                        error_detail="Superseded by CANCEL",
                        lease_token=self.lease_token,
                    )
            elif cmd == "CANCEL":
                self.abort_mode = "CANCEL"
                self.abort_ctrl_id = ctrl_id
                self._latch_aborted_cleanup()
            elif cmd == "INJECT":
                self._apply_pending_inject(ctrl)
            elif cmd == "EDIT":
                self._apply_pending_edit(ctrl)
            elif cmd == "OVERRIDE":
                self._apply_pending_override(ctrl)
            else:
                self.db.resolve_swarm_control(
                    ctrl_id,
                    "REJECTED",
                    error_detail=f"Unsupported command {cmd!r}",
                    lease_token=self.lease_token,
                )

    async def _abort_and_finalize(self) -> SwarmRunSummary:
        """Cancel active tasks, reap PIDs boundedly, persist DB first, then best-effort git recovery."""
        mode = self.abort_mode or "PAUSE_IMMEDIATE"
        self._latch_aborted_cleanup()

        # 1. Cancel remaining worker/verifier asyncio tasks (bounded drain)
        _, drain_cancelled = await self._cancel_and_drain_workers(timeout=0.25)
        if drain_cancelled:
            raise asyncio.CancelledError()

        # 2. Reap any lingering swarm subprocesses in parallel (bounded)
        try:
            await asyncio.wait_for(self._reap_active_swarm_subprocesses(), timeout=0.25)
        except TimeoutError:
            pass

        # 3. Persist SQLite terminal state + controls BEFORE best-effort git recovery
        if mode == "CANCEL":
            _apply_cancel_to_db(
                self.repo_root, self.cfg, self.db, self.run_id, self.lease_token
            )
            detail_msg = "Run cancelled"
        else:
            for task in self.db.list_swarm_tasks(self.run_id):
                if task["status"] in ("RUNNING", "VERIFYING"):
                    self.db.update_swarm_task(
                        int(task["id"]), status="INTERRUPTED", lease_token=self.lease_token
                    )
            for att in self.db.list_swarm_task_attempts(self.run_id):
                if att["outcome"] == "RUNNING":
                    self.db.finish_swarm_attempt(
                        int(att["id"]),
                        lease_token=self.lease_token,
                        outcome="INTERRUPTED",
                        error_detail=self._bound_error_detail("Paused immediately by user"),
                    )
            self.db.update_swarm_run(
                self.run_id,
                status="INTERRUPTED",
                stop_reason="Paused immediately by user",
                lease_token=self.lease_token,
            )
            self._write_board()
            detail_msg = "Paused immediately"

        if self.abort_ctrl_id is not None:
            self.db.resolve_swarm_control(
                self.abort_ctrl_id, "APPLIED", lease_token=self.lease_token
            )
        for rem in self.db.list_pending_swarm_controls(self.run_id):
            self.db.resolve_swarm_control(
                int(rem["id"]),
                "REJECTED",
                error_detail=detail_msg,
                lease_token=self.lease_token,
            )

        # 4. Best-effort git recovery after DB terminal state is durable
        try:
            reconcile_swarm_git_recovery(
                self.repo_root,
                self.cfg,
                self.db,
                lease_token=self.lease_token,
                allow_cancelled=(mode == "CANCEL"),
                fast_teardown=True,
            )
        except LeaseError:
            raise
        except (SwarmError, worktrees.WorktreeOpError, OSError):
            pass

        run_row = self.db.get_swarm_run(self.run_id)
        assert run_row is not None
        tasks = self.db.list_swarm_tasks(self.run_id)
        return _build_run_summary(run_row, tasks)

    async def _finalize_interrupted(self, reason: str) -> SwarmRunSummary:
        """Mark active tasks/attempts `INTERRUPTED` first, then best-effort git recovery."""
        self._latch_aborted_cleanup()
        _, drain_cancelled = await self._cancel_and_drain_workers(timeout=0.25)
        if drain_cancelled:
            raise asyncio.CancelledError()

        try:
            await asyncio.wait_for(self._reap_active_swarm_subprocesses(), timeout=0.25)
        except TimeoutError:
            pass

        for task in self.db.list_swarm_tasks(self.run_id):
            if task["status"] in ("RUNNING", "VERIFYING"):
                self.db.update_swarm_task(
                    int(task["id"]), status="INTERRUPTED", lease_token=self.lease_token
                )
        for att in self.db.list_swarm_task_attempts(self.run_id):
            if att["outcome"] == "RUNNING":
                self.db.finish_swarm_attempt(
                    int(att["id"]),
                    lease_token=self.lease_token,
                    outcome="INTERRUPTED",
                    error_detail=self._bound_error_detail(reason),
                )
        self.db.update_swarm_run(
            self.run_id,
            status="INTERRUPTED",
            stop_reason=reason,
            lease_token=self.lease_token,
        )
        self._write_board()

        try:
            reconcile_swarm_git_recovery(
                self.repo_root,
                self.cfg,
                self.db,
                lease_token=self.lease_token,
                fast_teardown=True,
            )
        except LeaseError:
            raise
        except (SwarmError, worktrees.WorktreeOpError, OSError):
            pass

        run_row = self.db.get_swarm_run(self.run_id)
        assert run_row is not None
        return _build_run_summary(run_row, self.db.list_swarm_tasks(self.run_id))

    async def _finalize_paused(self, reason: str) -> SwarmRunSummary:
        self.db.update_swarm_run(
            self.run_id,
            status="PAUSED",
            stop_reason=reason,
            lease_token=self.lease_token,
        )
        self._write_board()
        run_row = self.db.get_swarm_run(self.run_id)
        assert run_row is not None
        return _build_run_summary(run_row, self.db.list_swarm_tasks(self.run_id))

    async def _finalize_failed(self, reason: str) -> SwarmRunSummary:
        now_str = _format_utc(_utc_now())
        self.db.update_swarm_run(
            self.run_id,
            status="FAILED",
            finished_at=now_str,
            stop_reason=reason,
            lease_token=self.lease_token,
        )
        self._write_board()
        run_row = self.db.get_swarm_run(self.run_id)
        assert run_row is not None
        return _build_run_summary(run_row, self.db.list_swarm_tasks(self.run_id))

    def _compute_cooldown_wait(
        self, candidate_agents: list[str]
    ) -> tuple[bool, float | None]:
        """Return `(can_wait, shortest_wait_sec)` across cooled-down `candidate_agents`."""
        now = _utc_now()
        waits: list[float] = []
        for name in candidate_agents:
            health = self.db.get_agent_health(name, now_utc=now)
            cd = health.get("cooldown_until")
            if cd is None:
                return True, 0.0
            delta = (_parse_utc(str(cd)) - now).total_seconds()
            waits.append(max(0.0, delta))
        if not waits:
            return False, None
        shortest = min(waits)
        if shortest <= float(self.cfg.swarm.max_cooldown_wait_sec) and shortest <= self._remaining_wall_sec():
            return True, shortest
        return False, shortest

    async def _sleep_interruptibly(self, seconds: float) -> None:
        """Sleep up to `seconds` waking early on `wake_event`, `heartbeat_task`, or `0.5s` poll."""
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if self.heartbeat_task is not None and self.heartbeat_task.done():
                self._latch_aborted_cleanup()
                me = asyncio.current_task()
                await worktrees.abort_on_heartbeat_done(
                    self.heartbeat_task,
                    {t for t in self.active_worker_tasks if t is not me},
                    [t for t in self.active_worker_tasks if t is not me],
                    error_cls=SwarmError,
                    label="swarm execution",
                )
            self._process_pending_controls()
            if self.abort_mode is not None:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return
            step = min(_MAX_COOLDOWN_POLL_SLICE_SEC, remaining)
            wake_wait = asyncio.create_task(self.wake_event.wait())
            watch: set[asyncio.Task[Any]] = {wake_wait}
            if self.heartbeat_task is not None:
                watch.add(self.heartbeat_task)
            done, _ = await asyncio.wait(watch, timeout=step, return_when=asyncio.FIRST_COMPLETED)
            if not wake_wait.done():
                wake_wait.cancel()
                await asyncio.gather(wake_wait, return_exceptions=True)
            if self.heartbeat_task is not None and (
                self.heartbeat_task in done or self.heartbeat_task.done()
            ):
                self._latch_aborted_cleanup()
                me = asyncio.current_task()
                await worktrees.abort_on_heartbeat_done(
                    self.heartbeat_task,
                    {t for t in self.active_worker_tasks if t is not me},
                    [t for t in self.active_worker_tasks if t is not me],
                    error_cls=SwarmError,
                    label="swarm execution",
                )

    def _pick_orchestrator_agent(self, run: dict[str, Any], excluded: set[str]) -> str | None:
        now = _utc_now()
        enabled = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        primary = str(run["orchestrator_agent"])
        order = [primary] + [n for n in enabled if n != primary] if self.cfg.swarm.orchestrator_failover else [primary]
        for name in order:
            if name not in enabled or name in excluded:
                continue
            if self.db.get_agent_health(name, now_utc=now).get("cooldown_until") is None:
                return name
        return None

    async def _run_orchestrator_cycle(
        self, cycle_no: int
    ) -> tuple[Literal["CONTINUE", "COMPLETED", "PAUSED", "FAILED", "INTERRUPTED", "ABORT"], str | None]:
        """Run Orchestrator `READ_ONLY` turn(s) for `cycle_no`, handling schema retry and failover."""
        run = self.db.get_swarm_run(self.run_id)
        assert run is not None
        enabled_agents = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        excluded: set[str] = set()
        parse_attempts = 0

        while True:
            self._process_pending_controls()
            if self.abort_mode is not None:
                return "ABORT", None

            orch_agent = self._pick_orchestrator_agent(run, excluded)
            if orch_agent is None:
                pool = (
                    enabled_agents
                    if self.cfg.swarm.orchestrator_failover
                    else [str(run["orchestrator_agent"])]
                )
                cooled_pool = [
                    n for n in pool
                    if self.db.get_agent_health(n).get("cooldown_until") is not None
                ]
                if cooled_pool and len(cooled_pool) >= len(pool) - len(excluded):
                    can_wait, shortest = self._compute_cooldown_wait(cooled_pool)
                    if can_wait and shortest is not None:
                        await self._sleep_interruptibly(shortest + 0.05)
                        if self.abort_mode is not None:
                            return "ABORT", None
                        excluded -= set(cooled_pool)
                        continue
                    return (
                        "PAUSED",
                        f"All orchestrator CLI(s) in cooldown exceeding max_cooldown_wait_sec ({shortest:.0f}s)"
                        if shortest is not None
                        else "All orchestrator CLI(s) unavailable",
                    )
                return "FAILED", "All eligible orchestrator CLI(s) failed or timed out."

            decisions_md = self._read_decisions_md()
            existing_tasks = self.db.list_swarm_tasks(self.run_id)
            existing_attempts = self.db.list_swarm_task_attempts(self.run_id)
            board_md = render_swarm_board_md(
                self.repo_root,
                run,
                existing_tasks,
                attempts=existing_attempts,
                max_chars=self.cfg.budgets.swarm_board_max_chars,
            )
            repo_memory = load_prompt_memory(self.repo_root, self.cfg, db=self.db)
            prompt = build_swarm_orchestrator_prompt(
                goal_md=str(run["goal_md"]),
                decisions_md=decisions_md,
                board_md=board_md,
                cycle_no=cycle_no,
                failure_context=self.orch_failure_context,
                board_max_chars=self.cfg.budgets.swarm_board_max_chars,
                repo_memory=repo_memory,
            )

            room = self.db.get_room()
            decisions_rev = int(room["decisions_rev"])
            prof = self.cfg.agents[orch_agent]
            session_id: str | None = None
            if (
                parse_attempts == 0
                and orch_agent == run["orchestrator_agent"]
                and run.get("orchestrator_session_id")
                and int(run.get("orchestrator_decisions_rev", -1)) == decisions_rev
                and run.get("orchestrator_model", "") == prof.model
                and run.get("orchestrator_effort", "") == prof.effort
            ):
                session_id = str(run["orchestrator_session_id"])

            adapter, executable = self._get_adapter_tuple(orch_agent)
            stream_log_path = (
                self.streams_dir / f"swarm_{self.run_id}_c{cycle_no}_orch_{orch_agent}.ndjson"
            )
            turn_staging = self.run_staging_dir / f"c{cycle_no}_p{parse_attempts}_{orch_agent}"

            self.active_cli_counts[orch_agent] = self.active_cli_counts.get(orch_agent, 0) + 1
            try:
                async with self.cli_semaphores[orch_agent]:
                    if self.abort_mode is not None:
                        return "ABORT", None
                    if self.db.get_agent_health(orch_agent).get("cooldown_until") is not None:
                        excluded.add(orch_agent)
                        continue
                    ok_budget, budget_reason = self._reserve_llm_turn()
                    if not ok_budget:
                        return "INTERRUPTED", budget_reason
                    self._emit_event(
                        stream_log_path=stream_log_path,
                        agent_name=orch_agent,
                        text=f"Orchestrator cycle {cycle_no} started",
                        activity="thinking",
                        detail=_format_lifecycle_detail("orchestrator", f"cycle {cycle_no}"),
                        sub_activity="plan",
                        role="orchestrator",
                    )
                    snap_repo = capture_cleanliness_snapshot(self.repo_root, include_rika=False)
                    snap_int = capture_cleanliness_snapshot(self.integration_wt, include_rika=True)
                    orch_task = asyncio.create_task(
                        _run_adapter_turn(
                            adapter,
                            executable=executable,
                            agent_name=orch_agent,
                            prompt=prompt,
                            cwd=self.integration_wt,
                            staging_dir=turn_staging,
                            stream_log_path=stream_log_path,
                            mode="READ_ONLY",
                            session_id=session_id,
                            timeout_sec=self.cfg.room.round_timeout_sec,
                            env=None,
                            db=self.db,
                            lease_token=self.lease_token,
                            task_id=None,
                            role="orchestrator",
                            on_event=self.on_event,
                        )
                    )
                    try:
                        while not orch_task.done():
                            if self.heartbeat_task is not None and self.heartbeat_task.done():
                                self._latch_aborted_cleanup()
                                await worktrees.abort_on_heartbeat_done(
                                    self.heartbeat_task,
                                    {orch_task},
                                    [orch_task],
                                    error_cls=SwarmError,
                                    label="swarm orchestrator",
                                )
                            self.wake_event.clear()
                            if self.abort_mode is not None or self._has_abort_control():
                                self._process_pending_controls()
                                if self.abort_mode is not None:
                                    orch_task.cancel()
                                    await asyncio.gather(orch_task, return_exceptions=True)
                                    return "ABORT", None
                            if orch_task.done():
                                break

                            wake_wait = asyncio.create_task(self.wake_event.wait())
                            watch: set[asyncio.Task[Any]] = {orch_task, wake_wait}
                            if self.heartbeat_task is not None:
                                watch.add(self.heartbeat_task)
                            done, _ = await asyncio.wait(
                                watch,
                                timeout=_MAX_COOLDOWN_POLL_SLICE_SEC,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if not wake_wait.done():
                                wake_wait.cancel()
                                await asyncio.gather(wake_wait, return_exceptions=True)

                            if self.heartbeat_task is not None and self.heartbeat_task in done:
                                self._latch_aborted_cleanup()
                                await worktrees.abort_on_heartbeat_done(
                                    self.heartbeat_task,
                                    {orch_task},
                                    [orch_task],
                                    error_cls=SwarmError,
                                    label="swarm orchestrator",
                                )

                        if self.abort_mode is not None or self._has_abort_control():
                            self._process_pending_controls()
                            if self.abort_mode is not None:
                                return "ABORT", None
                        turn_res = orch_task.result()
                    finally:
                        if not orch_task.done():
                            orch_task.cancel()
                            await asyncio.gather(orch_task, return_exceptions=True)
                    drift_repo = verify_cleanliness_unchanged(
                        snap_repo, self.repo_root, include_rika=False
                    )
                    drift_int = verify_cleanliness_unchanged(
                        snap_int, self.integration_wt, include_rika=True
                    )
                    if drift_int:
                        _reset_git_worktree_clean(self.integration_wt, abort_ops=True)
                    if drift_repo or drift_int:
                        self.db.update_swarm_run(
                            self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
                        )
                        drift_msg = "; ".join([*drift_repo, *drift_int])
                        self.db.set_agent_health(
                            orch_agent,
                            "ERROR",
                            last_error=f"READ_ONLY cleanliness violation: {drift_msg}",
                            lease_token=self.lease_token,
                            configured_model=prof.model,
                            configured_effort=prof.effort,
                            clear_on_provenance_mismatch=True,
                        )
                        if drift_repo:
                            return "FAILED", f"Orchestrator mutated repo_root in READ_ONLY mode: {drift_msg}"
                        excluded.add(orch_agent)
                        self.orch_failure_context = f"Previous orchestrator mutated integration worktree: {drift_msg}"
                        continue
            finally:
                self._decrement_active_cli_count(orch_agent)

            turn_err = worktrees.record_turn_outcome(
                db=self.db,
                cfg=self.cfg,
                agent_name=orch_agent,
                res=turn_res,
                lease_token=self.lease_token,
                mode_label="Swarm Orchestrator",
                error_cls=SwarmError,
            )
            if turn_err is not None:
                self.db.update_swarm_run(
                    self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
                )
                excluded.add(orch_agent)
                self.orch_failure_context = f"Orchestrator '{orch_agent}' failed ({turn_res.status}): {turn_err}"
                continue

            raw_md = ""
            if turn_res.artifact_path:
                art_path = Path(turn_res.artifact_path)
                if art_path.is_file():
                    raw_md = art_path.read_text(encoding="utf-8", errors="replace")

            try:
                plan = extract_swarm_plan(raw_md)
                pre_control_tasks = self.db.list_swarm_tasks(self.run_id)
                pending_controls = self.db.list_pending_swarm_controls(self.run_id)
                if plan.action == "FINISH" and pending_controls:
                    if any(
                        str(ctrl.get("command")) in ("CANCEL", "PAUSE_IMMEDIATE")
                        for ctrl in pending_controls
                    ):
                        self._process_pending_controls()
                        if self.abort_mode is not None:
                            return "ABORT", None
                    validate_swarm_plan_against_state(
                        plan,
                        pre_control_tasks,
                        cycle_no=cycle_no,
                        max_total_tasks=self.cfg.swarm.max_total_tasks,
                    )
                    self._process_pending_controls()
                    if self.abort_mode is not None:
                        return "ABORT", None
                    post_tasks = self.db.list_swarm_tasks(self.run_id)
                    if self._has_runnable_or_pending_tasks() or any(
                        str(t["status"])
                        in ("QUEUED", "RUNNING", "VERIFYING", "REDO", "UNFINISHED", "INTERRUPTED")
                        for t in post_tasks
                    ):
                        self._write_board()
                        return "CONTINUE", None
                    latest_run = self.db.get_swarm_run(self.run_id)
                    if latest_run is not None and latest_run["status"] == "PAUSING":
                        return "PAUSED", "Paused gracefully by user"
                else:
                    # Process any pending controls first so validation sees latest injected/edited state
                    self._process_pending_controls()
                    if self.abort_mode is not None:
                        return "ABORT", None
                    existing_tasks = self.db.list_swarm_tasks(self.run_id)
                    validate_swarm_plan_against_state(
                        plan,
                        existing_tasks,
                        cycle_no=cycle_no,
                        max_total_tasks=self.cfg.swarm.max_total_tasks,
                    )
            except SwarmSchemaError as exc:
                self.db.update_swarm_run(
                    self.run_id, orchestrator_session_id=None, lease_token=self.lease_token
                )
                self.orch_failure_context = f"Schema/DAG validation error on rika-swarm-plan: {exc}"
                if parse_attempts < _MAX_ORCHESTRATOR_PARSE_RETRIES:
                    parse_attempts += 1
                    continue
                return "FAILED", f"Orchestrator plan validation failed after retry: {exc}"

            # Valid plan parsed
            self.orch_failure_context = None
            next_session_id = (
                turn_res.cli_session_id
                if orch_agent == run["orchestrator_agent"] and turn_res.cli_session_id
                else None
            )
            self.db.update_swarm_run(
                self.run_id,
                orchestrator_session_id=next_session_id,
                orchestrator_decisions_rev=decisions_rev,
                orchestrator_model=prof.model,
                orchestrator_effort=prof.effort,
                lease_token=self.lease_token,
            )

            updates_payload = [
                upd.model_dump(exclude_unset=True)
                for upd in plan.task_updates
            ]
            new_tasks_payload = [
                {
                    "task_key": t.key,
                    "title": t.title,
                    "description": t.description,
                    "acceptance_criteria": t.acceptance_criteria,
                    "allowed_paths": t.allowed_paths,
                    "depends_on": t.depends_on,
                    "preferred_agent": t.preferred_agent,
                    "priority": t.priority,
                }
                for t in plan.tasks
            ]
            if new_tasks_payload or updates_payload:
                self.db.upsert_swarm_tasks(
                    self.run_id,
                    new_tasks=new_tasks_payload,
                    updates=updates_payload,
                    lease_token=self.lease_token,
                    feedback_max_chars=self.cfg.budgets.swarm_feedback_max_chars,
                )
            self._write_board()

            if plan.action == "FINISH":
                finalized = self.db.finalize_swarm_run_if_no_pending_controls(
                    self.run_id,
                    status="COMPLETED",
                    stop_reason=plan.summary.strip() or "All tasks finished",
                    lease_token=self.lease_token,
                )
                if finalized:
                    self._write_board()
                    return "COMPLETED", plan.summary.strip() or "All tasks finished"
                # A PENDING control arrived or PAUSING is active; drain controls and pause or continue!
                self._process_pending_controls()
                if self.abort_mode is not None:
                    return "ABORT", None
                latest_run = self.db.get_swarm_run(self.run_id)
                if latest_run is not None and latest_run["status"] == "PAUSING":
                    return "PAUSED", "Paused gracefully by user"
                return "CONTINUE", None

            if cycle_no == 0 and bool(run["review_plan"]):
                self._process_pending_controls()
                if self.abort_mode is not None:
                    return "ABORT", None
                return "PAUSED", "Paused after Cycle 0 planning (--review-plan)"

            return "CONTINUE", None

    def _select_worker_agent(self, task: dict[str, Any]) -> str | None:
        now = _utc_now()
        effective_workers = self._effective_worker_agents()
        if not effective_workers:
            return None
        cap = self.effective_per_cli_cap
        preferred = task.get("preferred_agent")

        eligible: list[tuple[int, int, int, int, int, str]] = []
        for idx, name in enumerate(effective_workers):
            busy = self.active_cli_counts.get(name, 0)
            if busy >= cap:
                continue
            health = self.db.get_agent_health(name, now_utc=now)
            if health.get("cooldown_until") is not None:
                continue
            health_rank = _agent_health_rank(health)
            pref_rank = 0 if preferred and name == preferred else 1
            dispatches = self.cli_dispatch_counts.get(name, 0)
            eligible.append((health_rank, busy, pref_rank, dispatches, idx, name))

        if not eligible:
            return None
        eligible.sort()
        return eligible[0][5]

    def _requeue_or_unfinished_task(
        self,
        *,
        task_id: int,
        retry_count: int,
        feedback: str,
        diff_rel: str | None = None,
    ) -> None:
        bounded_fb = redact_secrets(feedback)[: self.cfg.budgets.swarm_feedback_max_chars]
        extra: dict[str, Any] = {}
        if diff_rel is not None:
            extra["last_diff_path"] = diff_rel
        if retry_count < self.cfg.swarm.max_retries_per_task:
            self.db.update_swarm_task(
                task_id,
                status="QUEUED",
                retry_count=retry_count + 1,
                last_feedback=bounded_fb,
                lease_token=self.lease_token,
                **extra,
            )
        else:
            self.db.update_swarm_task(
                task_id,
                status="UNFINISHED",
                last_feedback=bounded_fb,
                lease_token=self.lease_token,
                **extra,
            )
        self._write_board()

    def _finish_attempt_and_requeue_or_unfinished(
        self,
        *,
        task_id: int,
        attempt_id: int,
        retry_count: int,
        outcome: str,
        feedback: str,
        tier1_status: str | None = None,
        tier1_summary: str | None = None,
        tier1_failures_json: str | None = None,
        tier2_verdict: str | None = None,
        tier2_summary: str | None = None,
        verdict_json: str | None = None,
        verifier_agent: str | None = None,
        diff_rel: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        detail_src = feedback if error_detail is None else error_detail
        self.db.finish_swarm_attempt(
            attempt_id,
            lease_token=self.lease_token,
            outcome=outcome,
            verifier_agent=verifier_agent,
            tier1_status=tier1_status,
            tier1_summary=tier1_summary,
            tier1_failures_json=tier1_failures_json,
            tier2_verdict=tier2_verdict,
            tier2_summary=tier2_summary,
            verdict_json=verdict_json,
            diff_path=diff_rel,
            error_detail=self._bound_error_detail(detail_src),
        )
        self._requeue_or_unfinished_task(
            task_id=task_id,
            retry_count=retry_count,
            feedback=feedback,
            diff_rel=diff_rel,
        )

    async def _run_tier1_checks(
        self,
        *,
        worker_wt: Path,
        agent_name: str,
        stream_log_path: Path,
        slot_env: dict[str, str],
        task_id: int,
        role: RoleType,
    ) -> tuple[Literal["PASSED", "FAILED", "NONE_CONFIGURED"], str, str]:
        if not self.cfg.bakeoff.lint_cmd and not self.cfg.bakeoff.test_cmd:
            return (
                "NONE_CONFIGURED",
                "No lint_cmd or test_cmd configured; Tier 1 checks skipped.",
                "",
            )
        captured_chunks: list[str] = []

        def _capture_step_output(_label: str, out: worktrees.RunOutput | None) -> None:
            if out is None:
                return
            combined = "\n".join(part for part in (out.stdout, out.stderr) if part)
            if combined:
                captured_chunks.append(combined)

        status, _, summary, _ = await worktrees.run_verification_checks(
            cwd=worker_wt,
            agent_name=agent_name,
            stream_log_path=stream_log_path,
            lint_cmd=self.cfg.bakeoff.lint_cmd,
            test_cmd=self.cfg.bakeoff.test_cmd,
            check_timeout_sec=float(self.cfg.bakeoff.command_timeout_sec),
            slot_env=slot_env,
            check_lock=self.check_lock,
            db=self.db,
            lease_token=self.lease_token,
            command="swarm",
            unset_env=("RIKA_NESTED",),
            task_id=task_id,
            role=role,
            on_event=self.on_event,
            on_step_output=_capture_step_output,
            error_cls=SwarmError,
        )
        raw_failure_text = ""
        if status == "FAILED":
            if captured_chunks:
                raw_failure_text = _bound_head_tail(
                    "\n".join(captured_chunks), _TIER1_CAPTURE_MAX_CHARS
                )
            else:
                raw_failure_text = _strip_leading_pass_summaries(summary)
        return status, summary, raw_failure_text

    def _collect_prior_oos_failures(
        self, task: dict[str, Any], task_id: int
    ) -> list[tuple[str, str]]:
        """Collect OOS failures from Step-B `FAILED` attempts after the latest remediation/pass."""
        allowed_paths = list(task.get("allowed_paths") or ["*"])
        cutoff_attempt_no = int(task.get("remediated_after_attempt_no") or 0)
        attempts = self.db.list_swarm_task_attempts(self.run_id, task_id)
        for att in attempts:
            if (
                att.get("tier1_status") == "PASSED"
                or att.get("tier2_verdict") == "FINISHED"
                or att.get("outcome") == "OK"
            ):
                cutoff_attempt_no = max(cutoff_attempt_no, int(att["attempt_no"]))

        collected: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for att in attempts:
            if int(att["attempt_no"]) <= cutoff_attempt_no:
                continue
            if att.get("tier1_status") != "FAILED":
                continue
            raw_json = att.get("tier1_failures_json")
            if not isinstance(raw_json, str) or not raw_json.strip():
                continue
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, list):
                continue
            pairs: list[tuple[str, str]] = []
            for item in parsed:
                if (
                    isinstance(item, list)
                    and len(item) == 2
                    and isinstance(item[0], str)
                    and isinstance(item[1], str)
                ):
                    pairs.append((item[0], item[1]))
            for pair in filter_oos_failures(pairs, allowed_paths):
                if pair not in seen:
                    seen.add(pair)
                    collected.append(pair)
        return collected

    def _try_rebase_onto_integration(
        self, worker_wt: Path, target_commit: str
    ) -> tuple[bool, str]:
        try:
            rebase_proc = worktrees.run_git(worker_wt, ["rebase", target_commit])
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"git rebase onto {target_commit[:8]} failed: {exc}") from exc
        if rebase_proc.returncode == 0:
            return True, ""
        detail = (
            rebase_proc.stderr.strip()
            or rebase_proc.stdout.strip()
            or f"exit={rebase_proc.returncode}"
        )
        try:
            worktrees.run_git(worker_wt, ["rebase", "--abort"])
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"git rebase --abort failed: {exc}") from exc
        return False, f"Rebase conflict onto integration HEAD {target_commit[:8]}: {detail}"

    async def _try_rebase_onto_integration_async(
        self, worker_wt: Path, target_commit: str
    ) -> tuple[bool, str]:
        try:
            rebase_proc = await worktrees.run_git_async(
                worker_wt, ["rebase", target_commit], timeout=5.0
            )
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"git rebase onto {target_commit[:8]} failed: {exc}") from exc
        if rebase_proc.returncode == 0:
            return True, ""
        detail = (
            rebase_proc.stderr.strip()
            or rebase_proc.stdout.strip()
            or f"exit={rebase_proc.returncode}"
        )
        try:
            await worktrees.run_git_async(worker_wt, ["rebase", "--abort"], timeout=1.5)
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"git rebase --abort failed: {exc}") from exc
        return False, f"Rebase conflict onto integration HEAD {target_commit[:8]}: {detail}"

    async def _run_tier2_verifier_loop(
        self,
        *,
        task: dict[str, Any],
        attempt_id: int,
        attempt_no: int,
        worker_agent: str,
        worker_wt: Path,
        tier1_summary: str,
        diff_text: str,
    ) -> tuple[str, bool, SwarmVerdictBlock] | None:
        """Run Tier 2 Verifier with `READ_ONLY` guard, 1 parse retry, and in-place peer failover."""
        task_id = int(task["id"])
        task_key = str(task["task_key"])
        enabled_agents = [name for name, prof in self.cfg.agents.items() if prof.enabled]
        is_single_cli_room = len(enabled_agents) == 1
        excluded: set[str] = set()
        peer_pool = (
            enabled_agents
            if is_single_cli_room
            else [n for n in enabled_agents if n != worker_agent]
        )

        sat_rechecks = 0
        while True:
            if self._is_teardown_active():
                return None

            combined_exclude = excluded | self.run_excluded_verifiers
            verifier_exclude = (
                combined_exclude
                if any(p not in combined_exclude for p in peer_pool)
                else excluded
            )

            now_utc = _utc_now()
            verifier_agent, is_cross_cli = select_verifier_agent(
                self.cfg,
                self.db,
                worker_agent=worker_agent,
                exclude_agents=verifier_exclude,
                allow_self_on_single_healthy=(is_single_cli_room or not excluded),
                active_cli_counts=self.active_cli_counts,
                max_concurrent_per_cli=self.effective_per_cli_cap,
                now_utc=now_utc,
            )
            if verifier_agent is None:
                sat_rechecks = 0
                cooldown_candidates = (
                    [n for n in peer_pool if n not in self.run_excluded_verifiers]
                    if verifier_exclude != excluded
                    else peer_pool
                )
                cooled_peers = [
                    n for n in cooldown_candidates
                    if self.db.get_agent_health(n).get("cooldown_until") is not None
                ]
                if cooled_peers:
                    can_wait, shortest = self._compute_cooldown_wait(cooled_peers)
                    if can_wait and shortest is not None:
                        await self._sleep_interruptibly(shortest + 0.05)
                        if self._is_teardown_active():
                            return None
                        excluded -= set(cooled_peers)
                        continue
                self.limit_interrupted_reason = (
                    "All Tier 2 verifier CLIs failed, timed out, or exceeded cooldown budget"
                )
                return None

            if (
                is_cross_cli
                and self.active_cli_counts.get(verifier_agent, 0) >= self.effective_per_cli_cap
            ):
                chosen_health = self.db.get_agent_health(verifier_agent, now_utc=now_utc)
                chosen_health_rank = _agent_health_rank(chosen_health)
                self.cli_avail_event.clear()
                still_saturated = (
                    self.active_cli_counts.get(verifier_agent, 0) >= self.effective_per_cli_cap
                    and all(
                        self.active_cli_counts.get(p, 0) >= self.effective_per_cli_cap
                        for p in peer_pool
                        if p not in verifier_exclude
                        and (peer_health := self.db.get_agent_health(p, now_utc=now_utc)).get("cooldown_until") is None
                        and _agent_health_rank(peer_health) <= chosen_health_rank
                    )
                )
                if still_saturated or sat_rechecks >= 1:
                    sat_rechecks = 0
                    if self._is_teardown_active():
                        return None
                    try:
                        await asyncio.wait_for(
                            self.cli_avail_event.wait(),
                            timeout=_MAX_COOLDOWN_POLL_SLICE_SEC,
                        )
                    except TimeoutError:
                        pass
                    if self._is_teardown_active():
                        return None
                else:
                    sat_rechecks += 1
                    await asyncio.sleep(0)
                continue

            sat_rechecks = 0

            if self._is_teardown_active():
                return None

            parse_tries = 0
            failed_to_next_peer = False
            verdict_obtained = False
            try:
                self.db.update_swarm_task(
                    task_id,
                    verifier_agent=verifier_agent,
                    lease_token=self.lease_token,
                )
                self._write_board()
                while not failed_to_next_peer:
                    if self._is_teardown_active():
                        return None

                    prof = self.cfg.agents[verifier_agent]
                    adapter, executable = self._get_adapter_tuple(verifier_agent)
                    stream_log_path = (
                        self.streams_dir
                        / f"swarm_{self.run_id}_t{task_id}_a{attempt_no}_verifier_{verifier_agent}.ndjson"
                    )
                    ver_staging = self.run_staging_dir / f"t{task_id}_a{attempt_no}_ver_{verifier_agent}_{parse_tries}"
                    prompt = build_swarm_verifier_prompt(
                        task_key=task_key,
                        title=str(task["title"]),
                        acceptance_criteria=list(task.get("acceptance_criteria") or []),
                        tier1_summary=tier1_summary,
                        diff_text=diff_text,
                        tier1_max_chars=self.cfg.budgets.swarm_tier1_max_chars,
                        diff_max_chars=self.cfg.budgets.swarm_diff_max_chars,
                    )

                    self.active_cli_counts[verifier_agent] = self.active_cli_counts.get(verifier_agent, 0) + 1
                    try:
                        async with self.cli_semaphores[verifier_agent]:
                            if self._is_teardown_active():
                                return None
                            # Re-check cooldown after acquiring semaphore in case another role hit 429
                            if self.db.get_agent_health(verifier_agent).get("cooldown_until") is not None:
                                excluded.add(verifier_agent)
                                failed_to_next_peer = True
                                break
                            ok_budget, budget_reason = self._reserve_llm_turn()
                            if not ok_budget:
                                self.limit_interrupted_reason = budget_reason
                                return None

                            self._emit_event(
                                stream_log_path=stream_log_path,
                                agent_name=verifier_agent,
                                text=f"Tier 2 verification started for task #{task_id}",
                                activity="validating",
                                detail=_format_lifecycle_detail("verifier", f"task #{task_id}"),
                                sub_activity="verify",
                                task_id=task_id,
                                role="verifier",
                            )
                            snap_repo = capture_cleanliness_snapshot(self.repo_root, include_rika=False)
                            snap_wt = capture_cleanliness_snapshot(worker_wt, include_rika=True)
                            turn_res = await _run_adapter_turn(
                                adapter,
                                executable=executable,
                                agent_name=verifier_agent,
                                prompt=prompt,
                                cwd=worker_wt,
                                staging_dir=ver_staging,
                                stream_log_path=stream_log_path,
                                mode="READ_ONLY",
                                session_id=None,
                                timeout_sec=self.cfg.swarm.verify_timeout_sec,
                                env=None,
                                db=self.db,
                                lease_token=self.lease_token,
                                task_id=task_id,
                                role="verifier",
                                on_event=self.on_event,
                            )
                            drift_repo = verify_cleanliness_unchanged(
                                snap_repo, self.repo_root, include_rika=False
                            )
                            drift_wt = verify_cleanliness_unchanged(
                                snap_wt, worker_wt, include_rika=True
                            )
                            if drift_wt:
                                _reset_git_worktree_clean(worker_wt, abort_ops=True)
                            if drift_repo or drift_wt:
                                drift_msg = "; ".join([*drift_repo, *drift_wt])
                                self.db.set_agent_health(
                                    verifier_agent,
                                    "ERROR",
                                    last_error=f"Tier 2 READ_ONLY drift: {drift_msg}",
                                    lease_token=self.lease_token,
                                    configured_model=prof.model,
                                    configured_effort=prof.effort,
                                    clear_on_provenance_mismatch=True,
                                )
                                self._record_role_turn_error("verifier", verifier_agent)
                                excluded.add(verifier_agent)
                                failed_to_next_peer = True
                                break
                    finally:
                        self._decrement_active_cli_count(verifier_agent)

                    turn_err = worktrees.record_turn_outcome(
                        db=self.db,
                        cfg=self.cfg,
                        agent_name=verifier_agent,
                        res=turn_res,
                        lease_token=self.lease_token,
                        mode_label="Swarm Verifier",
                        error_cls=SwarmError,
                    )
                    if turn_err is not None:
                        if turn_res.status != "RATE_LIMITED":
                            self._record_role_turn_error("verifier", verifier_agent)
                        excluded.add(verifier_agent)
                        failed_to_next_peer = True
                        break

                    raw_md = ""
                    if turn_res.artifact_path:
                        art_path = Path(turn_res.artifact_path)
                        if art_path.is_file():
                            raw_md = art_path.read_text(encoding="utf-8", errors="replace")

                    try:
                        verdict = extract_swarm_verdict(raw_md)
                        self._record_role_turn_success("verifier", verifier_agent)
                        verdict_obtained = True
                        return verifier_agent, is_cross_cli, verdict
                    except SwarmSchemaError:
                        if parse_tries < _MAX_VERIFIER_PARSE_RETRIES:
                            parse_tries += 1
                            continue
                        excluded.add(verifier_agent)
                        failed_to_next_peer = True
                        break
            finally:
                if not verdict_obtained:
                    try:
                        self.db.update_swarm_task(
                            task_id,
                            verifier_agent=None,
                            lease_token=self.lease_token,
                        )
                        self._write_board()
                    except (LeaseError, KeyError, sqlite3.Error):
                        pass

    async def _atomic_merge_under_lock(
        self,
        *,
        task_id: int,
        attempt_id: int,
        attempt_no: int,
        retry_count: int,
        worker_wt: Path,
        worker_branch: str,
        verifier_agent: str,
        is_cross_cli: bool,
        verdict: SwarmVerdictBlock,
        last_seen_int_head: str,
        tier1_status: str,
        tier1_summary: str,
        diff_rel: str,
        slot_env: dict[str, str],
        ver_log_path: Path,
        diff_text: str = "",
    ) -> bool:
        """Two-phase merge under `merge_lock`: cancellable rebase/Tier-1, then zero-await critical section."""
        try:
            int_head_proc = await worktrees.run_git_async(
                self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=1.5
            )
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"Failed to read integration HEAD: {exc}") from exc
        if int_head_proc.returncode != 0 or not int_head_proc.stdout.strip():
            detail = int_head_proc.stderr.strip() or f"exit={int_head_proc.returncode}"
            raise SwarmError(f"Failed to read integration HEAD: {detail}")
        cur_int_head = int_head_proc.stdout.strip()
        if self._is_teardown_active():
            return False

        final_diff_rel = diff_rel
        final_diff_text = diff_text
        final_tier1_status = tier1_status
        final_tier1_summary = tier1_summary
        effective_base_commit = cur_int_head

        # Phase 1 (Cancellable): Drift rebase + diff refresh + Tier 1 re-check
        if cur_int_head != last_seen_int_head:
            _reset_git_worktree_clean(worker_wt, abort_ops=True, timeout=1.5)
            rebased_ok, conflict_msg = await self._try_rebase_onto_integration_async(
                worker_wt, cur_int_head
            )
            if self._is_teardown_active():
                return False
            if not rebased_ok:
                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome="CONFLICT",
                    feedback=conflict_msg,
                    tier1_status=final_tier1_status,
                    tier1_summary=final_tier1_summary,
                    tier2_verdict=verdict.verdict,
                    tier2_summary=verdict.summary,
                    verdict_json=verdict.model_dump_json(),
                    verifier_agent=verifier_agent,
                    diff_rel=final_diff_rel,
                )
                return False

            final_diff_rel, _, final_diff_text = await _write_redacted_swarm_diff_async(
                repo_root=self.repo_root,
                worktree_path=worker_wt,
                base_commit=cur_int_head,
                run_id=self.run_id,
                task_id=task_id,
                attempt_no=attempt_no,
                db=self.db,
                lease_token=self.lease_token,
                timeout=5.0,
            )
            if self._is_teardown_active():
                return False
            retest_status, retest_summary, _ = await self._run_tier1_checks(
                worker_wt=worker_wt,
                agent_name=verifier_agent,
                stream_log_path=ver_log_path,
                slot_env=slot_env,
                task_id=task_id,
                role="verifier",
            )
            if self._is_teardown_active():
                return False
            final_tier1_status = retest_status
            final_tier1_summary = retest_summary
            if retest_status == "FAILED":
                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome="REDO",
                    feedback=f"[POST_REBASE_RETEST]\n{retest_summary}",
                    tier1_status="FAILED",
                    tier1_summary=retest_summary,
                    tier1_failures_json="[]",
                    tier2_verdict=verdict.verdict,
                    tier2_summary=verdict.summary,
                    verdict_json=verdict.model_dump_json(),
                    verifier_agent=verifier_agent,
                    diff_rel=final_diff_rel,
                )
                return False

        # Phase 2 (Zero-`await` Sync Critical Section)
        if self._is_teardown_active():
            return False

        pre_merge_head = cur_int_head
        try:
            wh_proc = worktrees.run_git(
                worker_wt, ["rev-parse", "--verify", "HEAD"], timeout=1.5
            )
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"Failed to read worker HEAD: {exc}") from exc
        if wh_proc.returncode != 0 or not wh_proc.stdout.strip():
            detail = wh_proc.stderr.strip() or f"exit={wh_proc.returncode}"
            raise SwarmError(f"Failed to read worker HEAD: {detail}")
        worker_head = wh_proc.stdout.strip()

        try:
            merge_paths = worktrees.diff_tree_status_paths(
                worker_wt, effective_base_commit, worker_head, timeout=1.5
            )
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"Failed to inspect merged diff-tree paths: {exc}") from exc

        task_row = self.db.get_swarm_task(task_id, self.run_id) or {
            "id": task_id,
            "task_key": f"t{task_id}",
            "title": "",
        }
        handoff_md = compile_task_handoff_md(
            task_row,
            final_diff_text,
            verifier_summary=verdict.summary,
        )

        try:
            merge_proc = worktrees.run_git(
                self.integration_wt,
                ["merge", "--ff-only", worker_branch],
                timeout=1.5,
            )
        except (worktrees.WorktreeOpError, OSError) as exc:
            raise SwarmError(f"git merge --ff-only failed: {exc}") from exc
        if merge_proc.returncode != 0:
            detail = (
                merge_proc.stderr.strip()
                or merge_proc.stdout.strip()
                or f"exit={merge_proc.returncode}"
            )
            self._finish_attempt_and_requeue_or_unfinished(
                task_id=task_id,
                attempt_id=attempt_id,
                retry_count=retry_count,
                outcome="CONFLICT",
                feedback=f"git merge --ff-only failed: {detail}",
                tier1_status=final_tier1_status,
                tier1_summary=final_tier1_summary,
                tier2_verdict=verdict.verdict,
                tier2_summary=verdict.summary,
                verdict_json=verdict.model_dump_json(),
                verifier_agent=verifier_agent,
                diff_rel=final_diff_rel,
            )
            return False

        try:
            merged_head_proc = worktrees.run_git(
                self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=1.5
            )
            merged_sha = merged_head_proc.stdout.strip() or worker_head
        except (worktrees.WorktreeOpError, OSError):
            merged_sha = worker_head

        bounded_feedback = redact_secrets(verdict.summary)[
            : self.cfg.budgets.swarm_feedback_max_chars
        ]
        try:
            finalized = self.db.finalize_swarm_task_merge(
                run_id=self.run_id,
                task_id=task_id,
                attempt_id=attempt_id,
                merged_base_commit=effective_base_commit,
                merged_commit=merged_sha,
                handoff_md=handoff_md,
                tier1_status=final_tier1_status,
                tier1_summary=final_tier1_summary,
                verifier_agent=verifier_agent,
                cross_cli_verified=is_cross_cli,
                tier2_summary=verdict.summary,
                verdict_json=verdict.model_dump_json(),
                last_feedback=bounded_feedback,
                diff_path=final_diff_rel,
                lease_token=self.lease_token,
            )
        except LeaseError:
            raise
        except Exception:
            try:
                worktrees.run_git(
                    self.integration_wt,
                    ["reset", "--hard", pre_merge_head],
                    timeout=1.5,
                )
            except (worktrees.WorktreeOpError, OSError):
                pass
            raise

        if not finalized:
            try:
                reset_proc = worktrees.run_git(
                    self.integration_wt,
                    ["reset", "--hard", pre_merge_head],
                    timeout=1.5,
                )
                if reset_proc.returncode != 0:
                    detail = reset_proc.stderr.strip() or f"exit={reset_proc.returncode}"
                    raise SwarmError(
                        f"git reset --hard {pre_merge_head[:8]} failed after merge guard: {detail}"
                    )
            except (worktrees.WorktreeOpError, OSError) as exc:
                raise SwarmError(
                    f"git reset --hard {pre_merge_head[:8]} failed after merge guard: {exc}"
                ) from exc
            return False

        self.cycle_merged_count += 1
        try:
            self._write_board()
        except LeaseError:
            raise
        except Exception:
            pass

        if self.cfg.memory.enabled and final_tier1_status == "PASSED":
            try:
                harvest_merge_memories(
                    repo_root=self.repo_root,
                    integration_wt=self.integration_wt,
                    db=self.db,
                    cfg=self.cfg,
                    run_id=self.run_id,
                    task=task_row,
                    attempt_no=attempt_no,
                    base_commit=effective_base_commit,
                    head_commit=merged_sha,
                    diff_text=final_diff_text,
                    merge_paths=merge_paths,
                    lease_token=self.lease_token,
                )
            except LeaseError:
                raise
            except Exception:
                pass

            try:
                sync_memory_md(
                    self.repo_root,
                    self.db,
                    lease_token=self.lease_token,
                )
            except LeaseError:
                raise
            except Exception:
                pass

        return True

    async def _run_task_pipeline(
        self,
        task_id: int,
        worker_agent: str,
        slot: int,
    ) -> None:
        """Execute Worker turn -> Pre-test diff/commit -> Trial-rebase + Tier 1 -> Tier 2 -> Merge."""
        worker_wt: Path | None = None
        created_worker_branch: str | None = None
        attempt_no: int | None = None
        start_commit: str | None = None
        wt_add_started = False
        slot_released = False
        attempt_id: int | None = None
        merge_committed = False
        task = self.db.get_swarm_task(task_id, self.run_id)
        if task is None:
            self.slot_queue.put_nowait(slot)
            self._decrement_active_cli_count(worker_agent)
            return

        retry_count = int(task["retry_count"])
        rate_limit_count = int(task["rate_limit_count"])
        slot_env = {
            **os.environ,
            "RIKA_AGENT_SLOT": str(slot),
            "RIKA_PORT_OFFSET": str(slot * 100),
        }
        tier1_configured = bool(self.cfg.bakeoff.lint_cmd or self.cfg.bakeoff.test_cmd)
        cli_count_held = True

        def _release_cli_count() -> None:
            nonlocal cli_count_held
            if cli_count_held:
                cli_count_held = False
                self._decrement_active_cli_count(worker_agent)

        def _release_slot() -> None:
            nonlocal slot_released
            if not slot_released:
                slot_released = True
                self.slot_queue.put_nowait(slot)

        try:
            if self._is_teardown_active():
                return
            prior_attempts = self.db.list_swarm_task_attempts(self.run_id, task_id)
            attempt_no = max((int(a["attempt_no"]) for a in prior_attempts), default=0) + 1
            try:
                head_proc = await worktrees.run_git_async(
                    self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=5.0
                )
            except (worktrees.WorktreeOpError, OSError) as exc:
                raise SwarmError(f"Failed to read integration HEAD for task #{task_id}: {exc}") from exc
            if head_proc.returncode != 0 or not head_proc.stdout.strip():
                detail = head_proc.stderr.strip() or f"exit={head_proc.returncode}"
                raise SwarmError(f"Failed to read integration HEAD for task #{task_id}: {detail}")
            start_commit = head_proc.stdout.strip()
            worker_branch = f"rika/swarm/{self.run_id}/t{task_id}_a{attempt_no}"
            worker_wt = worktrees.ensure_within_root(
                self.swarm_wt_root / f"t{task_id}_a{attempt_no}",
                self.swarm_wt_root,
                "Worker worktree",
                error_cls=SwarmError,
            )
            worker_stream_log = (
                self.streams_dir
                / f"swarm_{self.run_id}_t{task_id}_a{attempt_no}_worker_{worker_agent}.ndjson"
            )
            worker_staging = self.run_staging_dir / f"t{task_id}_a{attempt_no}_worker_{worker_agent}"

            if self._is_teardown_active():
                return
            async with self.worktree_lock:
                if self._is_teardown_active():
                    return
                wt_add_started = True
                created_worker_branch = worker_branch
                try:
                    add_proc = await worktrees.run_git_async(
                        self.repo_root,
                        ["worktree", "add", "-b", worker_branch, str(worker_wt), start_commit],
                        timeout=30.0,
                    )
                except (worktrees.WorktreeOpError, OSError) as exc:
                    raise SwarmError(f"git worktree add failed for task #{task_id}: {exc}") from exc
                if add_proc.returncode != 0:
                    detail = (
                        add_proc.stderr.strip()
                        or add_proc.stdout.strip()
                        or f"exit={add_proc.returncode}"
                    )
                    raise SwarmError(f"git worktree add failed for task #{task_id}: {detail}")

            attempt_id = self.db.create_swarm_attempt(
                task_id=task_id,
                run_id=self.run_id,
                attempt_no=attempt_no,
                worker_agent=worker_agent,
                start_commit=start_commit,
                worktree_path=str(worker_wt),
                tier1_checks_configured=tier1_configured,
                lease_token=self.lease_token,
            )

            # Run optional bootstrap_cmd inside worker worktree holding slot
            if self.cfg.bakeoff.bootstrap_cmd:
                ok_bs, _, bs_summary, _ = await worktrees.run_single_check_step(
                    "bootstrap_cmd",
                    self.cfg.bakeoff.bootstrap_cmd,
                    cwd=worker_wt,
                    agent_name=worker_agent,
                    stream_log_path=worker_stream_log,
                    timeout_sec=float(self.cfg.bakeoff.command_timeout_sec),
                    slot_env=slot_env,
                    db=self.db,
                    lease_token=self.lease_token,
                    command="swarm",
                    unset_env=("RIKA_NESTED",),
                    task_id=task_id,
                    role="worker",
                    on_event=self.on_event,
                    error_cls=SwarmError,
                )
                if self._is_teardown_active():
                    return
                if not ok_bs:
                    _release_cli_count()
                    self._finish_attempt_and_requeue_or_unfinished(
                        task_id=task_id,
                        attempt_id=attempt_id,
                        retry_count=retry_count,
                        outcome="ERROR",
                        feedback=bs_summary,
                        tier1_status="SKIPPED",
                    )
                    return

            # Worker LLM turn under global per-CLI semaphore (`session_id=None` always!)
            decisions_md = self._read_decisions_md()
            last_diff_text = self._read_task_diff_text(task.get("last_diff_path"))
            all_tasks = self.db.list_swarm_tasks(self.run_id)
            task_handoff = _build_task_handoff_context(
                task,
                all_tasks,
                budget=self.cfg.budgets.handoff_total_max_chars,
            )
            allowed_paths = list(task.get("allowed_paths") or ["*"])
            repo_memory = load_prompt_memory(
                self.repo_root,
                self.cfg,
                target_paths=allowed_paths,
                db=self.db,
            )
            prompt = build_swarm_worker_prompt(
                decisions_md=decisions_md,
                task_key=str(task["task_key"]),
                title=str(task["title"]),
                description=str(task.get("description") or ""),
                acceptance_criteria=list(task.get("acceptance_criteria") or []),
                allowed_paths=allowed_paths,
                last_feedback=task.get("last_feedback"),
                last_diff_text=last_diff_text,
                feedback_max_chars=self.cfg.budgets.swarm_feedback_max_chars,
                diff_max_chars=self.cfg.budgets.swarm_diff_max_chars,
                repo_memory=repo_memory,
                task_handoff=task_handoff,
            )

            adapter, executable = self._get_adapter_tuple(worker_agent)
            try:
                async with self.cli_semaphores[worker_agent]:
                    if self._is_teardown_active():
                        return
                    if self.db.get_agent_health(worker_agent).get("cooldown_until") is not None:
                        _release_cli_count()
                        self.db.finish_swarm_attempt(
                            attempt_id,
                            lease_token=self.lease_token,
                            outcome="RATE_LIMITED",
                            tier1_status="SKIPPED",
                            error_detail=self._bound_error_detail(
                                f"Worker '{worker_agent}' entered cooldown before turn start"
                            ),
                        )
                        self.db.update_swarm_task(
                            task_id,
                            status="QUEUED",
                            last_feedback=f"Worker '{worker_agent}' entered cooldown before turn start; requeuing",
                            lease_token=self.lease_token,
                        )
                        self._write_board()
                        return
                    ok_budget, budget_reason = self._reserve_llm_turn()
                    if not ok_budget:
                        _release_cli_count()
                        self.limit_interrupted_reason = budget_reason
                        self.db.finish_swarm_attempt(
                            attempt_id,
                            lease_token=self.lease_token,
                            outcome="INTERRUPTED",
                            error_detail=self._bound_error_detail(budget_reason),
                        )
                        self.db.update_swarm_task(
                            task_id, status="INTERRUPTED", lease_token=self.lease_token
                        )
                        self._write_board()
                        return
                    self._record_worker_dispatch(worker_agent)
                    self._emit_event(
                        stream_log_path=worker_stream_log,
                        agent_name=worker_agent,
                        text=f"Worker started task #{task_id}",
                        activity="coding",
                        detail=_format_lifecycle_detail("worker", f"task #{task_id}"),
                        task_id=task_id,
                        role="worker",
                    )
                    turn_res = await _run_adapter_turn(
                        adapter,
                        executable=executable,
                        agent_name=worker_agent,
                        prompt=prompt,
                        cwd=worker_wt,
                        staging_dir=worker_staging,
                        stream_log_path=worker_stream_log,
                        mode="WORKTREE_WRITE",
                        session_id=None,
                        timeout_sec=self.cfg.swarm.task_timeout_sec,
                        env=slot_env,
                        db=self.db,
                        lease_token=self.lease_token,
                        task_id=task_id,
                        role="worker",
                        on_event=self.on_event,
                    )
            finally:
                _release_cli_count()

            if self._is_teardown_active():
                return

            turn_err = worktrees.record_turn_outcome(
                db=self.db,
                cfg=self.cfg,
                agent_name=worker_agent,
                res=turn_res,
                lease_token=self.lease_token,
                mode_label="Swarm Worker",
                error_cls=SwarmError,
            )
            if turn_res.status == "RATE_LIMITED":
                new_rl = rate_limit_count + 1
                rl_detail = f"Worker '{worker_agent}' hit 429 RATE_LIMITED"
                if turn_res.stderr_snippet:
                    rl_detail += f": {turn_res.stderr_snippet}"
                self.db.finish_swarm_attempt(
                    attempt_id,
                    lease_token=self.lease_token,
                    outcome="RATE_LIMITED",
                    tier1_status="SKIPPED",
                    error_detail=self._bound_error_detail(rl_detail),
                )
                if new_rl <= self.cfg.swarm.max_rate_limit_retries_per_task:
                    self.db.update_swarm_task(
                        task_id,
                        status="QUEUED",
                        rate_limit_count=new_rl,
                        last_feedback=f"Worker '{worker_agent}' hit 429 RATE_LIMITED; requeuing",
                        lease_token=self.lease_token,
                    )
                else:
                    self.db.update_swarm_task(
                        task_id,
                        status="UNFINISHED",
                        rate_limit_count=new_rl,
                        last_feedback=f"Exceeded max_rate_limit_retries_per_task ({self.cfg.swarm.max_rate_limit_retries_per_task})",
                        lease_token=self.lease_token,
                    )
                self._write_board()
                return

            if turn_err is not None:
                self._record_role_turn_error("worker", worker_agent)
                outcome = "TIMEOUT" if turn_res.status == "TIMEOUT" else "ERROR"
                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome=outcome,
                    feedback=f"Worker '{worker_agent}' {outcome}: {turn_err}",
                    tier1_status="SKIPPED",
                )
                return

            self._record_role_turn_success("worker", worker_agent)

            # Step A: Pre-test diff validation and branch commit BEFORE Tier 1
            prior_oos = self._collect_prior_oos_failures(task, task_id)
            prior_oos_files = sorted({rel for rel, _ in prior_oos})
            prior_oos_cf = {rel.casefold() for rel in prior_oos_files}

            val_res = validate_and_commit_worker_diff(
                repo_root=self.repo_root,
                worktree_path=worker_wt,
                start_commit=start_commit,
                allowed_paths=allowed_paths,
                run_id=self.run_id,
                task_id=task_id,
                attempt_no=attempt_no,
                db=self.db,
                lease_token=self.lease_token,
                task_key=str(task["task_key"]),
            )
            if not val_res.ok:
                raw_err = val_res.error or "Worker diff validation failed"
                escalate_paths: list[str] = []
                if prior_oos and val_res.empty_diff:
                    escalate_paths = prior_oos_files
                elif prior_oos and val_res.violating_paths:
                    escalate_paths = sorted(
                        {
                            p
                            for p in val_res.violating_paths
                            if p.casefold() in prior_oos_cf
                        }
                    )

                if escalate_paths:
                    prefix = _format_scope_prefix("SCOPE_ESCALATION", escalate_paths)
                    fb = f"{prefix}\n{raw_err}"
                    self.cycle_scope_escalated = True
                    self.db.finish_swarm_attempt(
                        attempt_id,
                        lease_token=self.lease_token,
                        outcome="UNFINISHED",
                        tier1_status="SKIPPED",
                        error_detail=self._bound_error_detail(fb),
                    )
                    self.db.update_swarm_task(
                        task_id,
                        status="UNFINISHED",
                        last_feedback=redact_secrets(fb)[
                            : self.cfg.budgets.swarm_feedback_max_chars
                        ],
                        lease_token=self.lease_token,
                    )
                    self._write_board()
                    return

                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome="REDO",
                    feedback=raw_err,
                    tier1_status="SKIPPED",
                )
                return

            assert val_res.diff_rel is not None
            diff_rel = val_res.diff_rel
            diff_text = val_res.diff_text

            # Keep status RUNNING through Step B while persisting last_diff_path
            self.db.update_swarm_task(
                task_id,
                status="RUNNING",
                last_diff_path=diff_rel,
                lease_token=self.lease_token,
            )
            self._write_board()

            # Step B: Drift trial-rebase + Tier 1 checks
            async with self.merge_lock:
                if self._is_teardown_active():
                    return
                try:
                    int_proc = worktrees.run_git(
                        self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=1.5
                    )
                except (worktrees.WorktreeOpError, OSError) as exc:
                    raise SwarmError(f"Failed to read integration HEAD: {exc}") from exc
                last_seen_int_head = int_proc.stdout.strip()
            if self._is_teardown_active():
                return
            if last_seen_int_head != start_commit:
                _reset_git_worktree_clean(worker_wt, abort_ops=True, timeout=1.5)
                rebased_ok, conflict_msg = await self._try_rebase_onto_integration_async(
                    worker_wt, last_seen_int_head
                )
                if self._is_teardown_active():
                    return
                if not rebased_ok:
                    self._finish_attempt_and_requeue_or_unfinished(
                        task_id=task_id,
                        attempt_id=attempt_id,
                        retry_count=retry_count,
                        outcome="CONFLICT",
                        feedback=conflict_msg,
                        tier1_status="SKIPPED",
                        diff_rel=diff_rel,
                    )
                    return
                diff_rel, _, diff_text = await _write_redacted_swarm_diff_async(
                    repo_root=self.repo_root,
                    worktree_path=worker_wt,
                    base_commit=last_seen_int_head,
                    run_id=self.run_id,
                    task_id=task_id,
                    attempt_no=attempt_no,
                    db=self.db,
                    lease_token=self.lease_token,
                    timeout=5.0,
                )
                if self._is_teardown_active():
                    return
                self.db.update_swarm_task(
                    task_id,
                    last_diff_path=diff_rel,
                    lease_token=self.lease_token,
                )
                self._write_board()

            tier1_status, tier1_summary, raw_tier1_failure = await self._run_tier1_checks(
                worker_wt=worker_wt,
                agent_name=worker_agent,
                stream_log_path=worker_stream_log,
                slot_env=slot_env,
                task_id=task_id,
                role="worker",
            )
            if self._is_teardown_active():
                return

            if tier1_status == "FAILED":
                failure_source = raw_tier1_failure or _strip_leading_pass_summaries(tier1_summary)
                all_failures = parse_tier1_failures(failure_source, worker_wt)
                tier1_failures_json = json.dumps(all_failures)
                cur_oos = filter_oos_failures(all_failures, allowed_paths)
                if cur_oos:
                    prior_keys = {(rel.casefold(), node) for rel, node in prior_oos}
                    overlap_pairs = [
                        (rel, node)
                        for (rel, node) in cur_oos
                        if (rel.casefold(), node) in prior_keys
                    ]
                    if overlap_pairs:
                        overlap_files = sorted({rel for rel, _ in overlap_pairs})
                        prefix = _format_scope_prefix("SCOPE_ESCALATION", overlap_files)
                        fb = f"{prefix}\n{tier1_summary}"
                        self.cycle_scope_escalated = True
                        self.db.finish_swarm_attempt(
                            attempt_id,
                            lease_token=self.lease_token,
                            outcome="UNFINISHED",
                            tier1_status="FAILED",
                            tier1_summary=tier1_summary,
                            tier1_failures_json=tier1_failures_json,
                            diff_path=diff_rel,
                            error_detail=self._bound_error_detail(fb),
                        )
                        self.db.update_swarm_task(
                            task_id,
                            status="UNFINISHED",
                            last_feedback=redact_secrets(fb)[
                                : self.cfg.budgets.swarm_feedback_max_chars
                            ],
                            last_diff_path=diff_rel,
                            lease_token=self.lease_token,
                        )
                        self._write_board()
                        return

                    cur_oos_files = sorted({rel for rel, _ in cur_oos})
                    if retry_count >= self.cfg.swarm.max_retries_per_task:
                        prefix = _format_scope_prefix("SCOPE_ESCALATION", cur_oos_files)
                        self.cycle_scope_escalated = True
                    else:
                        prefix = _format_scope_prefix("OUT_OF_SCOPE_TEST_HINT", cur_oos_files)
                    fb = f"{prefix}\n{tier1_summary}"
                else:
                    fb = tier1_summary

                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome="REDO",
                    feedback=fb,
                    tier1_status="FAILED",
                    tier1_summary=tier1_summary,
                    tier1_failures_json=tier1_failures_json,
                    diff_rel=diff_rel,
                )
                return

            # Step C: Enter VERIFYING and run Tier 2 Verifier (keeps allowed_paths lock active!)
            self.db.update_swarm_task(
                task_id,
                status="VERIFYING",
                last_diff_path=diff_rel,
                lease_token=self.lease_token,
            )
            self._write_board()
            ver_result = await self._run_tier2_verifier_loop(
                task=task,
                attempt_id=attempt_id,
                attempt_no=attempt_no,
                worker_agent=worker_agent,
                worker_wt=worker_wt,
                tier1_summary=tier1_summary,
                diff_text=diff_text,
            )
            if self._is_teardown_active():
                return
            if ver_result is None:
                # All verifiers failed/429'd or LLM turn cap hit: mark task INTERRUPTED preserving branch!
                self.db.finish_swarm_attempt(
                    attempt_id,
                    lease_token=self.lease_token,
                    outcome="INTERRUPTED",
                    tier1_status=tier1_status,
                    tier1_summary=tier1_summary,
                    diff_path=diff_rel,
                    error_detail=self._bound_error_detail(
                        self.limit_interrupted_reason
                        or "All eligible verifiers failed or interrupted"
                    ),
                )
                self.db.update_swarm_task(
                    task_id,
                    status="INTERRUPTED",
                    last_diff_path=diff_rel,
                    last_feedback=self.limit_interrupted_reason or "Verification interrupted",
                    lease_token=self.lease_token,
                )
                self._write_board()
                return

            verifier_agent, is_cross_cli, verdict = ver_result
            if verdict.verdict == "REDO":
                fb = f"{verdict.summary}\n{verdict.fix_instructions}".strip()
                self._finish_attempt_and_requeue_or_unfinished(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    retry_count=retry_count,
                    outcome="REDO",
                    feedback=fb,
                    tier1_status=tier1_status,
                    tier1_summary=tier1_summary,
                    tier2_verdict="REDO",
                    tier2_summary=verdict.summary,
                    verdict_json=verdict.model_dump_json(),
                    verifier_agent=verifier_agent,
                    diff_rel=diff_rel,
                )
                return

            if verdict.verdict in ("INVALID", "UNFINISHED"):
                fb = f"{verdict.summary}\n{verdict.fix_instructions}".strip()
                self.db.finish_swarm_attempt(
                    attempt_id,
                    lease_token=self.lease_token,
                    outcome=verdict.verdict,
                    verifier_agent=verifier_agent,
                    tier1_status=tier1_status,
                    tier1_summary=tier1_summary,
                    tier2_verdict=verdict.verdict,
                    tier2_summary=verdict.summary,
                    verdict_json=verdict.model_dump_json(),
                    diff_path=diff_rel,
                    error_detail=self._bound_error_detail(fb),
                )
                self.db.update_swarm_task(
                    task_id,
                    status=verdict.verdict,
                    verifier_agent=verifier_agent,
                    last_feedback=redact_secrets(fb)[: self.cfg.budgets.swarm_feedback_max_chars],
                    last_diff_path=diff_rel,
                    lease_token=self.lease_token,
                )
                self._write_board()
                return

            # Verdict == FINISHED -> two-phase merge directly under `merge_lock`
            ver_log_path = (
                self.streams_dir
                / f"swarm_{self.run_id}_t{task_id}_a{attempt_no}_verifier_{verifier_agent}.ndjson"
            )
            async with self.merge_lock:
                if self._is_teardown_active():
                    return
                merge_committed = await self._atomic_merge_under_lock(
                    task_id=task_id,
                    attempt_id=attempt_id,
                    attempt_no=attempt_no,
                    retry_count=retry_count,
                    worker_wt=worker_wt,
                    worker_branch=worker_branch,
                    verifier_agent=verifier_agent,
                    is_cross_cli=is_cross_cli,
                    verdict=verdict,
                    last_seen_int_head=last_seen_int_head,
                    tier1_status=tier1_status,
                    tier1_summary=tier1_summary,
                    diff_rel=diff_rel,
                    slot_env=slot_env,
                    ver_log_path=ver_log_path,
                    diff_text=diff_text,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _release_cli_count()
            if (
                isinstance(exc, LeaseError)
                or isinstance(exc.__cause__, LeaseError)
                or (self.heartbeat_task is not None and self.heartbeat_task.done())
            ):
                raise
            if not self._is_teardown_active() and not merge_committed:
                try:
                    if attempt_id is not None:
                        self._finish_attempt_and_requeue_or_unfinished(
                            task_id=task_id,
                            attempt_id=attempt_id,
                            retry_count=retry_count,
                            outcome="ERROR",
                            feedback=f"Internal worker pipeline error: {exc}",
                            tier1_status="SKIPPED",
                        )
                    else:
                        pre_err = f"Pre-attempt worker setup failed: {exc}"
                        try:
                            self.db.create_failed_swarm_attempt(
                                task_id=task_id,
                                run_id=self.run_id,
                                worker_agent=worker_agent,
                                start_commit=start_commit or self.run_base_commit,
                                error_detail=pre_err,
                                outcome="ERROR",
                                tier1_status="SKIPPED",
                                worktree_path=None,
                                tier1_checks_configured=tier1_configured,
                                lease_token=self.lease_token,
                            )
                        except LeaseError:
                            raise
                        except sqlite3.Error:
                            pass
                        self._requeue_or_unfinished_task(
                            task_id=task_id,
                            retry_count=retry_count,
                            feedback=pre_err,
                        )
                except LeaseError:
                    raise
                except sqlite3.Error:
                    pass
        finally:
            _release_cli_count()
            _release_slot()
            if wt_add_started and worker_wt is not None and not self._is_teardown_active():
                async with self.worktree_lock:
                    if not self._is_teardown_active():
                        try:
                            if is_link_or_junction(worker_wt):
                                try:
                                    worker_wt.unlink()
                                except OSError:
                                    shutil.rmtree(worker_wt, ignore_errors=True)
                            else:
                                await worktrees.run_git_async(
                                    self.repo_root,
                                    ["worktree", "remove", "--force", str(worker_wt)],
                                    timeout=15.0,
                                )
                                if worker_wt.exists() or is_link_or_junction(worker_wt):
                                    if is_link_or_junction(worker_wt):
                                        try:
                                            worker_wt.unlink()
                                        except OSError:
                                            pass
                                    else:
                                        shutil.rmtree(worker_wt, ignore_errors=True)
                        except (worktrees.WorktreeOpError, SwarmError, OSError):
                            pass
                        try:
                            await worktrees.run_git_async(
                                self.repo_root, ["worktree", "prune"], timeout=15.0
                            )
                        except (worktrees.WorktreeOpError, SwarmError, OSError):
                            pass
                        if attempt_id is None and created_worker_branch is not None:
                            try:
                                await worktrees.run_git_async(
                                    self.repo_root,
                                    ["branch", "-D", created_worker_branch],
                                    timeout=15.0,
                                )
                            except (worktrees.WorktreeOpError, SwarmError, OSError):
                                pass

    def _dispatch_ready_tasks(self) -> tuple[int, bool]:
        """Dispatch dependency- & scope-ready `QUEUED` tasks; return `(dispatched, all_cooled_down)`."""
        run = self.db.get_swarm_run(self.run_id)
        if run is None or run["status"] == "PAUSING":
            self._last_dispatch_saw_ready = False
            return 0, False

        tasks = self.db.list_swarm_tasks(self.run_id)
        tasks_by_key = {str(t["task_key"]): t for t in tasks}
        active_locked_paths = [
            list(t.get("allowed_paths") or ["*"])
            for t in tasks
            if t["status"] in ("RUNNING", "VERIFYING")
        ]

        dispatched = 0
        saw_ready_task = False
        for task in tasks:
            if self.slot_queue.empty():
                break
            if task["status"] != "QUEUED":
                continue

            deps = list(task.get("depends_on") or [])
            if any(
                dep not in tasks_by_key or tasks_by_key[dep]["status"] != "FINISHED"
                for dep in deps
            ):
                continue

            task_paths = list(task.get("allowed_paths") or ["*"])
            if any(paths_conflict(task_paths, locked) for locked in active_locked_paths):
                continue

            saw_ready_task = True
            worker_agent = self._select_worker_agent(task)
            if worker_agent is None:
                break

            ok_budget, budget_reason = self._can_spend_llm_turn()
            if not ok_budget:
                self.limit_interrupted_reason = budget_reason
                break

            slot = self.slot_queue.get_nowait()
            task_id = int(task["id"])
            self.active_cli_counts[worker_agent] = self.active_cli_counts.get(worker_agent, 0) + 1
            self.db.update_swarm_task(
                task_id,
                status="RUNNING",
                assigned_agent=worker_agent,
                lease_token=self.lease_token,
            )
            active_locked_paths.append(task_paths)
            coro_task = asyncio.create_task(
                self._run_task_pipeline(task_id, worker_agent, slot)
            )
            self.active_worker_tasks[coro_task] = task_id
            dispatched += 1
            self.cycle_dispatched = True

        self._last_dispatch_saw_ready = saw_ready_task
        if dispatched > 0:
            self._write_board()

        if dispatched == 0 and saw_ready_task and not self.active_worker_tasks:
            now = _utc_now()
            effective_workers = self._effective_worker_agents()
            all_cooled = bool(effective_workers) and all(
                self.db.get_agent_health(name, now_utc=now).get("cooldown_until") is not None
                for name in effective_workers
            )
            return 0, all_cooled
        return dispatched, False

    def _has_runnable_or_pending_tasks(self) -> bool:
        tasks = self.db.list_swarm_tasks(self.run_id)
        tasks_by_key = {str(t["task_key"]): t for t in tasks}
        memo: dict[str, bool] = {}
        visiting: set[str] = set()

        def _is_transitively_runnable(tkey: str) -> bool:
            if tkey in memo:
                return memo[tkey]
            if tkey in visiting:
                return False
            row = tasks_by_key.get(tkey)
            if row is None:
                memo[tkey] = False
                return False
            st = str(row["status"])
            if st == "FINISHED" or st in ("RUNNING", "VERIFYING", "REDO"):
                memo[tkey] = True
                return True
            if st != "QUEUED":
                memo[tkey] = False
                return False
            visiting.add(tkey)
            deps_ok = all(
                _is_transitively_runnable(str(dep))
                for dep in (row.get("depends_on") or [])
            )
            visiting.remove(tkey)
            memo[tkey] = deps_ok
            return deps_ok

        for task in tasks:
            st = str(task["status"])
            if st in ("RUNNING", "VERIFYING", "REDO"):
                return True
            if st == "QUEUED" and _is_transitively_runnable(str(task["task_key"])):
                return True
        return False

    async def _wait_for_active_or_control(self) -> None:
        """Wait for any worker task, `wake_event`, `heartbeat_task`, or `<= 0.5s` poll."""
        wake_wait = asyncio.create_task(self.wake_event.wait())
        watch: set[asyncio.Task[Any]] = {wake_wait, *self.active_worker_tasks.keys()}
        if self.heartbeat_task is not None:
            watch.add(self.heartbeat_task)
        done, _ = await asyncio.wait(
            watch, timeout=_MAX_COOLDOWN_POLL_SLICE_SEC, return_when=asyncio.FIRST_COMPLETED
        )
        if not wake_wait.done():
            wake_wait.cancel()
            await asyncio.gather(wake_wait, return_exceptions=True)

        if self.heartbeat_task is not None and self.heartbeat_task in done:
            self._latch_aborted_cleanup()
            await worktrees.abort_on_heartbeat_done(
                self.heartbeat_task,
                set(self.active_worker_tasks),
                list(self.active_worker_tasks),
                error_cls=SwarmError,
                label="swarm execution",
            )

        for task in done:
            if task in self.active_worker_tasks:
                self.active_worker_tasks.pop(task, None)
                if not task.cancelled():
                    exc = task.exception()
                    if exc is not None:
                        if isinstance(exc, LeaseError):
                            raise SwarmError(
                                f"Domain lease lost during swarm execution: {exc}"
                            ) from exc
                        raise exc

    async def run(self) -> SwarmRunSummary:
        """Main coordinator orchestration loop."""
        self.heartbeat_task = asyncio.create_task(
            worktrees.heartbeat_loop(
                self.db,
                self.lease_token,
                interval_sec=lambda: _HEARTBEAT_INTERVAL_SEC,
                ttl_sec=_LEASE_TTL_SEC,
            )
        )
        try:
            self._process_pending_controls()
            if self.abort_mode is not None:
                return await self._abort_and_finalize()

            await self._auto_heal_stale_error_agents()
            self._process_pending_controls()
            if self.abort_mode is not None:
                return await self._abort_and_finalize()

            # Cycle 0 planning ONLY when cycle_count == 0 and len(existing_tasks) == 0
            existing_tasks = self.db.list_swarm_tasks(self.run_id)
            if self.cycle_count == 0 and len(existing_tasks) == 0:
                outcome, reason = await self._run_orchestrator_cycle(0)
                if outcome == "ABORT":
                    return await self._abort_and_finalize()
                if outcome == "COMPLETED":
                    run_row = self.db.get_swarm_run(self.run_id)
                    assert run_row is not None
                    return _build_run_summary(run_row, self.db.list_swarm_tasks(self.run_id))
                if outcome == "PAUSED":
                    return await self._finalize_paused(reason or "Paused")
                if outcome == "FAILED":
                    return await self._finalize_failed(reason or "Failed")
                if outcome == "INTERRUPTED":
                    return await self._finalize_interrupted(reason or "Interrupted")

            while True:
                if self.heartbeat_task.done():
                    self._latch_aborted_cleanup()
                    await worktrees.abort_on_heartbeat_done(
                        self.heartbeat_task,
                        set(self.active_worker_tasks),
                        list(self.active_worker_tasks),
                        error_cls=SwarmError,
                        label="swarm execution",
                    )

                self._process_pending_controls()
                if self.abort_mode is not None:
                    return await self._abort_and_finalize()

                if self._remaining_wall_sec() <= 0.0:
                    return await self._finalize_interrupted(
                        f"Reached max_wall_time_sec ({self.cfg.swarm.max_wall_time_sec}s)"
                    )

                run_row = self.db.get_swarm_run(self.run_id)
                assert run_row is not None
                run_status = str(run_row["status"])

                if run_status != "PAUSING" and self.limit_interrupted_reason is None:
                    dispatched, all_cooled = self._dispatch_ready_tasks()
                    if all_cooled:
                        effective_workers = self._effective_worker_agents()
                        can_wait, shortest = self._compute_cooldown_wait(effective_workers)
                        if can_wait and shortest is not None:
                            await self._sleep_interruptibly(shortest + 0.05)
                            continue
                        return await self._finalize_paused(
                            f"All enabled CLIs in cooldown exceeding max_cooldown_wait_sec ({shortest:.0f}s)"
                            if shortest is not None
                            else "All enabled CLIs in cooldown"
                        )
                    if (
                        dispatched == 0
                        and self._last_dispatch_saw_ready
                        and not self.active_worker_tasks
                        and self.limit_interrupted_reason is None
                    ):
                        await self._sleep_interruptibly(0.5)
                        continue

                if self.limit_interrupted_reason is not None and not self.active_worker_tasks:
                    return await self._finalize_interrupted(self.limit_interrupted_reason)

                if self.active_worker_tasks:
                    await self._wait_for_active_or_control()
                    continue

                # Active worker batch has drained!
                if run_status == "PAUSING":
                    # Re-verify still PAUSING (a RESUME control could have cleared PAUSING -> RUNNING)
                    latest_run = self.db.get_swarm_run(self.run_id)
                    if latest_run is not None and latest_run["status"] == "PAUSING":
                        return await self._finalize_paused("Paused gracefully by user")
                    continue

                if self.limit_interrupted_reason is not None:
                    return await self._finalize_interrupted(self.limit_interrupted_reason)

                # If ready QUEUED tasks exist (e.g. injected right as active finished), dispatch before orchestrator
                if self._has_runnable_or_pending_tasks():
                    continue

                # Evaluate batch progress at drain
                deferred_no_progress = False
                if self.cycle_dispatched:
                    if self.cycle_merged_count >= 1:
                        self.no_progress_count = 0
                        self.scope_grace_used = 0
                        self.db.update_swarm_run(
                            self.run_id,
                            no_progress_count=self.no_progress_count,
                            scope_grace_used=self.scope_grace_used,
                            lease_token=self.lease_token,
                        )
                    elif self.cycle_scope_escalated and self.scope_grace_used == 0:
                        self.scope_grace_used = 1
                        deferred_no_progress = True
                        self.db.update_swarm_run(
                            self.run_id,
                            scope_grace_used=self.scope_grace_used,
                            lease_token=self.lease_token,
                        )
                    else:
                        self.no_progress_count += 1
                        self.db.update_swarm_run(
                            self.run_id,
                            no_progress_count=self.no_progress_count,
                            lease_token=self.lease_token,
                        )
                    self.cycle_merged_count = 0
                    self.cycle_dispatched = False
                    self.cycle_scope_escalated = False
                    if (
                        not deferred_no_progress
                        and self.no_progress_count >= self.cfg.swarm.no_progress_cycle_limit
                    ):
                        return await self._finalize_interrupted(
                            f"Reached no_progress_cycle_limit ({self.cfg.swarm.no_progress_cycle_limit})"
                        )

                if self.cycle_count >= self.cfg.swarm.max_cycles:
                    return await self._finalize_interrupted(
                        f"Reached max_cycles ({self.cfg.swarm.max_cycles})"
                    )

                self.cycle_count += 1
                self.db.update_swarm_run(
                    self.run_id,
                    cycle_count=self.cycle_count,
                    lease_token=self.lease_token,
                )
                outcome, reason = await self._run_orchestrator_cycle(self.cycle_count)
                if outcome == "ABORT":
                    return await self._abort_and_finalize()
                if outcome == "COMPLETED":
                    final_row = self.db.get_swarm_run(self.run_id)
                    assert final_row is not None
                    return _build_run_summary(final_row, self.db.list_swarm_tasks(self.run_id))
                if outcome == "PAUSED":
                    return await self._finalize_paused(reason or "Paused")
                if outcome == "FAILED":
                    return await self._finalize_failed(reason or "Failed")
                if outcome == "INTERRUPTED":
                    return await self._finalize_interrupted(reason or "Interrupted")
                if deferred_no_progress and not self._has_runnable_or_pending_tasks():
                    self.no_progress_count += 1
                    self.db.update_swarm_run(
                        self.run_id,
                        no_progress_count=self.no_progress_count,
                        lease_token=self.lease_token,
                    )
                    if self.no_progress_count >= self.cfg.swarm.no_progress_cycle_limit:
                        return await self._finalize_interrupted(
                            f"Reached no_progress_cycle_limit ({self.cfg.swarm.no_progress_cycle_limit})"
                        )
        finally:
            self.teardown_start = time.monotonic()
            self._latch_aborted_cleanup()
            if self.heartbeat_task is not None:
                try:
                    if not self.heartbeat_task.done():
                        self.heartbeat_task.cancel()
                    await asyncio.wait({self.heartbeat_task}, timeout=0.05)
                except asyncio.CancelledError:
                    self.teardown_cancelled = True
                    for task in list(self.active_worker_tasks):
                        if task.done():
                            _consume_task_exception(task)
                        else:
                            task.cancel()
                            task.add_done_callback(_consume_task_exception)
                    raise
                finally:
                    if self.heartbeat_task.done():
                        _consume_task_exception(self.heartbeat_task)
                    else:
                        self.heartbeat_task.add_done_callback(_consume_task_exception)

            timed_out, cancelled = await self._cancel_and_drain_workers(timeout=0.25)
            if timed_out:
                self.worker_drain_timed_out = True
            if cancelled:
                self.teardown_cancelled = True
                raise asyncio.CancelledError()


def _recover_aborted_coordinator_state(
    *,
    repo_root: Path,
    rika_dir: Path,
    db: Database,
    cfg: RikaConfig | None,
    run_id: str,
    lease_token: str,
    exc: BaseException,
    fast_teardown: bool = False,
    skip_git_recovery: bool = False,
) -> None:
    """Persist `'INTERRUPTED'` state, optionally reconcile git, and refresh board after abort."""
    try:
        run_row = db.get_swarm_run(run_id)
    except sqlite3.Error:
        return
    if run_row is None or str(run_row["status"]) not in ("RUNNING", "PAUSING"):
        return

    reason = (
        "Aborted unexpectedly: coordinator cancelled"
        if isinstance(exc, asyncio.CancelledError)
        else redact_secrets(f"Aborted unexpectedly: {exc!r}")
    )

    lease_lost = False
    try:
        for task in db.list_swarm_tasks(run_id):
            if task["status"] in ("RUNNING", "VERIFYING"):
                db.update_swarm_task(
                    int(task["id"]), status="INTERRUPTED", lease_token=lease_token
                )
        recov_max_chars = (
            cfg.budgets.swarm_feedback_max_chars
            if cfg is not None
            else RikaConfig().budgets.swarm_feedback_max_chars
        )
        recov_detail = (
            worktrees.bound_summary(reason.strip(), max_chars=recov_max_chars)
            if reason.strip()
            else None
        )
        for att in db.list_swarm_task_attempts(run_id):
            if att["outcome"] == "RUNNING":
                db.finish_swarm_attempt(
                    int(att["id"]),
                    lease_token=lease_token,
                    outcome="INTERRUPTED",
                    error_detail=recov_detail,
                )
        db.update_swarm_run(
            run_id,
            status="INTERRUPTED",
            stop_reason=reason,
            lease_token=lease_token,
        )
    except LeaseError:
        lease_lost = True
        try:
            db.recover_aborted_swarm_run(
                run_id,
                status="INTERRUPTED",
                stop_reason=reason,
                lease_token=None,
                log_error=True,
            )
        except sqlite3.Error:
            return
    except sqlite3.Error:
        return

    recovery_cfg = cfg
    if recovery_cfg is None:
        try:
            recovery_cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
        except (SwarmError, OSError, ValueError):
            recovery_cfg = RikaConfig()

    if not skip_git_recovery:
        try:
            if not lease_lost:
                try:
                    reconcile_swarm_git_recovery(
                        repo_root,
                        recovery_cfg,
                        db,
                        lease_token=lease_token,
                        fast_teardown=fast_teardown,
                    )
                except LeaseError:
                    lease_lost = True
                    reconcile_swarm_git_recovery(
                        repo_root,
                        recovery_cfg,
                        db,
                        lease_token=None,
                        fast_teardown=fast_teardown,
                    )
            else:
                reconcile_swarm_git_recovery(
                    repo_root,
                    recovery_cfg,
                    db,
                    lease_token=None,
                    fast_teardown=fast_teardown,
                )
        except (SwarmError, worktrees.WorktreeOpError, OSError, sqlite3.Error):
            pass

    try:
        if not lease_lost:
            try:
                _write_swarm_board(repo_root, recovery_cfg, db, run_id, lease_token)
            except LeaseError:
                lease_lost = True
                _write_swarm_board(
                    repo_root, recovery_cfg, db, run_id, None, verify_lease=False
                )
        else:
            _write_swarm_board(
                repo_root, recovery_cfg, db, run_id, None, verify_lease=False
            )
    except (SwarmError, queries.QueryError, OSError, sqlite3.Error):
        pass


async def execute_swarm_coordinator(
    repo_root: Path,
    run_id: str,
    *,
    lease_token: str | None = None,
    wake_event: asyncio.Event | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> SwarmRunSummary:
    """Run the async Swarm Coordinator for `run_id`, adopting or acquiring the `'swarm'` lease."""
    if lease_token is None:
        repo_root, rika_dir, real_rika, db = _open_initialized_domain(repo_root)
        pre_run = ReadOnlyDatabase(db.db_path).get_swarm_run(run_id)
        was_running = pre_run is not None and str(pre_run["status"]) == "RUNNING"
        db.reconcile_startup_recovery(reap_process_tree)
        try:
            lease_token = db.acquire_lease(
                command="swarm",
                owner_pid=os.getpid(),
                owner_create_time=get_process_create_time(os.getpid()),
                ttl_sec=_LEASE_TTL_SEC,
            )
        except LeaseError as exc:
            raise SwarmError(f"Could not acquire domain lease: {exc}", status_code=409) from exc
        if was_running:
            cur_run = db.get_swarm_run(run_id)
            if (
                cur_run is not None
                and str(cur_run["status"]) == "INTERRUPTED"
                and cur_run.get("cleaned_at") is None
                and cur_run.get("promoted_at") is None
            ):
                db.update_swarm_run(
                    run_id,
                    status="RUNNING",
                    stop_reason=None,
                    finished_at=None,
                    lease_token=lease_token,
                )
    else:
        repo_root, rika_dir, real_rika, db = _open_initialized_domain(repo_root)

    cfg: RikaConfig | None = None
    runtime: _SwarmRuntime | None = None
    try:
        cfg = worktrees.load_config_or_raise(rika_dir, error_cls=SwarmError)
        runtime = _SwarmRuntime(
            repo_root=repo_root,
            rika_dir=rika_dir,
            real_rika=real_rika,
            cfg=cfg,
            db=db,
            run_id=run_id,
            lease_token=lease_token,
            wake_event=wake_event or asyncio.Event(),
            on_event=on_event,
        )
        return await runtime.run()
    except BaseException as exc:
        teardown_start = (
            runtime.teardown_start
            if runtime is not None and runtime.teardown_start is not None
            else time.monotonic()
        )
        teardown_cancelled = bool(runtime is not None and runtime.teardown_cancelled)
        worker_drain_timed_out = bool(runtime is not None and runtime.worker_drain_timed_out)
        reap_cancelled = False
        reap_timed_out = False
        cancel_during_reap: asyncio.CancelledError | None = None

        if runtime is not None and not (teardown_cancelled or worker_drain_timed_out):
            reap_budget = min(0.25, max(0.0, 0.40 - (time.monotonic() - teardown_start)))
            if reap_budget > 0.0:
                try:
                    await asyncio.wait_for(
                        runtime._reap_active_swarm_subprocesses(),
                        timeout=reap_budget,
                    )
                except asyncio.CancelledError as c_exc:
                    reap_cancelled = True
                    cancel_during_reap = c_exc
                except TimeoutError:
                    reap_timed_out = True
                except Exception:
                    pass
            else:
                reap_timed_out = True

        skip_git_recovery = (
            teardown_cancelled
            or worker_drain_timed_out
            or reap_cancelled
            or reap_timed_out
            or (time.monotonic() - teardown_start) >= 0.30
        )
        _recover_aborted_coordinator_state(
            repo_root=repo_root,
            rika_dir=rika_dir,
            db=db,
            cfg=cfg,
            run_id=run_id,
            lease_token=lease_token,
            exc=exc,
            fast_teardown=True,
            skip_git_recovery=skip_git_recovery,
        )
        if cancel_during_reap is not None and not isinstance(exc, asyncio.CancelledError):
            raise cancel_during_reap
        raise
    finally:
        try:
            db.release_lease(lease_token)
        except LeaseError:
            pass


def start_swarm(
    repo_root: Path,
    goal: str | None = None,
    *,
    from_brief: bool = False,
    orchestrator_agent: str | None = None,
    verifier_agent: str | None = None,
    max_workers: int | None = None,
    review_plan: bool = False,
    allow_dirty: bool = False,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> SwarmRunSummary:
    """Synchronously prepare and execute a new Swarm run."""
    run_id, lease_token, _ = prepare_swarm_start(
        repo_root,
        goal=goal,
        from_brief=from_brief,
        orchestrator_agent=orchestrator_agent,
        verifier_agent=verifier_agent,
        max_workers=max_workers,
        review_plan=review_plan,
        allow_dirty=allow_dirty,
        hold_lease=True,
    )
    try:
        return asyncio.run(
            execute_swarm_coordinator(
                repo_root,
                run_id,
                lease_token=lease_token,
                on_event=on_event,
            )
        )
    except BaseException:
        if lease_token is not None:
            try:
                Database(Path(repo_root) / ".rika" / "state.sqlite").release_lease(lease_token)
            except (LeaseError, sqlite3.Error):
                pass
        raise


def resume_swarm(
    repo_root: Path,
    *,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> SwarmRunSummary:
    """Synchronously resume an interrupted, paused, or pausing Swarm run."""
    run_id, lease_token, run_row, woke_existing = prepare_swarm_resume(
        repo_root, hold_lease=True
    )
    if woke_existing:
        db = Database(Path(repo_root) / ".rika" / "state.sqlite")
        return _build_run_summary(run_row, db.list_swarm_tasks(run_id))

    try:
        return asyncio.run(
            execute_swarm_coordinator(
                repo_root,
                run_id,
                lease_token=lease_token,
                on_event=on_event,
            )
        )
    except BaseException:
        if lease_token is not None:
            try:
                Database(Path(repo_root) / ".rika" / "state.sqlite").release_lease(lease_token)
            except (LeaseError, sqlite3.Error):
                pass
        raise


__all__ = [
    "SwarmCleanSummary",
    "SwarmError",
    "SwarmPromoteResult",
    "SwarmRunSummary",
    "WorkerDiffCommitResult",
    "cancel_swarm",
    "clean_swarm",
    "edit_swarm_task",
    "execute_swarm_coordinator",
    "filter_oos_failures",
    "inject_swarm_task",
    "override_swarm_task",
    "parse_porcelain_z_paths",
    "parse_tier1_failures",
    "pause_swarm",
    "prepare_swarm_resume",
    "prepare_swarm_start",
    "promote_swarm",
    "reconcile_swarm_git_recovery",
    "render_swarm_board_md",
    "resume_swarm",
    "select_verifier_agent",
    "start_swarm",
    "update_swarm_config",
    "validate_and_commit_worker_diff",
]
