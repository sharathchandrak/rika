"""Blackboard file storage, atomic writes, out-of-tree staging, and secret redaction."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Any

from rika.config import load_config, write_default_config
from rika.db import Database, LeaseError, ReadOnlyDatabase
from rika.fs_safety import assert_contained_dir, assert_contained_file, atomic_write_text

REQUIRED_GITIGNORE_ENTRIES: tuple[str, ...] = (".rika/", ".worktrees/", "*.sqlite*")
STARTER_BRIEF = "# Brief\n\n"
_PLACEHOLDER_BRIEF_RE = re.compile(r"#+\s*brief\s*:?", re.IGNORECASE)
_ARTIFACT_NAME_RE = re.compile(r"^r(\d+)_(.+)\.md$")


def is_placeholder_brief(text: str) -> bool:
    """Return True if `text` is blank or only the starter `# Brief` placeholder."""
    cleaned = text.strip().strip("\ufeff").strip()
    return not cleaned or _PLACEHOLDER_BRIEF_RE.fullmatch(cleaned) is not None

_PEM_PRIVATE_KEY_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_PRIVATE_KEY_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(Authorization\s*:\s*(?:(?:Bearer|Basic|Token)\s+)?)(?!\[REDACTED\])([^\s\"'\r\n]+)"
)
_BEARER_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer\s+)(?!\[REDACTED\])([^\s\"'\r\n]+)"
)
_ENV_SECRET_RE = re.compile(
    r"(?m)^([ \t]*(?:export[ \t]+)?[A-Z0-9_]*_(?:KEY|TOKEN|SECRET|PASSWORD)[ \t]*=[ \t]*)"
    r"(?!\[REDACTED\])(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s#\r\n]+)"
)
_UNCLOSED_ENV_QUOTE_RE = re.compile(
    r"(?m)^([ \t]*(?:export[ \t]+)?[A-Z0-9_]*_(?:KEY|TOKEN|SECRET|PASSWORD)[ \t]*=[ \t]*)"
    r"(?!(?:[\"'])?\[REDACTED\][ \t]*\r?$)(?:\"[^\"\r\n]*|'[^'\r\n]*)(?=\r?$)"
)
_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{4,}|gh[pousr]_[A-Za-z0-9_]{4,}"
    r"|github_pat_[A-Za-z0-9_]{4,}|AKIA[0-9A-Z]{8,})(?![A-Za-z0-9_])"
)
_PEM_OPENER_TAIL_RE = re.compile(r"[A-Z0-9 ]*-{0,4}")


def _redact_pem_private_keys(text: str) -> str:
    """Linear O(N) redaction for closed and unclosed PEM private key blocks."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while True:
        begin = _PEM_PRIVATE_KEY_BEGIN_RE.search(text, pos)
        if begin is None:
            out.append(text[pos:])
            break
        out.append(text[pos : begin.start()])
        out.append("[REDACTED]")
        next_begin = _PEM_PRIVATE_KEY_BEGIN_RE.search(text, begin.end())
        limit = next_begin.start() if next_begin is not None else n
        end = _PEM_PRIVATE_KEY_END_RE.search(text, begin.end(), limit)
        pos = end.end() if end is not None else begin.end()
    return "".join(out)


def redact_secrets(text: str) -> str:
    """Mask API tokens, auth headers, PEM private keys, and `.env` secrets."""
    redacted = _redact_pem_private_keys(text)
    redacted = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _ENV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _TOKEN_PREFIX_RE.sub("[REDACTED]", redacted)
    return redacted


def _redact_non_pem_segment(text: str) -> str:
    """Mask unclosed-quote `.env` assignments before applying `redact_secrets`."""
    if not text:
        return text
    masked = _UNCLOSED_ENV_QUOTE_RE.sub(r"\1[REDACTED]", text)
    return redact_secrets(masked)


def _find_split_pem_opener_index(buf: str, tail_keep: int) -> int | None:
    """Return index of a split `-----BEGIN ...` opener prefix within the trailing `tail_keep` chars."""
    n = len(buf)
    start = max(0, n - tail_keep)
    tail = buf[start:]
    dash5 = tail.rfind("-----")
    if dash5 != -1:
        cand = tail[dash5:]
        if (len(cand) <= 11 and "-----BEGIN ".startswith(cand)) or (
            len(cand) > 11
            and cand.startswith("-----BEGIN ")
            and _PEM_OPENER_TAIL_RE.fullmatch(cand[11:]) is not None
        ):
            return start + dash5
    trailing_dashes = len(tail) - len(tail.rstrip("-"))
    if 1 <= trailing_dashes <= 4:
        return n - trailing_dashes
    return None


