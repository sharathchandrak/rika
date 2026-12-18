"""Shared adapter models, protocol, error classification, and turn execution harness."""

from __future__ import annotations

import math
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol, TextIO, runtime_checkable

from pydantic import BaseModel, Field, ValidationInfo, field_validator

import rika.config as _rika_config
from rika.blackboard import StreamingSecretRedactor, atomic_write_text, redact_secrets
from rika.config import MODEL_ID_RE, AgentProfileConfig
from rika.config import resolve_binary as _orig_resolve_binary
from rika.proc import RunOutput, run_subprocess

resolve_binary = _orig_resolve_binary

_UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_STDERR_SNIPPET_MAX_CHARS = 500

_AUTH_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)not logged in"),
    re.compile(r"(?i)authentication"),
    re.compile(r"(?i)\bunauthenticated\b"),
    re.compile(r"(?i)\bunauthorized\b"),
    re.compile(r"\b401\b"),
)

_RATE_LIMIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)rate_limit"),
    re.compile(r"(?i)rate limit"),
    re.compile(r"(?i)\bquota\b"),
    re.compile(r"(?i)too many requests"),
    re.compile(r"\b429\b"),
    re.compile(r"(?i)weekly limit"),
    re.compile(r"(?i)5-hour limit"),
    re.compile(r"(?i)credit balance"),
    re.compile(r"(?i)usage limit"),
    re.compile(r"(?i)\boverloaded\b"),
)

_RETRY_AFTER_RE = re.compile(
    r'(?i)(?:"?(?:retry[_-]?after|retryAfter|reset_after|resetAfter)"?\s*[:=]\s*"?|\b(?:retry|try again)\s+in\s+)'
    r"(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|sec|seconds?|m|min|minutes?|h|hr|hours?)?"
    r"(?![-\w:/]|\.\d)"
)

_ISO_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})\b"
)


class AdapterHealth(BaseModel):
    """Health and authentication probe result for a CLI adapter."""

    agent_name: str
    found: bool
    binary_path: str | None
    version: str | None
    authenticated: bool | None
    detail: str
    smoke_ok: bool | None = None
    configured_model: str | None = None
    configured_effort: str | None = None
    detected_default_model: str | None = None


class ModelOption(BaseModel):
    """Single model option discovered for a CLI adapter."""

    id: str
    label: str
    supported_efforts: list[str] | None = None


class AgentDiscoveryResult(BaseModel):
    """Model discovery probe result for a single configured agent."""

    agent_name: str
    adapter: str
    available: bool
    default_model: str | None = None
    models: list[ModelOption] = Field(default_factory=list)
    detail: str = ""


ActivityState = Literal[
    "idle",
    "thinking",
    "reading",
    "coding",
    "testing",
    "validating",
    "waiting",
    "retrying",
    "cooldown",
    "done",
    "error",
]


