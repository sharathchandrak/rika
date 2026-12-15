"""Canonical decision locking, archive rollover, and `$EDITOR` template parsing."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from rika.blackboard import (
    atomic_write_text,
    format_decisions_doc,
    redact_secrets,
    render_decisions_md,
)
from rika.config import load_config
from rika.db import (
    ALLOWED_PHASE_TRANSITIONS,
    Database,
    LeaseError,
    PhaseTransitionError,
)
from rika.proc import get_process_create_time, reap_process_tree

_LEASE_TTL_SEC = 60
_SUPERSEDES_RE = re.compile(r"^(?:[dD]-)?([0-9]+)$")


class LockError(RuntimeError):
    """Raised when canonical decision locking fails validation, phase, or state checks."""


@dataclass(slots=True)
class LockResult:
    """Outcome returned after locking a canonical decision."""

    decision_id: int
    decisions_rev: int
    phase: str
    decisions_md_path: Path


def parse_supersedes_id(raw: str | None) -> int | None:
    """Parse `'D-1'`, `'d-1'`, or `'1'` into a positive integer decision ID."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    match = _SUPERSEDES_RE.fullmatch(cleaned)
    if match is None:
        raise LockError(
            f"Invalid supersedes decision ID {raw!r}; expected 'D-<id>' or '<id>'."
        )
    parsed = int(match.group(1))
    if parsed < 1:
        raise LockError(
            f"Invalid supersedes decision ID {raw!r}; decision ID must be >= 1."
        )
    return parsed


def _validate_title(title: str | None) -> str:
    if title is None:
        raise LockError("Decision title must not be empty.")
    if "\n" in title or "\r" in title:
        raise LockError("Decision title must not contain newlines.")
    cleaned = title.strip()
    if not cleaned:
        raise LockError("Decision title must not be empty.")
    return cleaned