class StreamingSecretRedactor:
    """Line-buffered streaming secret and PEM private-key redactor."""

    _MAX_LINE_BUF = 65_536
    _PEM_TAIL_KEEP = 80

    def __init__(self) -> None:
        self._buf: str = ""
        self._in_pem: bool = False
        self._discard_until_newline: bool = False

    @staticmethod
    def _redact_non_pem_segment(text: str) -> str:
        return _redact_non_pem_segment(text)

    def _process_pem_segments(self, text: str) -> tuple[str, str]:
        """Apply PEM BEGIN..END transitions, returning `(emitted, unconsumed_tail)`."""
        out: list[str] = []
        pos = 0
        n = len(text)
        while pos < n:
            if self._in_pem:
                end = _PEM_PRIVATE_KEY_END_RE.search(text, pos)
                if end is None:
                    return "".join(out), text[pos:]
                self._in_pem = False
                pos = end.end()
                continue

            begin = _PEM_PRIVATE_KEY_BEGIN_RE.search(text, pos)
            if begin is None:
                return "".join(out), text[pos:]

            out.append(_redact_non_pem_segment(text[pos : begin.start()]))
            out.append("[REDACTED]")
            self._in_pem = True
            pos = begin.end()
        return "".join(out), ""

    def feed(self, chunk: str) -> str:
        """Feed a delta chunk and return redacted complete lines (or bounded overflow)."""
        if not chunk:
            return ""
        out: list[str] = []
        if self._discard_until_newline:
            nl = chunk.find("\n")
            if nl == -1:
                return ""
            self._discard_until_newline = False
            out.append("\n")
            chunk = chunk[nl + 1 :]
            if not chunk:
                return "".join(out)

        self._buf += chunk
        while True:
            nl = self._buf.find("\n")
            if nl != -1:
                line = self._buf[: nl + 1]
                self._buf = self._buf[nl + 1 :]
                emitted, tail = self._process_pem_segments(line)
                out.append(emitted)
                if tail and not self._in_pem:
                    out.append(_redact_non_pem_segment(tail))
                continue

            if len(self._buf) < self._MAX_LINE_BUF:
                break

            emitted, tail = self._process_pem_segments(self._buf)
            out.append(emitted)
            if self._in_pem:
                self._buf = tail[-self._PEM_TAIL_KEEP :] if tail else ""
                break
            if len(tail) < self._MAX_LINE_BUF:
                self._buf = tail
                break

            split_idx = _find_split_pem_opener_index(tail, self._PEM_TAIL_KEEP)
            if split_idx is not None:
                out.append(_redact_non_pem_segment(tail[:split_idx]))
                self._buf = tail[split_idx:]
                break

            out.append(_redact_non_pem_segment(tail) + " ... [truncated]")
            self._buf = ""
            self._discard_until_newline = True
            break

        return "".join(out)

    def flush(self) -> str:
        """Flush buffered text cleanly at non-delta boundaries or EOF."""
        if self._discard_until_newline:
            self._buf = ""
            self._in_pem = False
            self._discard_until_newline = False
            return "\n"

        buf = self._buf
        self._buf = ""
        if not buf:
            self._in_pem = False
            return ""

        emitted, tail = self._process_pem_segments(buf)
        in_pem_after = self._in_pem
        self._in_pem = False
        self._discard_until_newline = False
        if tail and not in_pem_after:
            return emitted + _redact_non_pem_segment(tail)
        return emitted


def compute_repo_hash(repo_root: Path) -> str:
    """Return the deterministic 16-char SHA-256 prefix for normalized `repo_root`."""
    normalized = os.path.normcase(os.path.realpath(repo_root))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _default_cache_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return Path(base) if base else Path.home() / "AppData" / "Local"
    base = os.environ.get("XDG_CACHE_HOME")
    return Path(base) if base else Path.home() / ".cache"


def get_model_cache_path() -> Path:
    """Return the user-level model discovery cache file path."""
    return _default_cache_root() / "rika" / "model_cache.json"


def get_staging_root(repo_root: Path) -> Path:
    """Return and create the out-of-tree staging directory for `repo_root`."""
    staging_root = _default_cache_root() / "rika" / "runs" / compute_repo_hash(repo_root)
    staging_root.mkdir(parents=True, exist_ok=True)
    return staging_root