class StreamEvent(BaseModel):
    """Single redacted NDJSON stream event emitted during a turn."""

    agent_name: str
    kind: Literal["stdout", "stderr", "status", "tool"]
    text: str
    timestamp: str
    activity: ActivityState | None = None
    detail: str | None = None
    sub_activity: str | None = None
    task_id: int | None = None
    role: Literal["orchestrator", "worker", "verifier"] | None = None
    delta: bool = False

    @field_validator("task_id", mode="before")
    @classmethod
    def _reject_bool_task_id(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("task_id must be an integer, not bool")
        return value

    @field_validator("detail", "sub_activity", mode="after")
    @classmethod
    def _redact_and_bound_telemetry(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is None:
            return None
        cleaned = redact_secrets(value.strip())
        if not cleaned:
            return None
        limit = 120 if info.field_name == "detail" else 32
        return cleaned[:limit]


class TurnResult(BaseModel):
    """Outcome of a single adapter turn execution."""

    status: Literal["OK", "RATE_LIMITED", "TIMEOUT", "ERROR"]
    cli_session_id: str | None
    artifact_path: str | None
    exit_code: int | None
    stderr_snippet: str
    cooldown_sec: int | None
    duration_ms: int
    reported_model: str | None = None


@runtime_checkable
class BaseAdapter(Protocol):
    """Protocol implemented by all CLI adapters."""

    async def check_health(
        self, smoke: bool = False, smoke_timeout_sec: int = 90
    ) -> AdapterHealth: ...

    async def discover_models(self) -> AgentDiscoveryResult: ...

    async def run_turn(
        self,
        prompt: str,
        cwd: Path,
        staging_dir: Path,
        stream_log_path: Path,
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
        session_id: str | None = None,
        timeout_sec: int = 300,
        env: dict[str, str] | None = None,
        on_event: Callable[[StreamEvent], None] | None = None,
        on_spawn: Callable[[int, int | None, float | None], None] | None = None,
        task_id: int | None = None,
        role: Literal["orchestrator", "worker", "verifier"] | None = None,
    ) -> TurnResult: ...


@dataclass(slots=True)
class ParsedTurnOutcome:
    """Normalized post-run output returned by an adapter-specific parser."""

    cli_session_id: str | None
    is_error: bool
    response_text: str
    error_detail: str = ""
    reported_model: str | None = None
    timed_out: bool = False


class TurnOutputParser(Protocol):
    """Per-turn streaming and finalization parser interface."""

    def on_stdout_line(
        self, line: str
    ) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str]]: ...

    def finalize(self, output: RunOutput) -> ParsedTurnOutcome: ...


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`."""
    return datetime.now(timezone.utc).strftime(_UTC_FORMAT)


def _write_stream_event(
    log_file: TextIO,
    event: StreamEvent,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> None:
    log_file.write(event.model_dump_json() + "\n")
    log_file.flush()
    if on_event is not None:
        on_event(event)


def append_stream_event(
    stream_log_path: Path,
    event: StreamEvent,
    on_event: Callable[[StreamEvent], None] | None = None,
) -> None:
    """Append a single `StreamEvent` NDJSON line and invoke `on_event`."""
    log_path = Path(stream_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as log_file:
        _write_stream_event(log_file, event, on_event=on_event)


def resolve_adapter_binary(profile: AgentProfileConfig) -> list[str] | None:
    """Resolve binary prefix while honoring monkeypatches on either config or base."""
    if resolve_binary is not _orig_resolve_binary:
        return resolve_binary(profile)
    return _rika_config.resolve_binary(profile)


def _extract_retry_after_seconds(text: str) -> int | None:
    match = _RETRY_AFTER_RE.search(text)
    if match:
        amount = float(match.group(1))
        unit = (match.group(2) or "s").lower()
        if unit.startswith("ms") or unit.startswith("millisecond"):
            seconds = amount / 1000.0
        elif unit.startswith("m"):
            seconds = amount * 60.0
        elif unit.startswith("h"):
            seconds = amount * 3600.0
        else:
            seconds = amount
        if seconds <= 0:
            return 0
        return max(1, math.ceil(seconds))

    now = datetime.now(timezone.utc)
    for ts_match in _ISO_TIMESTAMP_RE.finditer(text):
        raw_ts = ts_match.group(0)
        try:
            reset_dt = datetime.fromisoformat(raw_ts)
        except ValueError:
            continue
        if reset_dt.tzinfo is None:
            reset_dt = reset_dt.replace(tzinfo=timezone.utc)
        delta = (reset_dt - now).total_seconds()
        if delta > 0:
            return max(1, math.ceil(delta))
    return None


def classify_error(
    stdout_text: str,
    stderr_text: str,
    exit_code: int | None,
    default_cooldown_sec: int,
) -> tuple[str, int | None]:
    """Classify a failed turn into `(status, cooldown_sec)`.

    Must only be called on failure (`exit_code != 0` or adapter-reported error).
    Auth errors always take precedence over rate-limit patterns.
    """
    del exit_code
    combined = f"{stdout_text}\n{stderr_text}"
    if any(pattern.search(combined) for pattern in _AUTH_ERROR_PATTERNS):
        return ("ERROR", None)

    if any(pattern.search(combined) for pattern in _RATE_LIMIT_PATTERNS):
        extracted = _extract_retry_after_seconds(combined)
        cooldown = default_cooldown_sec if extracted is None else extracted
        return ("RATE_LIMITED", cooldown)

    return ("ERROR", None)


def _first_non_empty_line(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return None


def _build_stderr_snippet(
    stderr_text: str,
    error_detail: str = "",
    stdout_text: str = "",
    *,
    is_failure: bool = False,
) -> str:
    source = stderr_text.strip()
    if not source and is_failure:
        source = error_detail.strip() or stdout_text.strip()
    if not source:
        return ""
    redacted = redact_secrets(source)
    if len(redacted) <= _STDERR_SNIPPET_MAX_CHARS:
        return redacted
    return redacted[-_STDERR_SNIPPET_MAX_CHARS:]


def _validate_discovered_model_id(raw: Any) -> str | None:
    """Validate and sanitize a model identifier returned by CLI discovery probes."""
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or ".." in val:
        return None
    if redact_secrets(val) != val:
        return None
    if MODEL_ID_RE.fullmatch(val) is None:
        return None
    return val


class CliAdapterBase:
    """Shared implementation for CLI-backed adapters."""

    def __init__(
        self,
        agent_name: str,
        profile: AgentProfileConfig,
        default_cooldown_sec: int = 300,
    ) -> None:
        self.agent_name = agent_name
        self.profile = profile
        self.default_cooldown_sec = default_cooldown_sec

    def auth_check_argv(self) -> list[str]:
        raise NotImplementedError

    def parse_auth_status(self, output: RunOutput) -> tuple[bool | None, str]:
        raise NotImplementedError

    def build_turn_argv(
        self,
        prefix: list[str],
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
        cwd: Path,
        staging_dir: Path,
        session_id: str | None,
        timeout_sec: int,
    ) -> list[str]:
        raise NotImplementedError

    def format_stdin(self, prompt: str) -> str:
        return prompt

    def new_turn_parser(self, staging_dir: Path) -> TurnOutputParser:
        raise NotImplementedError

    async def _run_probe(
        self, argv: list[str], *, timeout_sec: float = 15.0
    ) -> RunOutput:
        """Execute a short non-mutating CLI probe in an isolated temporary directory."""
        with tempfile.TemporaryDirectory(
            prefix="rika_probe_", ignore_cleanup_errors=True
        ) as tmp_dir:
            return await run_subprocess(
                argv,
                stdin_text="",
                cwd=Path(tmp_dir),
                timeout_sec=timeout_sec,
                env={"RIKA_NESTED": "1"},
            )

    async def detect_default_model(self, prefix: list[str]) -> str | None:
        """Detect the adapter's CLI-configured default model without burning tokens."""
        del prefix
        return None

    async def _discover_models_with_prefix(
        self, prefix: list[str]
    ) -> AgentDiscoveryResult:
        """Discover models given a resolved binary prefix."""
        del prefix
        return AgentDiscoveryResult(
            agent_name=self.agent_name,
            adapter=self.profile.adapter,
            available=True,
        )

    async def discover_models(self) -> AgentDiscoveryResult:
        """Discover available/default models for this adapter without burning tokens."""
        prefix = resolve_adapter_binary(self.profile)
        if not prefix:
            return AgentDiscoveryResult(
                agent_name=self.agent_name,
                adapter=self.profile.adapter,
                available=False,
                detail=f"Executable not found for adapter '{self.profile.adapter}'",
            )
        return await self._discover_models_with_prefix(prefix)

    async def check_health(
        self, smoke: bool = False, smoke_timeout_sec: int = 90
    ) -> AdapterHealth:
        configured_model = self.profile.model or None
        configured_effort = self.profile.effort or None
        prefix = resolve_adapter_binary(self.profile)
        if not prefix:
            return AdapterHealth(
                agent_name=self.agent_name,
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail=f"Executable not found for adapter '{self.profile.adapter}'",
                configured_model=configured_model,
                configured_effort=configured_effort,
                detected_default_model=None,
            )

        binary_path = prefix[-1] if len(prefix) > 1 else prefix[0]
        details: list[str] = []

        version_out = await self._run_probe([*prefix, "--version"], timeout_sec=15)
        version: str | None = None
        if not version_out.timed_out and version_out.exit_code == 0:
            version = _first_non_empty_line(version_out.stdout) or _first_non_empty_line(
                version_out.stderr
            )
        else:
            details.append(
                f"version probe failed (exit={version_out.exit_code}, timed_out={version_out.timed_out})"
            )

        auth_out = await self._run_probe([*prefix, *self.auth_check_argv()], timeout_sec=15)
        authenticated, auth_detail = self.parse_auth_status(auth_out)
        if auth_detail:
            details.append(auth_detail)

        detected_default_model: str | None = None
        if not self.profile.model:
            detected_default_model = await self.detect_default_model(prefix)

        smoke_ok: bool | None = None
        if smoke and authenticated is not False:
            with tempfile.TemporaryDirectory(
                prefix=f"rika_smoke_{self.agent_name}_", ignore_cleanup_errors=True
            ) as tmp_dir:
                smoke_root = Path(tmp_dir)
                smoke_res = await self.run_turn(
                    "Reply with OK only.",
                    cwd=smoke_root,
                    staging_dir=smoke_root / "staging",
                    stream_log_path=smoke_root / "smoke.ndjson",
                    mode="READ_ONLY",
                    timeout_sec=max(1, int(smoke_timeout_sec)),
                )
            if smoke_res.status == "OK":
                if authenticated is None:
                    authenticated = True
                smoke_ok = True
                details.append("smoke=OK")
            else:
                if smoke_res.status == "ERROR" and any(
                    pattern.search(smoke_res.stderr_snippet) for pattern in _AUTH_ERROR_PATTERNS
                ):
                    authenticated = False
                smoke_ok = False
                details.append(f"smoke={smoke_res.status}: {smoke_res.stderr_snippet}")

        return AdapterHealth(
            agent_name=self.agent_name,
            found=True,
            binary_path=binary_path,
            version=version,
            authenticated=authenticated,
            detail="; ".join(details),
            smoke_ok=smoke_ok,
            configured_model=configured_model,
            configured_effort=configured_effort,
            detected_default_model=detected_default_model,
        )

    async def run_turn(
        self,
        prompt: str,
        cwd: Path,
        staging_dir: Path,
        stream_log_path: Path,
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
        session_id: str | None = None,
        timeout_sec: int = 300,
        env: dict[str, str] | None = None,
        on_event: Callable[[StreamEvent], None] | None = None,
        on_spawn: Callable[[int, int | None, float | None], None] | None = None,
        task_id: int | None = None,
        role: Literal["orchestrator", "worker", "verifier"] | None = None,
    ) -> TurnResult:
        prefix = resolve_adapter_binary(self.profile)
        if not prefix:
            return TurnResult(
                status="ERROR",
                cli_session_id=None,
                artifact_path=None,
                exit_code=None,
                stderr_snippet=f"Executable not found for adapter '{self.profile.adapter}'",
                cooldown_sec=None,
                duration_ms=0,
            )

        cwd_path = Path(cwd)
        staging_path = Path(staging_dir)
        staging_path.mkdir(parents=True, exist_ok=True)
        log_path = Path(stream_log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)

        argv = self.build_turn_argv(
            prefix=prefix,
            mode=mode,
            cwd=cwd_path,
            staging_dir=staging_path,
            session_id=session_id,
            timeout_sec=timeout_sec,
        )
        stdin_payload = self.format_stdin(prompt)
        parser = self.new_turn_parser(staging_path)

        with log_path.open("a", encoding="utf-8", newline="\n") as log_file:
            delta_redactor = StreamingSecretRedactor()
            last_delta_sig: tuple[ActivityState | None, str | None, str | None] | None = None

            def _write_event(
                kind: Literal["stdout", "stderr", "status", "tool"],
                text: str,
                activity: ActivityState | None = None,
                detail: str | None = None,
                sub_activity: str | None = None,
                *,
                delta: bool = False,
                already_redacted: bool = False,
            ) -> None:
                event = StreamEvent(
                    agent_name=self.agent_name,
                    kind=kind,
                    text=text if already_redacted else redact_secrets(text),
                    timestamp=utc_now_iso(),
                    activity=activity,
                    detail=detail,
                    sub_activity=sub_activity,
                    task_id=task_id,
                    role=role,
                    delta=delta,
                )
                _write_stream_event(log_file, event, on_event=on_event)

            def _flush_delta_redactor() -> None:
                nonlocal last_delta_sig
                last_delta_sig = None
                flushed = delta_redactor.flush()
                if flushed:
                    _write_event(
                        "stdout",
                        flushed,
                        activity=None,
                        detail=None,
                        sub_activity=None,
                        delta=True,
                        already_redacted=True,
                    )

            def _emit(
                kind: Literal["stdout", "stderr", "status", "tool"],
                text: str,
                activity: ActivityState | None = None,
                detail: str | None = None,
                sub_activity: str | None = None,
                delta: bool = False,
            ) -> None:
                nonlocal last_delta_sig
                is_delta = bool(delta) and kind == "stdout"
                if is_delta:
                    if not text and activity is None:
                        return
                    redacted_delta = delta_redactor.feed(text) if text else ""
                    sig = (activity, detail, sub_activity)
                    if redacted_delta == "" and (
                        activity is None or sig == last_delta_sig
                    ):
                        return
                    last_delta_sig = sig
                    _write_event(
                        kind,
                        redacted_delta,
                        activity=activity,
                        detail=detail,
                        sub_activity=sub_activity,
                        delta=True,
                        already_redacted=True,
                    )
                    return

                if kind == "stdout" or activity in ("done", "error"):
                    _flush_delta_redactor()

                if not text.strip() and activity is None:
                    return
                last_delta_sig = None
                _write_event(
                    kind,
                    text,
                    activity=activity,
                    detail=detail,
                    sub_activity=sub_activity,
                    delta=False,
                    already_redacted=False,
                )

            stdout_stream_events_fn = getattr(parser, "on_stdout_stream_events", None)
            stdout_events_fn = getattr(parser, "on_stdout_events", None)

            def _handle_stdout(line: str) -> None:
                if callable(stdout_stream_events_fn):
                    raw_events = stdout_stream_events_fn(line, mode=mode)
                    events = [
                        (kind, text, activity, detail, sub_activity, bool(delta))
                        for kind, text, activity, detail, sub_activity, delta in raw_events
                    ]
                elif callable(stdout_events_fn):
                    raw_events = stdout_events_fn(line, mode=mode)
                    events = [
                        (kind, text, activity, detail, sub_activity, False)
                        for kind, text, activity, detail, sub_activity in raw_events
                    ]
                else:
                    events = [
                        (kind, text, None, None, None, False)
                        for kind, text in parser.on_stdout_line(line)
                    ]
                for kind, text, activity, detail, sub_activity, delta in events:
                    _emit(kind, text, activity, detail, sub_activity, delta=delta)

            def _handle_stderr(line: str) -> None:
                _emit("stderr", line)

            turn_env = {**(env or {}), "RIKA_NESTED": "1"}
            run_out = await run_subprocess(
                argv,
                stdin_text=stdin_payload,
                cwd=cwd_path,
                timeout_sec=float(timeout_sec),
                env=turn_env,
                on_stdout_line=_handle_stdout,
                on_stderr_line=_handle_stderr,
                on_spawn=on_spawn,
            )
            _flush_delta_redactor()

        parsed = parser.finalize(run_out)
        reported_model = (
            redact_secrets(parsed.reported_model.strip()) or None
            if isinstance(parsed.reported_model, str)
            else None
        )

        if run_out.timed_out or parsed.timed_out:
            return TurnResult(
                status="TIMEOUT",
                cli_session_id=parsed.cli_session_id,
                artifact_path=None,
                exit_code=None if run_out.timed_out else run_out.exit_code,
                stderr_snippet=_build_stderr_snippet(
                    run_out.stderr,
                    parsed.error_detail or f"Timed out after {timeout_sec}s",
                    run_out.stdout,
                    is_failure=True,
                ),
                cooldown_sec=None,
                duration_ms=run_out.duration_ms,
                reported_model=reported_model,
            )

        failed = run_out.exit_code != 0 or parsed.is_error
        if failed:
            classify_stdout = "\n".join(
                part
                for part in (parsed.error_detail, parsed.response_text, run_out.stdout)
                if part
            )
            status_str, cooldown = classify_error(
                classify_stdout,
                run_out.stderr,
                run_out.exit_code,
                self.default_cooldown_sec,
            )
            status_lit: Literal["RATE_LIMITED", "ERROR"] = (
                "RATE_LIMITED" if status_str == "RATE_LIMITED" else "ERROR"
            )
            return TurnResult(
                status=status_lit,
                cli_session_id=parsed.cli_session_id,
                artifact_path=None,
                exit_code=run_out.exit_code,
                stderr_snippet=_build_stderr_snippet(
                    run_out.stderr,
                    parsed.error_detail or parsed.response_text,
                    run_out.stdout,
                    is_failure=True,
                ),
                cooldown_sec=cooldown,
                duration_ms=run_out.duration_ms,
                reported_model=reported_model,
            )

        artifact_path: str | None = None
        if mode == "READ_ONLY":
            turn_path = staging_path / f"{self.agent_name}_turn.md"
            redacted_response = redact_secrets(parsed.response_text)
            atomic_write_text(turn_path, redacted_response)
            artifact_path = str(turn_path)

        return TurnResult(
            status="OK",
            cli_session_id=parsed.cli_session_id,
            artifact_path=artifact_path,
            exit_code=run_out.exit_code,
            stderr_snippet=_build_stderr_snippet(run_out.stderr, is_failure=False),
            cooldown_sec=None,
            duration_ms=run_out.duration_ms,
            reported_model=reported_model,
        )