def parse_lock_edit_template(text: str) -> tuple[str, int | None, str]:
    """Parse `title`, `supersedes_id`, and Markdown `body` from an edit template."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    sep_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == "---":
            sep_idx = idx
            break
    if sep_idx is None:
        raise LockError("Missing '---' separator line in lock edit template.")

    title: str | None = None
    supersedes_id: int | None = None
    seen_title = False
    seen_supersedes = False

    for raw_line in lines[:sep_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw_line:
            raise LockError(
                f"Invalid header line in lock edit template: {raw_line!r}"
            )
        key, value = raw_line.split(":", 1)
        key_norm = key.strip().lower()
        if key_norm == "title":
            if seen_title:
                raise LockError("Duplicate 'title:' header in lock edit template.")
            seen_title = True
            title = _validate_title(value)
        elif key_norm == "supersedes_id":
            if seen_supersedes:
                raise LockError(
                    "Duplicate 'supersedes_id:' header in lock edit template."
                )
            seen_supersedes = True
            supersedes_id = parse_supersedes_id(value)
        else:
            raise LockError(
                f"Unknown header key in lock edit template: {key.strip()!r}"
            )

    validated_title = _validate_title(title)
    body = "\n".join(lines[sep_idx + 1 :]).strip()
    if not body:
        raise LockError("Decision body must not be empty.")

    return validated_title, supersedes_id, body


def _strip_surrounding_quotes(token: str) -> str:
    if len(token) >= 2 and (
        (token[0] == '"' and token[-1] == '"')
        or (token[0] == "'" and token[-1] == "'")
    ):
        return token[1:-1]
    return token


def launch_editor_for_lock(initial_content: str) -> str:
    """Open `$VISUAL`/`$EDITOR` on a temporary `.md` file and return the edited text."""
    editor = (os.environ.get("VISUAL") or os.environ.get("EDITOR") or "").strip()
    if not editor:
        editor = "notepad" if sys.platform == "win32" else "vi"

    try:
        raw_parts = shlex.split(editor, posix=(sys.platform != "win32"))
    except ValueError as exc:
        raise LockError(f"Invalid editor command {editor!r}: {exc}") from exc

    cmd_parts = [
        cleaned
        for part in raw_parts
        if (cleaned := _strip_surrounding_quotes(part))
    ]
    if not cmd_parts:
        raise LockError("Editor command is empty.")

    cmd_parts[0] = shutil.which(cmd_parts[0]) or cmd_parts[0]

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            suffix=".md",
            prefix="rika-lock-",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(initial_content)
            handle.flush()

        try:
            subprocess.run([*cmd_parts, str(tmp_path)], check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise LockError(f"Editor command failed: {exc}") from exc

        return tmp_path.read_text(encoding="utf-8-sig")
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def run_lock(
    repo_root: Path,
    *,
    title: str | None = None,
    body: str | None = None,
    supersedes: str | None = None,
    edit: bool = False,
) -> LockResult:
    """Validate, lock a canonical decision in SQLite, and regenerate `DECISIONS.md`."""
    repo_root = Path(repo_root)
    rika_dir = repo_root / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise LockError(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    try:
        cfg = load_config(rika_dir)
    except (FileNotFoundError, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise LockError(f"Failed to load .rika/config.toml: {exc}") from exc

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)

    try:
        room = db.get_room()
    except KeyError as exc:
        raise LockError(str(exc)) from exc

    current_phase = str(room["phase"])
    if current_phase != "LOCKED" and "LOCKED" not in ALLOWED_PHASE_TRANSITIONS.get(
        current_phase, frozenset()
    ):
        raise LockError(
            f"Cannot lock decision while domain is in phase {current_phase}."
        )

    supersedes_id = parse_supersedes_id(supersedes)
    if title is not None and ("\n" in title or "\r" in title):
        raise LockError("Decision title must not contain newlines.")

    if edit:
        initial_title = title.strip() if title else ""
        initial_supersedes = f"D-{supersedes_id}" if supersedes_id is not None else ""
        initial_body = body.strip() if body else ""
        template = (
            f"title: {initial_title}\n"
            f"supersedes_id: {initial_supersedes}\n"
            "---\n"
            f"{initial_body}\n"
        )
        edited_text = launch_editor_for_lock(template)
        final_title, final_supersedes_id, final_body = parse_lock_edit_template(
            edited_text
        )
    else:
        final_title = _validate_title(title)
        if body is None or not body.strip():
            raise LockError("Decision body must not be empty.")
        final_body = body.strip()
        final_supersedes_id = supersedes_id

    final_title = _validate_title(redact_secrets(final_title))
    final_body = redact_secrets(final_body).strip()
    if not final_body:
        raise LockError("Decision body must not be empty.")

    probe_doc = format_decisions_doc(
        [
            {
                "id": 9999,
                "title": final_title,
                "body": final_body,
                "supersedes_id": final_supersedes_id,
                "locked_at": "2026-12-13T00:00:00Z",
            }
        ]
    )
    if len(probe_doc) > cfg.budgets.decisions_max_chars:
        raise LockError(
            f"Single decision length ({len(probe_doc)} chars) exceeds "
            f"budgets.decisions_max_chars ({cfg.budgets.decisions_max_chars})."
        )

    try:
        lease_token = db.acquire_lease(
            command="lock",
            owner_pid=os.getpid(),
            owner_create_time=get_process_create_time(os.getpid()),
            ttl_sec=_LEASE_TTL_SEC,
        )
    except LeaseError as exc:
        raise LockError(f"Could not acquire domain lease: {exc}") from exc

    try:
        try:
            decision_id, decisions_rev, decisions = db.lock_decision(
                final_title,
                final_body,
                final_supersedes_id,
                lease_token=lease_token,
            )
        except (PhaseTransitionError, LookupError, KeyError, LeaseError) as exc:
            raise LockError(str(exc)) from exc

        decisions_md_path = rika_dir / "DECISIONS.md"
        archive_path = rika_dir / "archive" / "decisions_archive.md"

        try:
            with db.connect() as conn:
                db.assert_lease_held(conn, lease_token)
        except LeaseError as exc:
            raise LockError(f"Lost domain lease before rendering decisions: {exc}") from exc

        rendered = render_decisions_md(
            decisions,
            max_chars=cfg.budgets.decisions_max_chars,
            archive_path=archive_path,
        )

        try:
            with db.connect() as conn:
                db.assert_lease_held(conn, lease_token)
        except LeaseError as exc:
            raise LockError(f"Lost domain lease before writing DECISIONS.md: {exc}") from exc

        atomic_write_text(decisions_md_path, rendered)

        updated_room = db.get_room()
        return LockResult(
            decision_id=decision_id,
            decisions_rev=decisions_rev,
            phase=str(updated_room["phase"]),
            decisions_md_path=decisions_md_path,
        )
    finally:
        try:
            db.release_lease(lease_token)
        except LeaseError:
            pass
