"""Stdlib-only filesystem containment and atomic write primitives."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


class SymlinkEscapeError(OSError):
    """Raised when a symlink, junction, or path escape violates containment."""


def is_link_or_junction(path: Path) -> bool:
    """Return True if `path` is a symlink or Windows directory junction."""
    path = Path(path)
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction(path)) if is_junction is not None else False


def norm_path(path: Path) -> Path:
    """Resolve symlinks and normalize case for containment comparisons."""
    return Path(os.path.normcase(os.path.realpath(path)))


def is_within(child_real: Path, anchor_real: Path) -> bool:
    """Return True if `child_real` is equal to or nested inside `anchor_real`."""
    return norm_path(child_real).is_relative_to(norm_path(anchor_real))


def same_real(a: Path, b: Path) -> bool:
    """Return True if `a` and `b` resolve to the same normalized real path."""
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def assert_contained_dir(
    target: Path,
    anchor: Path,
    *,
    missing_is_ok: bool = False,
    missing_exc: type[Exception] = FileNotFoundError,
    missing_msg: str | None = None,
    error_cls: type[Exception] = SymlinkEscapeError,
) -> Path | None:
    """Validate `target` is a non-symlink directory strictly inside `anchor`.

    Checks `is_link_or_junction(target)` and containment bounds before
    evaluating `missing_is_ok`, blocking dangling symlinks even when missing
    targets are allowed. Allows `anchor` itself to be a symlinked root.
    """
    target = Path(target)
    anchor = Path(anchor)
    if is_link_or_junction(target):
        raise error_cls(f"Symlinked directory is forbidden: {target}")

    real_anchor = Path(os.path.realpath(anchor))
    real_target = Path(os.path.realpath(target))
    if same_real(real_target, real_anchor) or not is_within(real_target, real_anchor):
        raise error_cls(f"Directory escapes containment anchor '{anchor}': {target}")

    if not real_target.exists():
        if missing_is_ok:
            return None
        raise missing_exc(missing_msg or f"Directory not found: {target}")

    if not real_target.is_dir():
        raise error_cls(f"Expected directory, found non-directory: {target}")
    return real_target


def assert_contained_file(
    target: Path,
    anchor: Path,
    *,
    missing_is_ok: bool = False,
    missing_exc: type[Exception] = FileNotFoundError,
    missing_msg: str | None = None,
    error_cls: type[Exception] = SymlinkEscapeError,
) -> Path | None:
    """Validate `target` is a non-symlink regular file strictly inside `anchor`.

    Rejects symlink/junction `anchor` or `target` and containment escapes before
    evaluating `missing_is_ok`, blocking dangling symlinks even when missing
    targets are allowed.
    """
    target = Path(target)
    anchor = Path(anchor)
    if is_link_or_junction(anchor):
        raise error_cls(f"Symlinked anchor directory is forbidden: {anchor}")
    if is_link_or_junction(target):
        raise error_cls(f"Symlinked file is forbidden: {target}")

    real_anchor = Path(os.path.realpath(anchor))
    real_path = Path(os.path.realpath(target))
    if same_real(real_path, real_anchor) or not is_within(real_path, real_anchor):
        raise error_cls(f"Path escapes containment anchor '{anchor}': {target}")

    if not real_path.exists():
        if missing_is_ok:
            return None
        raise missing_exc(missing_msg or f"File not found: {target}")

    if not real_path.is_file():
        raise error_cls(f"Expected regular file, found non-file: {target}")
    return real_path


def atomic_write_text(path: Path, content: str) -> None:
    """Write UTF-8 LF text atomically via temp file + fsync + close + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            mode="w",
            encoding="utf-8",
            newline="\n",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