def get_worktree_root(repo_root: Path, configured_root: str = "") -> Path:
    """Return and create the out-of-tree worktree directory for `repo_root`."""
    real_repo = Path(os.path.realpath(repo_root))
    real_rika = Path(os.path.realpath(real_repo / ".rika"))
    stripped = configured_root.strip()
    if stripped:
        candidate = Path(os.path.expanduser(stripped))
        if not candidate.is_absolute():
            candidate = real_repo / candidate
        base = Path(os.path.realpath(candidate))
    else:
        base = Path(os.path.realpath(_default_cache_root() / "rika" / "worktrees"))

    if base.is_relative_to(real_repo) or base.is_relative_to(real_rika):
        raise ValueError(
            f"bakeoff.worktree_root must be outside repo_root and .rika/: {base}"
        )

    worktree_root = base / compute_repo_hash(real_repo)
    worktree_root.mkdir(parents=True, exist_ok=True)
    return worktree_root


def _assert_contained_gitignore(repo_root: Path) -> Path:
    """Validate that `repo_root/.gitignore` is non-symlinked and contained inside `repo_root`."""
    repo_path = Path(repo_root)
    gitignore_path = repo_path / ".gitignore"
    assert_contained_file(
        gitignore_path,
        Path(os.path.realpath(repo_path)),
        missing_is_ok=True,
    )
    return gitignore_path


def ensure_gitignore(repo_root: Path) -> list[str]:
    """Idempotently ensure Rika ignore entries exist in `repo_root/.gitignore`."""
    gitignore_path = _assert_contained_gitignore(repo_root)
    if gitignore_path.exists():
        existing_text = gitignore_path.read_text(encoding="utf-8")
        existing_lines = {
            line.strip() for line in existing_text.splitlines() if line.strip()
        }
    else:
        existing_text = ""
        existing_lines = set()

    missing = [
        entry for entry in REQUIRED_GITIGNORE_ENTRIES if entry not in existing_lines
    ]
    if not missing:
        return []

    prefix = existing_text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    updated = prefix + "\n".join(missing) + "\n"
    atomic_write_text(gitignore_path, updated)
    return missing


def _format_decision_full(decision: dict[str, Any]) -> str:
    d_id = decision["id"]
    title = str(decision["title"]).strip()
    body = str(decision["body"]).strip()
    supersedes_id = decision.get("supersedes_id")
    header = f"### D-{d_id}: {title}"
    if supersedes_id is not None:
        header += f" (SUPERSEDES D-{supersedes_id})"

    lines = [header]
    locked_at = decision.get("locked_at")
    if locked_at:
        lines.append(f"_Locked: {locked_at}_")
    if body:
        lines.append("")
        lines.append(body)
    return "\n".join(lines)


def _format_decision_archived(decision: dict[str, Any]) -> str:
    d_id = decision["id"]
    title = str(decision["title"]).strip()
    return f"D-{d_id}: {title} [archived]"


def _assemble_decisions_doc(
    decisions: list[dict[str, Any]],
    archived_ids: set[Any],
) -> str:
    header = "# Locked Decisions"
    if not decisions:
        return f"{header}\n\n_No decisions locked yet._\n"

    blocks = [
        _format_decision_archived(d)
        if d["id"] in archived_ids
        else _format_decision_full(d)
        for d in decisions
    ]
    return f"{header}\n\n" + "\n\n".join(blocks) + "\n"


def format_decisions_doc(decisions: list[dict[str, Any]]) -> str:
    """Render the unarchived `# Locked Decisions` document without disk or archive side effects."""
    return _assemble_decisions_doc(decisions, set())


def _compute_decisions_projection(
    decisions: list[dict[str, Any]],
    max_chars: int,
) -> tuple[str, set[Any]]:
    """Compute `DECISIONS.md` content and archived IDs without writing to disk."""
    archived_ids: set[Any] = set()
    doc = _assemble_decisions_doc(decisions, archived_ids)
    if len(doc) <= max_chars:
        return doc, archived_ids

    superseded_ids = {
        d["supersedes_id"]
        for d in decisions
        if d.get("supersedes_id") is not None
    }
    rollover_order = [d for d in decisions if d["id"] in superseded_ids] + [
        d for d in decisions if d["id"] not in superseded_ids
    ]

    for decision in rollover_order:
        archived_ids.add(decision["id"])
        doc = _assemble_decisions_doc(decisions, archived_ids)
        if len(doc) <= max_chars:
            break

    rendered = doc[:max_chars] if len(doc) > max_chars else doc
    return rendered, archived_ids


def project_decisions_md(
    decisions: list[dict[str, Any]],
    max_chars: int,
) -> str:
    """Project `DECISIONS.md` content purely in memory without writing archive files."""
    rendered, _ = _compute_decisions_projection(decisions, max_chars)
    return rendered


