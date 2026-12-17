"""Deterministic zero-LLM RIKA:BRIEF parser and XML-fenced delta compiler."""

from __future__ import annotations

import html
import json
import re
import secrets
import unicodedata
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from rika.blackboard import redact_secrets

SCHEMA_WARNING = "SCHEMA_WARNING: missing or invalid rika-brief block"

_POSITION_MAX = 200
_KEY_CHOICES_MAX = 350
_RISKS_MAX = 350
_FILES_MAX = 150
_DEFAULT_MAX_CHARS = 1200

_OPEN_RIKA_BRIEF_RE = re.compile(
    r"^[ \t]{0,3}(`{3,})\s*rika-brief[ \t]*$", re.IGNORECASE
)
_ANY_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$")
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+.+$")
_BULLET_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+.+$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

_RIKA_TAG_RE = re.compile(r"(?i)<(\s*/?\s*rika_[A-Za-z0-9_]+)")
_HTML_COMMENT_RE = re.compile(r"<!--|-->")
_MD_FENCE_TOKEN_RE = re.compile(r"`{3,}|~{3,}")
_MD_BLOCKQUOTE_PREFIX_RE = re.compile(r"^[ \t]{0,3}(?:>[ \t]*)+")
_MD_SETEXT_LINE_RE = re.compile(r"^[ \t]{0,3}(?:={2,}|-{2,})[ \t]*$")
_MD_ATX_HEADING_PREFIX_RE = re.compile(r"^[ \t]{0,3}#{1,6}(?:\s|$)")
_MD_LIST_PREFIX_RE = re.compile(r"^[ \t]{0,3}(?:[-*+]|\d+[.)])\s+")
_PARTIAL_RIKA_PREFIXES = "|".join(
    "rika_untrusted_data"[:i] for i in range(len("rika_untrusted_data"), 0, -1)
)
_PARTIAL_UNTRUSTED_TAIL_RE = re.compile(
    r"(?:<(?:/?rika_untrusted_data|!--)[^>\n]*|<(?:/?(?:"
    + _PARTIAL_RIKA_PREFIXES
    + r")?|!-{0,2}))$",
    re.IGNORECASE,
)


class BriefData(BaseModel):
    """Structured summary parsed from a top-level `rika-brief` JSON block."""

    position: str = ""
    key_choices: list[str] = Field(default_factory=list)
    risks_or_conflicts: list[str] = Field(default_factory=list)
    files_referenced: list[str] = Field(default_factory=list)

    @field_validator("position", mode="before")
    @classmethod
    def _coerce_position(cls, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (int, float, bool)):
            return str(value)
        raise ValueError("position must be a string")

    @field_validator(
        "key_choices",
        "risks_or_conflicts",
        "files_referenced",
        mode="before",
    )
    @classmethod
    def _coerce_str_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            cleaned = value.strip()
            return [cleaned] if cleaned else []
        if isinstance(value, (int, float, bool)):
            return [str(value)]
        if isinstance(value, (list, tuple)):
            items: list[str] = []
            for item in value:
                if item is None:
                    continue
                if isinstance(item, (dict, list, tuple)):
                    raise ValueError("list items must be scalar values")
                cleaned = str(item).strip()
                if cleaned:
                    items.append(cleaned)
            return items
        raise ValueError("field must be a list of strings or scalar string")


@dataclass(slots=True)
class CompiledEntry:
    """Deterministic compiled brief payload for one agent turn."""

    agent_name: str
    formatted_md: str
    used_fallback: bool
    warning: str | None


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sanitize_payload(text: str) -> str:
    """Redact secrets and neutralize Rika XML tags and HTML comments."""
    cleaned = redact_secrets(_normalize_newlines(text))
    cleaned = _RIKA_TAG_RE.sub(r"&lt;\1", cleaned)
    cleaned = _HTML_COMMENT_RE.sub(
        lambda m: "&lt;!--" if m.group(0) == "<!--" else "--&gt;",
        cleaned,
    )
    return cleaned


def _is_continuation_char(ch: str) -> bool:
    code = ord(ch)
    return (
        unicodedata.category(ch).startswith("M")
        or ch == "\u200d"
        or 0xFE00 <= code <= 0xFE0F
        or 0xE0100 <= code <= 0xE01EF
    )


