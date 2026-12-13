"""Pre/post READ_ONLY workspace cleanliness snapshot and SHA-256 drift guard."""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

_HASH_CHUNK_SIZE = 65536
_NON_GIT_SKIP_DIRS = frozenset({".git", ".rika", "__pycache__", ".venv"})
_RIKA_SQLITE_FILES = frozenset({"state.sqlite", "state.sqlite-wal", "state.sqlite-shm"})


class CleanlinessError(RuntimeError):
    """Raised when workspace cleanliness inspection fails inside a git repository."""


@dataclass(slots=True)
class WorkspaceSnapshot:
    """Captured workspace and `.rika/` file digests before or after a round."""

    is_git_repo: bool
    rika_hashes: dict[str, str]
    worktree_hashes: dict[str, str]
    git_status_lines: list[str]


def _sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest for a regular file in streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _entry_digest(path: Path) -> str | None:
    """Return a SHA-256 digest for a regular file or `SYMLINK:<target>` for a symlink."""
    if path.is_symlink():
        return f"SYMLINK:{os.readlink(path)}"
    if path.is_file():
        return _sha256_file(path)
    return None


def _is_rika_rel_path(rel_posix: str) -> bool:
    """Return True if a normalized POSIX relative path lives under `.rika/`."""
    return rel_posix == ".rika" or rel_posix.startswith(".rika/")


def _detect_git_repo_root(workspace_root: Path) -> bool:
    """Return True iff workspace_root is the exact top-level root of a git repo."""
    has_dot_git = (workspace_root / ".git").exists()
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace_root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        if has_dot_git:
            raise CleanlinessError("git executable not found for git repository") from exc
        return False

    if proc.returncode != 0:
        if "not a git repository" in proc.stderr.lower() or not has_dot_git:
            return False
        raise CleanlinessError(
            f"git rev-parse --show-toplevel failed ({proc.returncode}): {proc.stderr.strip()}"
        )

    toplevel = proc.stdout.rstrip("\r\n")
    if not toplevel:
        return False
    return os.path.normcase(os.path.realpath(toplevel)) == os.path.normcase(
        os.path.realpath(workspace_root)
    )


def _parse_porcelain_paths(line: str) -> list[str]:
    """Extract repo-relative path(s) from a `git status --porcelain` line."""
    if len(line) < 4:
        return []
    status_xy = line[:2]
    raw_path = line[3:]
    if not raw_path:
        return []
    if ("R" in status_xy or "C" in status_xy) and " -> " in raw_path:
        old_path, new_path = raw_path.split(" -> ", 1)
        return [p for p in (old_path, new_path) if p]
    return [raw_path]


def _capture_git_worktree(workspace_root: Path) -> tuple[list[str], dict[str, str]]:
    """Capture raw porcelain status lines and SHA-256 hashes of dirty/untracked files."""
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(workspace_root),
            "-c",
            "core.quotepath=false",
            "status",
            "--porcelain",
            "-uall",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        raise CleanlinessError(
            f"git status --porcelain failed ({proc.returncode}): {proc.stderr.strip()}"
        )

    # Never call .strip() on stdout or .lstrip() on lines: leading space in " M file" is semantic.
    status_lines = [line for line in proc.stdout.splitlines() if line]
    worktree_hashes: dict[str, str] = {}

    for line in status_lines:
        for rel_raw in _parse_porcelain_paths(line):
            rel_path = Path(rel_raw)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                continue
            rel_posix = rel_path.as_posix()
            if _is_rika_rel_path(rel_posix):
                continue
            target = workspace_root / rel_path
            if (digest := _entry_digest(target)) is not None:
                worktree_hashes[rel_posix] = digest

    return status_lines, worktree_hashes


def _walk_hash_tree(
    root: Path,
    *,
    skip_dirs: frozenset[str] = frozenset(),
    skip_rel_files: frozenset[str] = frozenset(),
) -> dict[str, str]:
    """Walk `root` without following symlinks and map relative POSIX paths to digests."""
    hashes: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            if name in skip_dirs:
                continue
            candidate = current / name
            if candidate.is_symlink():
                rel_posix = candidate.relative_to(root).as_posix()
                hashes[rel_posix] = f"SYMLINK:{os.readlink(candidate)}"
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            candidate = current / name
            rel_posix = candidate.relative_to(root).as_posix()
            if rel_posix in skip_rel_files and not candidate.is_symlink():
                continue
            if (digest := _entry_digest(candidate)) is not None:
                hashes[rel_posix] = digest
    return hashes


