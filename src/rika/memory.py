"""Scoped empirical domain memory projection, selection, harvesting, and handoffs."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from rika import queries, worktrees
from rika.blackboard import atomic_write_text
from rika.compiler import _PARTIAL_UNTRUSTED_TAIL_RE, _truncate_unicode_safe, sanitize_untrusted_text
from rika.config import RikaConfig
from rika.db import Database, LeaseError, ReadOnlyDatabase
from rika.fs_safety import SymlinkEscapeError, assert_contained_file
from rika.swarm_schemas import _normalize_single_rel_path
from rika.worktrees import WorktreeOpError

MAX_ACTIVE_MEMORIES = 40
MAX_INVARIANT_MEMORIES = 24
RESERVED_CONVENTION_SLOTS = 16
MAX_PROMPT_BULLETS = 12
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 400
MAX_SOURCE_REF_CHARS = 80
MAX_UPSTREAM_HANDOFF_CHARS = 1200
MAX_MEMORY_MD_CHARS = 8000

_TEST_DIR_SEGMENTS: frozenset[str] = frozenset({"test", "tests", "__tests__", "spec", "specs"})
_DOC_SUFFIXES: frozenset[str] = frozenset({".md", ".rst", ".txt", ".adoc"})
_DOC_STEMS: frozenset[str] = frozenset({"readme", "changelog", "license", "licence", "notice"})
_MANIFEST_NAMES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "uv.lock",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
        "pytest.ini",
        "tox.ini",
        ".gitignore",
        "makefile",
        "dockerfile",
    }
)
_MANIFEST_SUFFIXES: frozenset[str] = frozenset(
    {".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".lock"}
)
_GENERIC_STEMS: frozenset[str] = frozenset(
    {"__init__", "index", "utils", "config", "types", "constants"}
)

_CHANNEL_A_FAILURE_RE = re.compile(
    r"(?:ModuleNotFoundError|No module named|Cannot find module|Cannot find package|"
    r"ERR_MODULE_NOT_FOUND|sys\.path|PYTHONPATH|conftest)",
    re.IGNORECASE,
)
_IMPORT_ERROR_RE = re.compile(r"\bImportError\b", re.IGNORECASE)
_CANNOT_IMPORT_NAME_RE = re.compile(r"cannot import name\b", re.IGNORECASE)
_CHANNEL_A_DIFF_LINE_RE = re.compile(
    r"(?:sys\.path|conftest|pythonpath|PYTHONPATH|NODE_PATH)",
    re.IGNORECASE,
)
_SETUP_FILE_RE = re.compile(
    r"^(?:conftest.*\.py|pyproject\.toml|tsconfig.*\.json|pytest\.ini|setup\.cfg)$",
    re.IGNORECASE,
)
_SYMBOL_DECL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\+\s*((?:async\s+)?def\s+[A-Za-z_][A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\+\s*(class\s+[A-Za-z_][A-Za-z0-9_]*)\b"),
    re.compile(
        r"^\+\s*(?:export\s+)?(?:default\s+)?((?:async\s+)?function\s+[A-Za-z_$][A-Za-z0-9_$]*)\s*\("
    ),
    re.compile(
        r"^\+\s*export\s+(?:const|let|type|interface|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
    ),
    re.compile(r"^\+\s*((?:pub\s+)?(?:async\s+)?fn\s+[A-Za-z_][A-Za-z0-9_]*)\b"),
    re.compile(r"^\+\s*(func\s+(?:\([^)]+\)\s*)?[A-Za-z_][A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\+\s*((?:pub\s+)?(?:struct|enum|type)\s+[A-Za-z_][A-Za-z0-9_]*)\b"),
)
_TEST_FILE_READ_MAX_BYTES = 16 * 1024
_TEST_FILE_READ_MAX_LINES = 120


def _unquote_git_path(raw: str) -> str:
    """Decode Git C-style quoted path strings (including octal UTF-8 escapes)."""
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        out = bytearray()
        idx = 0
        escape_map = {
            "\\": ord("\\"),
            '"': ord('"'),
            "t": ord("\t"),
            "n": ord("\n"),
            "r": ord("\r"),
            "a": ord("\a"),
            "b": ord("\b"),
            "f": ord("\f"),
            "v": ord("\v"),
        }
        while idx < len(inner):
            ch = inner[idx]
            if ch != "\\":
                out.extend(ch.encode("utf-8"))
                idx += 1
                continue
            idx += 1
            if idx >= len(inner):
                out.extend(b"\\")
                break
            nxt = inner[idx]
            if nxt in escape_map:
                out.append(escape_map[nxt])
                idx += 1
            elif idx + 2 < len(inner) and all(c in "01234567" for c in inner[idx : idx + 3]):
                out.append(int(inner[idx : idx + 3], 8))
                idx += 3
            else:
                out.extend(nxt.encode("utf-8"))
                idx += 1
        s = out.decode("utf-8", errors="replace")
    return s.replace("\\", "/")


def _parse_diff_header_path(line: str, prefix: str) -> str | None:
    raw = line[4:].rstrip("\r")
    unquoted = _unquote_git_path(raw)
    if unquoted == "/dev/null":
        return None
    if unquoted.startswith(prefix):
        unquoted = unquoted[len(prefix) :]
    return unquoted or None


def _extract_diff_details(
    diff_text: str,
) -> tuple[list[str], list[str], dict[str, list[str]], dict[str, list[str]]]:
    """Extract ordered changed files, added declarations, per-file declarations, and per-file `+` lines."""
    files: list[str] = []
    seen_files: set[str] = set()
    symbols: list[str] = []
    seen_symbols: set[str] = set()
    symbols_by_file: dict[str, list[str]] = {}
    added_lines_by_file: dict[str, list[str]] = {}

    current_file: str | None = None
    pending_old_file: str | None = None

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            current_file = None
            pending_old_file = None
            continue
        if raw_line.startswith("--- "):
            pending_old_file = _parse_diff_header_path(raw_line, "a/")
            continue
        if raw_line.startswith("+++ "):
            new_path = _parse_diff_header_path(raw_line, "b/")
            chosen = new_path or pending_old_file
            pending_old_file = None
            current_file = chosen
            if chosen and chosen not in seen_files:
                seen_files.add(chosen)
                files.append(chosen)
            continue
        if not raw_line.startswith("+"):
            continue

        if current_file:
            added_lines_by_file.setdefault(current_file, []).append(raw_line[1:])

        for pattern in _SYMBOL_DECL_RES:
            match = pattern.match(raw_line)
            if match is None:
                continue
            cleaned_sym = sanitize_untrusted_text(match.group(1), max_chars=80)
            if not cleaned_sym:
                continue
            if cleaned_sym not in seen_symbols and len(symbols) < 20:
                seen_symbols.add(cleaned_sym)
                symbols.append(cleaned_sym)
            if current_file:
                file_syms = symbols_by_file.setdefault(current_file, [])
                if cleaned_sym not in file_syms and len(file_syms) < 8:
                    file_syms.append(cleaned_sym)
            break

    return files, symbols, symbols_by_file, added_lines_by_file


def extract_diff_summary_and_symbols(diff_text: str) -> tuple[list[str], list[str]]:
    """Parse git diff headers (with C-unquoting) and added declaration symbols."""
    files, symbols, _, _ = _extract_diff_details(diff_text)
    return files, symbols


def compile_task_handoff_md(
    task: dict[str, Any],
    diff_text: str,
    verifier_summary: str = "",
    *,
    max_chars: int = MAX_UPSTREAM_HANDOFF_CHARS,
) -> str:
    """Compile a deterministic bounded handoff summary for downstream dependent tasks."""
    if max_chars <= 0:
        return ""
    files, symbols = extract_diff_summary_and_symbols(diff_text)
    task_key = sanitize_untrusted_text(str(task.get("task_key") or task.get("id") or "task"), max_chars=80)
    title = sanitize_untrusted_text(str(task.get("title") or ""), max_chars=MAX_TITLE_CHARS)
    clean_files = [sanitize_untrusted_text(f, max_chars=160) for f in files[:12]]
    clean_syms = [sanitize_untrusted_text(s, max_chars=80) for s in symbols[:10]]
    clean_verifier = sanitize_untrusted_text(verifier_summary, max_chars=300)

    header = f"- Upstream `{task_key}`" + (f" ({title})" if title else "") + ":"
    lines = [header]
    if clean_files:
        suffix = f" (+{len(files) - len(clean_files)} more)" if len(files) > len(clean_files) else ""
        lines.append(f"  - Files: {', '.join(clean_files)}{suffix}")
    else:
        lines.append("  - Files: (none)")
    if clean_syms:
        lines.append(f"  - Symbols: {', '.join(clean_syms)}")
    if clean_verifier:
        lines.append(f"  - Verifier: {clean_verifier}")

    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    bounded = _truncate_unicode_safe(text, max_chars)
    return _PARTIAL_UNTRUSTED_TAIL_RE.sub("", bounded).rstrip()


def _sorted_entries_newest_first(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        entries,
        key=lambda e: (str(e.get("last_confirmed_at") or ""), int(e.get("id") or 0)),
        reverse=True,
    )


def project_memory_md(
    entries: list[dict[str, Any]],
    max_chars: int = MAX_MEMORY_MD_CHARS,
) -> str:
    """Project `domain_memories` rows into bounded Markdown for `.rika/MEMORY.md`."""
    empty_doc = "# Domain Memory\n\n(none)\n"
    if max_chars <= 0:
        return ""
    if not entries:
        return _truncate_unicode_safe(empty_doc, max_chars)

    header = "# Domain Memory\n\n"
    bullets: list[str] = []
    current_len = len(header)
    for entry in _sorted_entries_newest_first(entries):
        kind = str(entry.get("kind") or "convention")
        title = sanitize_untrusted_text(str(entry.get("title") or ""), max_chars=MAX_TITLE_CHARS)
        body = sanitize_untrusted_text(str(entry.get("body") or ""), max_chars=MAX_BODY_CHARS)
        raw_prefixes = entry.get("path_prefixes") or ["*"]
        prefixes = [sanitize_untrusted_text(str(p), max_chars=120) for p in raw_prefixes]
        scope = ", ".join(p for p in prefixes if p) or "*"
        hits = int(entry.get("hit_count") or 1)
        bullet = f"- **[{kind}] {title}** (`{scope}`, hits={hits}): {body}"
        sep_len = 1 if bullets else 0
        next_len = current_len + sep_len + len(bullet) + (0 if bullets else 1)
        if next_len > max_chars:
            break
        bullets.append(bullet)
        current_len = next_len

    if not bullets:
        return _truncate_unicode_safe(empty_doc, max_chars)
    return header + "\n".join(bullets) + "\n"


def sync_memory_md(
    repo_root: Path,
    db: Database,
    *,
    lease_token: str,
    room_id: str = "default",
    write_if_empty_existing: bool = True,
) -> bool:
    """Atomically project SQLite `domain_memories` to `.rika/MEMORY.md` under held lease."""
    db.verify_lease_held(lease_token, room_id=room_id)
    rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
    mem_path = rika_dir / "MEMORY.md"
    existing = queries.assert_contained_regular_file(
        mem_path,
        real_rika,
        missing_is_ok=True,
    )
    entries = db.list_domain_memories(room_id=room_id)
    if not entries:
        if existing is None or not write_if_empty_existing:
            return False
        atomic_write_text(mem_path, project_memory_md([]))
        return True

    atomic_write_text(mem_path, project_memory_md(entries))
    return True


def _normalize_scope_path(raw: str) -> str | None:
    stripped = raw.strip()
    if not stripped:
        return None
    if stripped == "*":
        return "*"
    norm = _normalize_single_rel_path(stripped.replace("\\", "/"))
    return norm.casefold() if norm is not None else None


def _entry_match_tier(
    entry: dict[str, Any],
    normalized_targets: list[str],
) -> int | None:
    """Return 0 (exact), 1 (dir prefix), 2 (wildcard '*'), or None (disjoint)."""
    raw_prefixes = entry.get("path_prefixes") or ["*"]
    best_tier: int | None = None
    for raw_prefix in raw_prefixes:
        prefix = _normalize_scope_path(str(raw_prefix))
        if prefix is None:
            continue
        if prefix == "*":
            tier = 2
            best_tier = tier if best_tier is None else min(best_tier, tier)
            continue
        for target in normalized_targets:
            if prefix == target:
                return 0
            if target.startswith(prefix + "/") or prefix.startswith(target + "/"):
                tier = 1
                best_tier = tier if best_tier is None else min(best_tier, tier)
    return best_tier


def select_prompt_memories(
    entries: list[dict[str, Any]],
    *,
    target_paths: list[str] | None = None,
    max_chars: int = 3500,
    max_bullets: int = MAX_PROMPT_BULLETS,
) -> str:
    """Select, rank, sanitize, and bound domain memory bullets for prompt injection."""
    if not entries or max_chars <= 0 or max_bullets <= 0:
        return ""

    uniform = not target_paths or any(str(p).strip() == "*" for p in target_paths)
    normalized_targets: list[str] = []
    if not uniform and target_paths is not None:
        for raw_t in target_paths:
            norm_t = _normalize_scope_path(str(raw_t))
            if norm_t is not None and norm_t != "*":
                normalized_targets.append(norm_t)
        if not normalized_targets:
            uniform = True

    ranked: list[tuple[int, dict[str, Any]]] = []
    for entry in entries:
        if uniform:
            ranked.append((0, entry))
        else:
            tier = _entry_match_tier(entry, normalized_targets)
            if tier is not None:
                ranked.append((tier, entry))

    if not ranked:
        return ""

    # Stable two-pass sort: newest confirmed/ID first, then ascending tier (0 -> 1 -> 2).
    ranked.sort(
        key=lambda pair: (
            str(pair[1].get("last_confirmed_at") or ""),
            int(pair[1].get("id") or 0),
        ),
        reverse=True,
    )
    ranked.sort(key=lambda pair: pair[0])

    bullets: list[str] = []
    for _, entry in ranked:
        if len(bullets) >= max_bullets:
            break
        kind = str(entry.get("kind") or "convention")
        title = sanitize_untrusted_text(str(entry.get("title") or ""), max_chars=MAX_TITLE_CHARS)
        body = sanitize_untrusted_text(str(entry.get("body") or ""), max_chars=MAX_BODY_CHARS)
        if not title or not body:
            continue
        raw_prefixes = entry.get("path_prefixes") or ["*"]
        prefixes = [sanitize_untrusted_text(str(p), max_chars=120) for p in raw_prefixes]
        scope = ", ".join(p for p in prefixes if p) or "*"
        bullet = f"- [{kind}] {title} ({scope}): {body}"
        if not bullets:
            if len(bullet) <= max_chars:
                bullets.append(bullet)
            else:
                clipped = sanitize_untrusted_text(bullet, max_chars=max_chars)
                if clipped:
                    bullets.append(clipped)
                break
        else:
            candidate = "\n".join([*bullets, bullet])
            if len(candidate) > max_chars:
                break
            bullets.append(bullet)

    return "\n".join(bullets)


def load_prompt_memory(
    repo_root: Path,
    cfg: RikaConfig,
    *,
    target_paths: list[str] | None = None,
    db: ReadOnlyDatabase | Database | None = None,
    room_id: str = "default",
) -> str:
    """Load bounded, path-scoped empirical domain memories for prompts when enabled."""
    if not cfg.memory.enabled:
        return ""
    if db is None:
        db_path = Path(repo_root) / ".rika" / "state.sqlite"
        if not db_path.is_file():
            return ""
        reader: ReadOnlyDatabase | Database = ReadOnlyDatabase(db_path)
    else:
        reader = db
    entries = reader.list_domain_memories(room_id=room_id)
    return select_prompt_memories(
        entries,
        target_paths=target_paths,
        max_chars=cfg.budgets.memory_max_chars,
        max_bullets=MAX_PROMPT_BULLETS,
    )


def _is_module_resolution_failure(summary: str) -> bool:
    if not summary:
        return False
    if _CHANNEL_A_FAILURE_RE.search(summary) is not None:
        return True
    if _IMPORT_ERROR_RE.search(summary) is not None and _CANNOT_IMPORT_NAME_RE.search(summary) is None:
        return True
    return False


def _is_setup_file(rel_path: str) -> bool:
    name = Path(rel_path).name
    return _SETUP_FILE_RE.fullmatch(name) is not None


def _derive_channel_a_scope(setup_rel: str) -> list[str]:
    name = Path(setup_rel).name.lower()
    if name.startswith("conftest") and name.endswith(".py"):
        parts = Path(setup_rel).parent.parts
        for idx, segment in enumerate(parts):
            if segment.casefold() in _TEST_DIR_SEGMENTS:
                return ["/".join(parts[: idx + 1])]
    return ["*"]


def _read_contained_snippet(root: Path, real_root: Path, rel_path: str) -> str:
    try:
        real_file = assert_contained_file(root / rel_path, real_root, missing_is_ok=True)
    except (SymlinkEscapeError, OSError):
        return ""
    if real_file is None:
        return ""
    try:
        with real_file.open("rb") as handle:
            chunk = handle.read(4096)
    except OSError:
        return ""
    text = chunk.decode("utf-8", errors="replace")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return sanitize_untrusted_text(stripped, max_chars=80)
    return ""


def _is_test_file(rel_path: str) -> bool:
    p = Path(rel_path)
    if any(seg.casefold() in _TEST_DIR_SEGMENTS for seg in p.parent.parts):
        return True
    name_low = p.name.casefold()
    stem_low = p.stem.casefold()
    return (
        name_low.startswith("test_")
        or stem_low.endswith("_test")
        or stem_low.endswith(".test")
        or stem_low.endswith(".spec")
        or (stem_low.endswith("test") and len(stem_low) > 4 and p.suffix.lower() in {".java", ".cs", ".kt"})
    )


def _is_excluded_channel_b_file(rel_path: str) -> bool:
    norm = _normalize_single_rel_path(rel_path)
    if norm is None:
        return True
    p = Path(norm)
    name_low = p.name.casefold()
    stem_low = p.stem.casefold()
    suffix_low = p.suffix.casefold()
    if name_low.startswith("conftest") and suffix_low == ".py":
        return True
    if suffix_low in _DOC_SUFFIXES or stem_low in _DOC_STEMS:
        return True
    if name_low in _MANIFEST_NAMES or suffix_low in _MANIFEST_SUFFIXES:
        return True
    if stem_low in _GENERIC_STEMS:
        return True
    return False


def _filter_channel_b_paths(
    status_paths: list[tuple[str, str]],
) -> tuple[list[str], list[str]]:
    """Return sorted unique `(impl_paths, test_paths)` excluding deletions, docs, harnesses, manifests, and generic stems."""
    impls: set[str] = set()
    tests: set[str] = set()
    for status, raw_path in status_paths:
        kind = (status or "").strip()[:1].upper()
        if kind in ("D", "T"):
            continue
        norm = _normalize_single_rel_path(raw_path.replace("\\", "/"))
        if norm is None or _is_excluded_channel_b_file(norm):
            continue
        if _is_test_file(norm):
            tests.add(norm)
        else:
            impls.add(norm)
    return sorted(impls), sorted(tests)


def _read_test_inspection_text(
    integration_wt: Path,
    real_wt: Path,
    test_path: str,
    added_lines_by_file: dict[str, list[str]],
) -> str | None:
    try:
        real_test = assert_contained_file(
            integration_wt / test_path,
            real_wt,
            missing_is_ok=True,
        )
    except (SymlinkEscapeError, OSError):
        return None

    parts: list[str] = []
    if real_test is not None:
        try:
            with real_test.open("rb") as handle:
                raw_bytes = handle.read(_TEST_FILE_READ_MAX_BYTES)
        except OSError:
            return None
        lines = raw_bytes.decode("utf-8", errors="replace").splitlines()[:_TEST_FILE_READ_MAX_LINES]
        parts.extend(lines)
    parts.extend(added_lines_by_file.get(test_path, []))
    return "\n".join(parts)


def _impl_matches_test(
    impl_path: str,
    test_path: str,
    test_text: str,
    impl_symbols: list[str],
) -> bool:
    p_impl = Path(impl_path)
    no_ext = impl_path[: -len(p_impl.suffix)] if p_impl.suffix else impl_path
    candidates: set[str] = set()
    parts = no_ext.split("/")
    for start in range(len(parts)):
        sub = parts[start:]
        if len(sub) == 1 and sub[0].casefold() in _GENERIC_STEMS:
            continue
        dotted = ".".join(sub)
        slashed = "/".join(sub)
        if len(dotted) >= 2:
            candidates.add(dotted)
            candidates.add(slashed)

    test_low = test_text.casefold()
    for cand in candidates:
        cand_low = cand.casefold()
        if "/" in cand_low or "." in cand_low:
            if cand_low in test_low:
                return True
        else:
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(cand_low)}(?![A-Za-z0-9_])", test_low):
                return True

    for sym in impl_symbols:
        ident = sym.split()[-1]
        if len(ident) >= 3 and re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(ident.casefold())}(?![A-Za-z0-9_])",
            test_low,
        ):
            return True

    impl_stem = p_impl.stem.casefold()
    test_stem = Path(test_path).stem.casefold()
    if len(impl_stem) >= 2 and impl_stem not in _GENERIC_STEMS:
        if test_stem in (
            f"test_{impl_stem}",
            f"{impl_stem}_test",
            f"{impl_stem}.test",
            f"{impl_stem}.spec",
        ):
            return True
    return False


def _harvest_channel_a(
    *,
    integration_wt: Path,
    real_wt: Path,
    db: Database,
    run_id: str,
    merge_paths: list[tuple[str, str]],
    added_lines_by_file: dict[str, list[str]],
    source_ref: str,
    lease_token: str,
) -> int:
    prior_attempts = db.list_swarm_task_attempts(run_id)
    has_module_failure = any(
        str(att.get("tier1_status") or "").upper() == "FAILED"
        and _is_module_resolution_failure(str(att.get("tier1_summary") or ""))
        for att in prior_attempts
    )
    if not has_module_failure:
        return 0

    setup_files = sorted(
        {
            norm
            for status, raw_path in merge_paths
            if (status or "").strip()[:1].upper() not in ("D", "T")
            and (norm := _normalize_single_rel_path(raw_path.replace("\\", "/"))) is not None
            and _is_setup_file(norm)
        }
    )

    setup_rel: str | None = None
    setup_snippet = ""
    if setup_files:
        conftests = [p for p in setup_files if Path(p).name.lower().startswith("conftest")]
        setup_rel = conftests[0] if conftests else setup_files[0]
        for line in added_lines_by_file.get(setup_rel, []):
            if _CHANNEL_A_DIFF_LINE_RE.search(line):
                setup_snippet = sanitize_untrusted_text(line, max_chars=80)
                break
        if not setup_snippet:
            setup_snippet = _read_contained_snippet(integration_wt, real_wt, setup_rel)
    else:
        for file_path in sorted(added_lines_by_file):
            for line in added_lines_by_file[file_path]:
                if _CHANNEL_A_DIFF_LINE_RE.search(line):
                    norm = _normalize_single_rel_path(file_path)
                    if norm is not None:
                        setup_rel = norm
                        setup_snippet = sanitize_untrusted_text(line, max_chars=80)
                        break
            if setup_rel is not None:
                break

    if setup_rel is None:
        return 0

    snippet_note = setup_snippet or setup_rel
    title = _truncate_unicode_safe(f"Path/import setup via {setup_rel}", MAX_TITLE_CHARS)
    body = _truncate_unicode_safe(
        f"Prior Tier-1 module/import failure fixed via {setup_rel} ({snippet_note}); "
        "follow this path/test configuration.",
        MAX_BODY_CHARS,
    )
    path_prefixes = _derive_channel_a_scope(setup_rel)
    db.upsert_domain_memory(
        kind="convention",
        title=title,
        body=body,
        path_prefixes=path_prefixes,
        source_ref=source_ref,
        lease_token=lease_token,
    )
    return 1


def _harvest_channel_b(
    *,
    integration_wt: Path,
    real_wt: Path,
    db: Database,
    run_id: str,
    task: dict[str, Any],
    head_commit: str | None,
    merge_paths: list[tuple[str, str]],
    symbols_by_file: dict[str, list[str]],
    added_lines_by_file: dict[str, list[str]],
    source_ref: str,
    lease_token: str,
) -> int:
    impl_paths, test_paths = _filter_channel_b_paths(merge_paths)
    test_text_cache: dict[str, str | None] = {}

    def _get_test_text(test_path: str) -> str | None:
        if test_path not in test_text_cache:
            test_text_cache[test_path] = _read_test_inspection_text(
                integration_wt,
                real_wt,
                test_path,
                added_lines_by_file,
            )
        return test_text_cache[test_path]

    candidate_pairs: set[tuple[str, str]] = set()

    # (i) Same-commit import-matched pairs (1x1 fallback when 0 matches)
    if impl_paths and test_paths:
        valid_tests = [t for t in test_paths if _get_test_text(t) is not None]
        same_commit_matches: set[tuple[str, str]] = set()
        for impl_path in impl_paths:
            impl_syms = symbols_by_file.get(impl_path, [])
            for test_path in valid_tests:
                test_text = _get_test_text(test_path)
                if test_text is not None and _impl_matches_test(impl_path, test_path, test_text, impl_syms):
                    same_commit_matches.add((impl_path, test_path))
        if same_commit_matches:
            candidate_pairs.update(same_commit_matches)
        elif len(impl_paths) == 1 and len(valid_tests) == 1:
            candidate_pairs.add((impl_paths[0], valid_tests[0]))

    # (ii) Split-task depends_on pairs using differing commit refs
    dep_keys = [str(k) for k in (task.get("depends_on") or []) if str(k).strip()]
    if dep_keys and (impl_paths or test_paths):
        tasks_by_key = {str(t.get("task_key")): t for t in db.list_swarm_tasks(run_id)}
        cur_head = (head_commit or "").strip()
        for dep_key in dep_keys:
            up_task = tasks_by_key.get(dep_key)
            if up_task is None or up_task.get("status") != "FINISHED":
                continue
            up_head = str(up_task.get("merged_commit") or "").strip()
            up_base = str(up_task.get("merged_base_commit") or "").strip()
            if not up_base and up_head:
                up_attempts = db.list_swarm_task_attempts(run_id, task_id=int(up_task["id"]))
                ok_atts = [a for a in up_attempts if a.get("outcome") == "OK" and a.get("start_commit")]
                if ok_atts:
                    up_base = str(ok_atts[-1]["start_commit"]).strip()
            if not up_head or not up_base or up_base == up_head or (cur_head and up_head == cur_head):
                continue
            try:
                up_status_paths = worktrees.diff_tree_status_paths(integration_wt, up_base, up_head)
            except (WorktreeOpError, OSError):
                continue
            up_impls, up_tests = _filter_channel_b_paths(up_status_paths)
            for up_impl in up_impls:
                for cur_test in test_paths:
                    test_text = _get_test_text(cur_test)
                    if test_text is not None and _impl_matches_test(up_impl, cur_test, test_text, []):
                        candidate_pairs.add((up_impl, cur_test))
            for cur_impl in impl_paths:
                impl_syms = symbols_by_file.get(cur_impl, [])
                for up_test in up_tests:
                    test_text = _get_test_text(up_test)
                    if test_text is not None and _impl_matches_test(cur_impl, up_test, test_text, impl_syms):
                        candidate_pairs.add((cur_impl, up_test))

    added = 0
    for impl_path, test_path in sorted(candidate_pairs)[:3]:
        if impl_path == test_path:
            continue
        file_syms = symbols_by_file.get(impl_path, [])
        symbols_note = ", ".join(file_syms[:4]) if file_syms else "direct test reference"
        title = _truncate_unicode_safe(
            f"Coupled test invariant: {impl_path} <-> {test_path}",
            MAX_TITLE_CHARS,
        )
        body = _truncate_unicode_safe(
            f"{impl_path} is verified by {test_path} ({symbols_note}); "
            "widen allowed_paths to include both on breaking changes.",
            MAX_BODY_CHARS,
        )
        db.upsert_domain_memory(
            kind="invariant",
            title=title,
            body=body,
            path_prefixes=sorted({impl_path, test_path}),
            source_ref=source_ref,
            lease_token=lease_token,
        )
        added += 1
    return added


def harvest_merge_memories(
    *,
    repo_root: Path,
    integration_wt: Path,
    db: Database,
    cfg: RikaConfig,
    run_id: str,
    task: dict[str, Any],
    attempt_no: int,
    base_commit: str | None,
    head_commit: str | None,
    diff_text: str,
    merge_paths: list[tuple[str, str]],
    lease_token: str,
) -> int:
    """Deterministically harvest Channel A conventions and Channel B invariants after a Tier-1-passed merge."""
    del repo_root, base_commit
    if not cfg.memory.enabled:
        return 0

    real_wt = Path(os.path.realpath(integration_wt))
    source_ref = _truncate_unicode_safe(
        f"swarm:{run_id}:t{task['id']}_a{attempt_no}",
        MAX_SOURCE_REF_CHARS,
    )
    _, _, symbols_by_file, added_lines_by_file = _extract_diff_details(diff_text)

    added = 0
    try:
        added += _harvest_channel_a(
            integration_wt=integration_wt,
            real_wt=real_wt,
            db=db,
            run_id=run_id,
            merge_paths=merge_paths,
            added_lines_by_file=added_lines_by_file,
            source_ref=source_ref,
            lease_token=lease_token,
        )
    except LeaseError:
        raise
    except Exception:
        pass

    try:
        added += _harvest_channel_b(
            integration_wt=integration_wt,
            real_wt=real_wt,
            db=db,
            run_id=run_id,
            task=task,
            head_commit=head_commit,
            merge_paths=merge_paths,
            symbols_by_file=symbols_by_file,
            added_lines_by_file=added_lines_by_file,
            source_ref=source_ref,
            lease_token=lease_token,
        )
    except LeaseError:
        raise
    except Exception:
        pass

    return added