def _truncate_unicode_safe(text: str, max_chars: int) -> str:
    """Truncate `text` to at most `max_chars` without splitting grapheme clusters."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    end = max_chars
    while end > 0 and (
        _is_continuation_char(text[end]) or text[end - 1] == "\u200d"
    ):
        end -= 1
    return text[:end]


def _clamp_with_fences(text: str, max_chars: int) -> str:
    """Clamp `text` to `max_chars` at Unicode boundaries and close odd backtick fences."""
    if max_chars <= 0:
        return ""

    clamped = _truncate_unicode_safe(text, max_chars)
    if clamped.count("```") % 2 == 0:
        return clamped

    if max_chars <= 4:
        return _truncate_unicode_safe(clamped.replace("```", ""), max_chars)

    if len(clamped) + 4 <= max_chars:
        return f"{clamped}\n```"

    reserved = _truncate_unicode_safe(text, max_chars - 4)
    if reserved.count("```") % 2 == 1:
        return f"{reserved}\n```"
    return reserved


def _collapse_ws(text: str) -> str:
    return " ".join(text.split())


def _neutralize_markdown_line(line: str) -> str:
    """Replace Markdown structural breakout tokens on a single line with spaces."""
    cleaned = _MD_FENCE_TOKEN_RE.sub(" ", line)
    while True:
        prev = cleaned
        cleaned = _MD_BLOCKQUOTE_PREFIX_RE.sub(" ", cleaned)
        cleaned = _MD_SETEXT_LINE_RE.sub(" ", cleaned)
        cleaned = _MD_LIST_PREFIX_RE.sub(" ", cleaned)
        cleaned = _MD_ATX_HEADING_PREFIX_RE.sub(" ", cleaned)
        if cleaned == prev:
            break
    return cleaned


def sanitize_untrusted_text(text: str, *, max_chars: int | None = None) -> str:
    """Neutralize Markdown structural breakouts, redact secrets, and bound untrusted text."""
    normalized = _normalize_newlines(text)
    neutralized = "\n".join(
        _neutralize_markdown_line(line) for line in normalized.split("\n")
    )
    cleaned = _collapse_ws(_sanitize_payload(neutralized))
    if max_chars is not None:
        cleaned = _truncate_unicode_safe(cleaned, max_chars)
    return _PARTIAL_UNTRUSTED_TAIL_RE.sub("", cleaned).rstrip()


def _join_within_budget(
    items: list[str],
    *,
    prefix: str,
    sep: str,
    empty: str,
    max_chars: int,
) -> str:
    if not items:
        return empty
    kept: list[str] = []
    for raw_item in items:
        item = _sanitize_payload(_collapse_ws(raw_item))
        if not item:
            continue
        candidate = f"{prefix}{item}"
        if not kept:
            if len(candidate) <= max_chars:
                kept.append(candidate)
            else:
                kept.append(
                    prefix
                    + _truncate_unicode_safe(item, max(0, max_chars - len(prefix)))
                )
                break
        else:
            joined = sep.join([*kept, candidate])
            if len(joined) <= max_chars:
                kept.append(candidate)
            else:
                break
    return sep.join(kept) if kept else empty


def _extract_first_fenced_block(
    raw_md: str,
    info_name: str,
) -> tuple[bool, str | None, tuple[int, int] | None]:
    """Return `(found_opener, block_body, closed_span)` for the first top-level `info_name` fence."""
    cleaned_info = info_name.strip()
    if not cleaned_info:
        raise ValueError("info_name must be non-empty")
    open_re = re.compile(
        rf"^[ \t]{{0,3}}(`{{3,}})\s*{re.escape(cleaned_info)}[ \t]*$",
        re.IGNORECASE,
    )
    lines = _normalize_newlines(raw_md).split("\n")
    outer_fence: tuple[str, int] | None = None
    target_fence_len: int | None = None
    target_start_idx: int | None = None
    body_lines: list[str] = []

    for idx, line in enumerate(lines):
        if target_fence_len is not None and target_start_idx is not None:
            close_m = _FENCE_CLOSE_RE.match(line)
            if (
                close_m
                and close_m.group(1)[0] == "`"
                and len(close_m.group(1)) >= target_fence_len
            ):
                return True, "\n".join(body_lines), (target_start_idx, idx)
            body_lines.append(line)
            continue

        if line.lstrip().startswith(">"):
            continue

        if outer_fence is not None:
            close_m = _FENCE_CLOSE_RE.match(line)
            if (
                close_m
                and close_m.group(1)[0] == outer_fence[0]
                and len(close_m.group(1)) >= outer_fence[1]
            ):
                outer_fence = None
            continue

        target_m = open_re.match(line)
        if target_m:
            target_fence_len = len(target_m.group(1))
            target_start_idx = idx
            continue

        fence_m = _ANY_FENCE_OPEN_RE.match(line)
        if fence_m:
            fence_token = fence_m.group(1)
            info = fence_m.group(2)
            if not (fence_token[0] == "`" and "`" in info):
                outer_fence = (fence_token[0], len(fence_token))

    if target_fence_len is not None:
        return True, None, None
    return False, None, None


def _extract_first_rika_brief_block(
    raw_md: str,
) -> tuple[bool, str | None, tuple[int, int] | None]:
    """Return `(found_opener, block_body, closed_span)` for the first top-level `rika-brief` fence."""
    return _extract_first_fenced_block(raw_md, "rika-brief")


def _format_brief_data(data: BriefData, max_chars: int) -> str:
    pos_raw = _sanitize_payload(_collapse_ws(data.position))
    pos_text = _truncate_unicode_safe(pos_raw, _POSITION_MAX) if pos_raw else "(none)"
    choices_text = _join_within_budget(
        data.key_choices,
        prefix="- ",
        sep="\n",
        empty="- (none)",
        max_chars=_KEY_CHOICES_MAX,
    )
    risks_text = _join_within_budget(
        data.risks_or_conflicts,
        prefix="- ",
        sep="\n",
        empty="- (none)",
        max_chars=_RISKS_MAX,
    )
    files_text = _join_within_budget(
        data.files_referenced,
        prefix="",
        sep=", ",
        empty="(none)",
        max_chars=_FILES_MAX,
    )

    formatted = (
        f"**Position:** {pos_text}\n\n"
        f"**Key Choices:**\n{choices_text}\n\n"
        f"**Risks / Conflicts:**\n{risks_text}\n\n"
        f"**Files Referenced:** {files_text}"
    )
    return _clamp_with_fences(_sanitize_payload(formatted), max_chars)


def _extract_leading_sentences(text: str, budget: int) -> str:
    collapsed = _collapse_ws(text)
    if not collapsed:
        return ""
    sentences = _SENTENCE_SPLIT_RE.split(collapsed)
    kept: list[str] = []
    for sentence in sentences:
        if not sentence:
            continue
        candidate = " ".join([*kept, sentence])
        if len(candidate) <= budget:
            kept.append(sentence)
        else:
            break
    if kept:
        return " ".join(kept)
    return _truncate_unicode_safe(collapsed, budget)


def _has_matching_backtick_closer(
    lines: list[str],
    start_idx: int,
    fence_len: int,
) -> bool:
    for line in lines[start_idx + 1 :]:
        close_m = _FENCE_CLOSE_RE.match(line)
        if (
            close_m
            and close_m.group(1)[0] == "`"
            and len(close_m.group(1)) >= fence_len
        ):
            return True
    return False


def _strip_line_span(raw_md: str, span: tuple[int, int]) -> str:
    start_idx, end_idx = span
    lines = _normalize_newlines(raw_md).split("\n")
    kept = [line for idx, line in enumerate(lines) if not (start_idx <= idx <= end_idx)]
    return "\n".join(kept)


def _build_fallback_markdown(raw_md: str, max_chars: int) -> str:
    sanitized = _sanitize_payload(raw_md)
    lines = sanitized.split("\n")

    first_heading: str | None = None
    heading_idx: int | None = None
    bullet_lines: list[str] = []
    bullet_indices: set[int] = set()
    in_fence: tuple[str, int] | None = None

    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith(">"):
            continue
        if in_fence is not None:
            close_m = _FENCE_CLOSE_RE.match(line)
            if (
                close_m
                and close_m.group(1)[0] == in_fence[0]
                and len(close_m.group(1)) >= in_fence[1]
            ):
                in_fence = None
            continue
        brief_m = _OPEN_RIKA_BRIEF_RE.match(line)
        if brief_m:
            fence_len = len(brief_m.group(1))
            if _has_matching_backtick_closer(lines, idx, fence_len):
                in_fence = ("`", fence_len)
            continue
        fence_m = _ANY_FENCE_OPEN_RE.match(line)
        if fence_m:
            fence_token = fence_m.group(1)
            info = fence_m.group(2)
            if not (fence_token[0] == "`" and "`" in info):
                in_fence = (fence_token[0], len(fence_token))
            continue
        if first_heading is None and _HEADING_RE.match(line):
            first_heading = line.strip()
            heading_idx = idx
        elif _BULLET_RE.match(line):
            bullet_lines.append(line.rstrip())
            bullet_indices.add(idx)

    parts: list[str] = ["[UNVALIDATED FALLBACK]"]
    if first_heading is not None:
        parts.append(first_heading)
    if bullet_lines:
        parts.append("\n".join(bullet_lines))

    bullet_chars = sum(len(b) for b in bullet_lines)
    if len(bullet_lines) < 2 and bullet_chars < 120:
        skip_indices = set(bullet_indices)
        if heading_idx is not None:
            skip_indices.add(heading_idx)

        remaining_lines = [
            line
            for idx, line in enumerate(lines)
            if idx not in skip_indices and not _OPEN_RIKA_BRIEF_RE.match(line)
        ]
        remaining_text = "\n".join(remaining_lines).strip()
        if remaining_text:
            if "```" in remaining_text:
                parts.append(remaining_text)
            else:
                prefix_len = sum(len(p) for p in parts) + 2 * len(parts)
                sentence_budget = max(0, max_chars - prefix_len)
                prose = _extract_leading_sentences(remaining_text, sentence_budget)
                if prose:
                    parts.append(prose)

    combined = "\n\n".join(parts)
    return _clamp_with_fences(combined, max_chars)


def extract_brief(
    agent_name: str,
    raw_md: str,
    max_chars: int = _DEFAULT_MAX_CHARS,
) -> CompiledEntry:
    """Deterministically parse a `rika-brief` JSON block or fall back cleanly."""
    found_opener, block_body, closed_span = _extract_first_rika_brief_block(raw_md)
    if found_opener and block_body is not None:
        try:
            parsed = json.loads(block_body)
        except json.JSONDecodeError:
            parsed = None

        if isinstance(parsed, dict):
            try:
                data = BriefData.model_validate(parsed)
            except ValidationError:
                data = None

            if data is not None and (
                data.position.strip()
                or data.key_choices
                or data.risks_or_conflicts
                or data.files_referenced
            ):
                return CompiledEntry(
                    agent_name=agent_name,
                    formatted_md=_format_brief_data(data, max_chars),
                    used_fallback=False,
                    warning=None,
                )

    fallback_source = (
        _strip_line_span(raw_md, closed_span) if closed_span is not None else raw_md
    )
    return CompiledEntry(
        agent_name=agent_name,
        formatted_md=_build_fallback_markdown(fallback_source, max_chars),
        used_fallback=True,
        warning=SCHEMA_WARNING,
    )


def compile_round_delta(
    round_no: int,
    entries: list[CompiledEntry],
    max_chars_per_agent: int = _DEFAULT_MAX_CHARS,
    nonce: str | None = None,
) -> str:
    """Compile agent entries into a nonce-fenced `## Round <N> Delta` document."""
    active_nonce = nonce if nonce is not None else secrets.token_hex(8)
    header = f"## Round {round_no} Delta"
    if not entries:
        return f"{header}\n"

    blocks: list[str] = []
    for entry in entries:
        sanitized = _sanitize_payload(entry.formatted_md)
        payload = _clamp_with_fences(sanitized, max_chars_per_agent)
        safe_agent = html.escape(entry.agent_name, quote=True)
        safe_nonce = html.escape(active_nonce, quote=True)
        blocks.append(
            f'<rika_peer_data agent="{safe_agent}" nonce="{safe_nonce}">\n'
            f"{payload}\n"
            "</rika_peer_data>"
        )

    return f"{header}\n\n" + "\n\n".join(blocks) + "\n"