def _capture_non_git_worktree(workspace_root: Path) -> dict[str, str]:
    """Walk non-git directory skipping ignored subtrees and hash regular files/symlinks."""
    return _walk_hash_tree(workspace_root, skip_dirs=_NON_GIT_SKIP_DIRS)


def _capture_rika_hashes(workspace_root: Path) -> dict[str, str]:
    """Hash regular files and symlinks under `.rika/` except mutable SQLite state files."""
    rika_dir = workspace_root / ".rika"
    if rika_dir.is_symlink():
        return {".": f"SYMLINK:{os.readlink(rika_dir)}"}
    if not rika_dir.is_dir():
        return {}
    return _walk_hash_tree(rika_dir, skip_rel_files=_RIKA_SQLITE_FILES)


def _diff_hash_maps(
    before: dict[str, str],
    after: dict[str, str],
    *,
    label: str,
    prefix: str = "",
) -> list[str]:
    """Return human-readable drift descriptions between two path->digest mappings."""
    drift: list[str] = []
    all_keys = sorted(set(before) | set(after))
    for key in all_keys:
        display = f"{prefix}{key}"
        in_before = key in before
        in_after = key in after
        if not in_before and in_after:
            drift.append(f"{label} file added: {display}")
        elif in_before and not in_after:
            drift.append(f"{label} file deleted: {display}")
        elif before[key] != after[key]:
            drift.append(f"{label} file modified: {display}")
    return drift


def non_rika_status_lines(lines: list[str]) -> list[str]:
    """Filter out porcelain entries under `.rika/` so unignored `.rika/` doesn't skew status."""
    filtered: list[str] = []
    for line in lines:
        paths = _parse_porcelain_paths(line)
        if paths and all(_is_rika_rel_path(Path(p).as_posix()) for p in paths):
            continue
        filtered.append(line)
    return filtered


_non_rika_status_lines = non_rika_status_lines


def capture_cleanliness_snapshot(
    workspace_root: Path, include_rika: bool = True
) -> WorkspaceSnapshot:
    """Capture workspace and optional `.rika/` SHA-256 snapshot for READ_ONLY guarding."""
    root = Path(workspace_root)
    if not root.is_dir():
        raise CleanlinessError(f"Workspace root is not a directory: {root}")

    is_git_repo = _detect_git_repo_root(root)
    if is_git_repo:
        git_status_lines, worktree_hashes = _capture_git_worktree(root)
    else:
        git_status_lines = []
        worktree_hashes = _capture_non_git_worktree(root)

    rika_hashes = _capture_rika_hashes(root) if include_rika else {}
    return WorkspaceSnapshot(
        is_git_repo=is_git_repo,
        rika_hashes=rika_hashes,
        worktree_hashes=worktree_hashes,
        git_status_lines=git_status_lines,
    )


def verify_cleanliness_unchanged(
    before: WorkspaceSnapshot,
    workspace_root: Path,
    include_rika: bool = True,
) -> list[str]:
    """Compare current workspace state against `before` and return drift descriptions."""
    after = capture_cleanliness_snapshot(workspace_root, include_rika=include_rika)
    drift: list[str] = []

    if before.is_git_repo != after.is_git_repo:
        drift.append(
            f"git repository state changed: was {before.is_git_repo}, now {after.is_git_repo}"
        )

    if before.is_git_repo and after.is_git_repo:
        before_status = set(non_rika_status_lines(before.git_status_lines))
        after_status = set(non_rika_status_lines(after.git_status_lines))
        for line in sorted(after_status - before_status):
            drift.append(f"git status added: {line}")
        for line in sorted(before_status - after_status):
            drift.append(f"git status removed: {line}")

    drift.extend(
        _diff_hash_maps(before.worktree_hashes, after.worktree_hashes, label="worktree")
    )

    if include_rika:
        drift.extend(
            _diff_hash_maps(
                before.rika_hashes, after.rika_hashes, label=".rika", prefix=".rika/"
            )
        )

    return drift