def render_decisions_md(
    decisions: list[dict[str, Any]],
    max_chars: int,
    archive_path: Path,
) -> str:
    """Render `DECISIONS.md`, rolling superseded then oldest active bodies to archive on overflow."""
    rendered, archived_ids = _compute_decisions_projection(decisions, max_chars)
    if archived_ids:
        archived_blocks = [
            _format_decision_full(d)
            for d in decisions
            if d["id"] in archived_ids
        ]
        archive_content = (
            "# Archived Decisions\n\n" + "\n\n".join(archived_blocks) + "\n"
        )
        atomic_write_text(archive_path, archive_content)

    return rendered


def collect_round_manifest_entries(rika_dir: Path, *, max_round: int) -> list[str]:
    """Collect sorted `.rika/artifacts/r<N>_<agent>.md` entries up to `max_round`."""
    if max_round < 1:
        return []
    artifacts_dir = rika_dir / "artifacts"
    if not artifacts_dir.is_dir():
        return []
    matched: list[tuple[int, str, str]] = []
    for item in artifacts_dir.iterdir():
        if not item.is_file():
            continue
        match = _ARTIFACT_NAME_RE.match(item.name)
        if not match:
            continue
        round_idx = int(match.group(1))
        if round_idx <= max_round:
            matched.append((round_idx, match.group(2), f".rika/artifacts/{item.name}"))
    matched.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in matched]


def build_manifest_entries(
    rika_dir: Path,
    *,
    max_round: int,
    active_diff_paths: list[str] | None = None,
) -> list[str]:
    """Return oldest-first round artifacts followed by active bake-off diff paths."""
    entries = collect_round_manifest_entries(rika_dir, max_round=max_round)
    if active_diff_paths:
        for diff_path in active_diff_paths:
            stripped = diff_path.strip()
            if stripped:
                entries.append(stripped)
    return entries


def render_manifest_md(entries: list[str], max_chars: int) -> str:
    """Render `MANIFEST.md` from oldest-first entries, dropping from index 0 on overflow."""
    header = "# Manifest"
    kept = [entry.strip() for entry in entries if entry.strip()]
    while True:
        if kept:
            lines = "\n".join(f"- {entry}" for entry in kept)
            doc = f"{header}\n\n{lines}\n"
        else:
            doc = f"{header}\n"
        if len(doc) <= max_chars or not kept:
            break
        kept.pop(0)

    return doc[:max_chars] if len(doc) > max_chars else doc


def init_blackboard(repo_root: Path) -> Path:
    """Idempotently initialize `.rika/`, starter docs, `.gitignore`, and `state.sqlite`."""
    repo_root = Path(repo_root)
    _assert_contained_gitignore(repo_root)

    real_repo = Path(os.path.realpath(repo_root))
    rika_dir = repo_root / ".rika"
    assert_contained_dir(rika_dir, real_repo, missing_is_ok=True)
    real_rika = Path(os.path.realpath(rika_dir))

    for subdir in ("archive", "deltas", "artifacts"):
        assert_contained_dir(rika_dir / subdir, real_rika, missing_is_ok=True)
    for rel_file in (
        Path("state.sqlite"),
        Path("state.sqlite-wal"),
        Path("state.sqlite-shm"),
        Path("config.toml"),
        Path("BRIEF.md"),
        Path("DECISIONS.md"),
        Path("MANIFEST.md"),
        Path("MEMORY.md"),
        Path("archive") / "decisions_archive.md",
    ):
        assert_contained_file(rika_dir / rel_file, real_rika, missing_is_ok=True)

    db_path = rika_dir / "state.sqlite"
    if ReadOnlyDatabase(db_path).is_lease_active():
        raise LeaseError(
            "Cannot initialize Rika domain while another command holds the room lease"
        )

    rika_dir.mkdir(parents=True, exist_ok=True)
    for subdir in ("archive", "deltas", "artifacts"):
        (rika_dir / subdir).mkdir(parents=True, exist_ok=True)

    config_path = rika_dir / "config.toml"
    if not config_path.exists():
        write_default_config(rika_dir)

    cfg = load_config(rika_dir)

    brief_path = rika_dir / "BRIEF.md"
    if not brief_path.exists():
        atomic_write_text(brief_path, STARTER_BRIEF)

    decisions_path = rika_dir / "DECISIONS.md"
    if not decisions_path.exists():
        atomic_write_text(
            decisions_path,
            render_decisions_md(
                [],
                max_chars=cfg.budgets.decisions_max_chars,
                archive_path=rika_dir / "archive" / "decisions_archive.md",
            ),
        )

    manifest_path = rika_dir / "MANIFEST.md"
    if not manifest_path.exists():
        atomic_write_text(
            manifest_path,
            render_manifest_md([], max_chars=cfg.budgets.manifest_max_chars),
        )

    ensure_gitignore(repo_root)

    db = Database(rika_dir / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()

    return rika_dir
