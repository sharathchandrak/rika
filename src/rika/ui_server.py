"""Authenticated 127.0.0.1 Starlette + SSE server for Rika."""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

import anyio
import uvicorn
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request, cookie_parser
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rika import queries, settings
from rika.bakeoff import BakeoffError, run_bakeoff, run_clean
from rika.blackboard import get_staging_root, redact_secrets
from rika.cleanliness import CleanlinessError
from rika.config import AGENT_NAME_RE, load_config
from rika.db import Database, LeaseError, PhaseTransitionError
from rika.fs_safety import SymlinkEscapeError, is_link_or_junction
from rika.lock import LockError, run_lock
from rika.orchestrator import OrchestrationError, run_council, run_critique, run_retry
from rika.proc import reap_process_tree
from rika.queries import (
    ArtifactNotFoundError,
    ForbiddenPathError,
    InvalidQueryParamError,
    QueryError,
    RepoScopeError,
    RoomNotInitializedError,
)

_COOKIE_NAME = "rika_session"
_CSP_VALUE = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", _CSP_VALUE.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)
_SECURITY_HEADER_NAMES = frozenset(name for name, _ in _SECURITY_HEADERS)
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_ENCODED_TRAVERSAL_RE = re.compile(r"%2f|%5c|%2e%2e", re.IGNORECASE)

_HEARTBEAT_INTERVAL_SEC = 15.0
_STREAM_POLL_STEP_SEC = 0.1
_STREAM_POLL_STEPS = 3
_STATE_POLL_INTERVAL_SEC = 1.0

_POST_ERRORS = (
    LeaseError,
    OrchestrationError,
    LockError,
    BakeoffError,
    CleanlinessError,
    PhaseTransitionError,
    QueryError,
    SymlinkEscapeError,
    ValidationError,
    ValueError,
    LookupError,
    tomllib.TOMLDecodeError,
    sqlite3.Error,
    OSError,
)


class UiServerError(RuntimeError):
    """Raised when Rika UI server configuration, binding, or startup fails."""


@dataclass(slots=True)
class UiServerHandle:
    """Control handle exposed once the loopback UI server is listening."""

    host: str
    port: int
    launch_token: str
    bearer_token: str
    login_url: str
    app: Starlette
    server: uvicorn.Server | None = None
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def stop(self) -> None:
        """Signal open SSE streams and Uvicorn's main loop to exit cleanly."""
        self.stop_event.set()
        if self.server is not None:
            self.server.should_exit = True


class _AuthState:
    """Thread-safe single-use launch token, session cookie, and bearer state."""

    def __init__(self, launch_token: str, bearer_token: str) -> None:
        self.launch_token = launch_token
        self.bearer_token = bearer_token
        self._session_token: str | None = None
        self._launch_consumed = False
        self._lock = threading.Lock()

    @staticmethod
    def _constant_time_eq(a: str, b: str) -> bool:
        return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))

    def consume_launch_token(self, candidate: str | None) -> str | None:
        """Validate `candidate` in constant time and issue a single session token."""
        provided = candidate if candidate is not None else ""
        with self._lock:
            matches = self._constant_time_eq(provided, self.launch_token)
            if self._launch_consumed or not candidate or not matches:
                return None
            self._launch_consumed = True
            self._session_token = secrets.token_urlsafe(32)
            return self._session_token

    def is_valid_bearer(self, token: str) -> bool:
        return bool(token) and self._constant_time_eq(token, self.bearer_token)

    def is_valid_session(self, cookie_val: str | None) -> bool:
        if not cookie_val:
            return False
        with self._lock:
            active = self._session_token
        if not active:
            return False
        return self._constant_time_eq(cookie_val, active)


class _SecurityMiddleware:
    """Pure ASGI middleware enforcing Host, Auth precedence, CSRF/CSWSH, and CSP."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        bound_port: int,
        auth_state: _AuthState,
    ) -> None:
        self.app = app
        self.expected_host = f"127.0.0.1:{bound_port}"
        self.expected_origin = f"http://127.0.0.1:{bound_port}"
        self.auth_state = auth_state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def secured_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                kept = [
                    (k, v)
                    for k, v in raw_headers
                    if k.lower() not in _SECURITY_HEADER_NAMES
                ]
                kept.extend(_SECURITY_HEADERS)
                message = {**message, "headers": kept}
            await send(message)

        async def reject(
            status_code: int,
            detail: str,
            *,
            headers: dict[str, str] | None = None,
        ) -> None:
            response = JSONResponse(
                {"error": detail},
                status_code=status_code,
                headers=headers,
            )
            await response(scope, receive, secured_send)

        header_map: dict[bytes, list[bytes]] = {}
        for raw_name, raw_value in scope.get("headers", ()):
            header_map.setdefault(raw_name.lower(), []).append(raw_value)

        host_vals = header_map.get(b"host", [])
        if len(host_vals) != 1:
            await reject(403, "Invalid Host header")
            return
        host_str = host_vals[0].decode("latin-1")
        if host_str != self.expected_host:
            await reject(403, "Invalid Host header")
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))

        if path == "/auth" and method == "GET":
            await self.app(scope, receive, secured_send)
            return

        auth_vals = header_map.get(b"authorization", [])
        if auth_vals:
            if len(auth_vals) != 1:
                await reject(401, "Invalid Authorization header")
                return
            auth_raw = auth_vals[0].decode("latin-1").strip()
            parts = auth_raw.split(" ", 1)
            if (
                len(parts) != 2
                or parts[0].lower() != "bearer"
                or not self.auth_state.is_valid_bearer(parts[1])
            ):
                await reject(401, "Invalid Bearer token")
                return
            auth_mode: Literal["bearer", "cookie"] = "bearer"
        else:
            cookie_header = "; ".join(
                v.decode("latin-1") for v in header_map.get(b"cookie", [])
            )
            cookies = cookie_parser(cookie_header) if cookie_header else {}
            if not self.auth_state.is_valid_session(cookies.get(_COOKIE_NAME)):
                await reject(401, "Authentication required")
                return
            auth_mode = "cookie"

        if auth_mode == "cookie":
            origin_vals = header_map.get(b"origin", [])
            sfs_vals = header_map.get(b"sec-fetch-site", [])
            if len(origin_vals) > 1 or len(sfs_vals) > 1:
                await reject(403, "Invalid origin headers")
                return

            origin = origin_vals[0].decode("latin-1") if origin_vals else None
            sec_fetch_site = sfs_vals[0].decode("latin-1") if sfs_vals else None

            if method in _MUTATING_METHODS:
                if origin != self.expected_origin or sec_fetch_site != "same-origin":
                    await reject(403, "Cross-origin mutation rejected")
                    return
            elif path.rstrip("/") == "/api/stream":
                if sec_fetch_site != "same-origin":
                    await reject(403, "Cross-site SSE stream rejected")
                    return
                if origin is not None and origin != self.expected_origin:
                    await reject(403, "Cross-origin SSE stream rejected")
                    return

        if _has_path_traversal(scope, path):
            await reject(400, "Invalid path")
            return

        await self.app(scope, receive, secured_send)


def _has_path_traversal(scope: Scope, path: str) -> bool:
    raw_path_bytes = scope.get("raw_path")
    if isinstance(raw_path_bytes, (bytes, bytearray)):
        raw_path_only = bytes(raw_path_bytes).split(b"?", 1)[0].decode(
            "latin-1", errors="replace"
        )
    else:
        raw_path_only = path

    if "\x00" in path or "\x00" in raw_path_only:
        return True
    if "\\" in path or "\\" in raw_path_only:
        return True
    if _ENCODED_TRAVERSAL_RE.search(raw_path_only):
        return True
    if ".." in path.split("/"):
        return True
    decoded_segments = unquote(raw_path_only).replace("\\", "/").split("/")
    return ".." in decoded_segments


class _SafeStaticFiles(StaticFiles):
    """StaticFiles mount that returns 404 when `static/` does not exist yet."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (
            self.directory is None or not Path(self.directory).is_dir()
        ):
            response = PlainTextResponse("Static asset not found", status_code=404)
            await response(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class _ReadyNotifyingServer(uvicorn.Server):
    """Uvicorn server subclass invoking `on_ready(handle)` once sockets are listening."""

    def __init__(
        self,
        config: uvicorn.Config,
        *,
        handle: UiServerHandle,
        on_ready: Callable[[UiServerHandle], None] | None,
    ) -> None:
        super().__init__(config)
        self._handle = handle
        self._on_ready = on_ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self._on_ready is not None:
            self._on_ready(self._handle)

    def handle_exit(self, sig: int, frame: Any) -> None:
        self._handle.stop_event.set()
        super().handle_exit(sig, frame)


def _close_leaked_bind_socket(exc: BaseException) -> None:
    """Close any socket left open in `uvicorn.Config.bind_socket()` before `sys.exit`."""
    tb = exc.__traceback__
    while tb is not None:
        candidate = tb.tb_frame.f_locals.get("sock")
        if isinstance(candidate, socket.socket):
            try:
                candidate.close()
            except OSError:
                pass
        tb = tb.tb_next


_STATE_QUERY_ERRORS = (
    QueryError,
    FileNotFoundError,
    KeyError,
    ValueError,
    tomllib.TOMLDecodeError,
    sqlite3.Error,
    OSError,
)
_TEXT_QUERY_ERRORS = (
    QueryError,
    FileNotFoundError,
    KeyError,
    ValueError,
    tomllib.TOMLDecodeError,
    sqlite3.Error,
    OSError,
)
_SSE_POLL_ERRORS = (
    QueryError,
    UiServerError,
    FileNotFoundError,
    KeyError,
    ValueError,
    tomllib.TOMLDecodeError,
    sqlite3.Error,
    OSError,
)


def _error_status_for_exception(exc: Exception) -> int:
    """Map domain, validation, lease, containment, and I/O errors to HTTP statuses."""
    if isinstance(exc, LeaseError) or isinstance(exc.__cause__, LeaseError):
        return 409
    if isinstance(exc, (ForbiddenPathError, SymlinkEscapeError)) or isinstance(
        exc.__cause__, (ForbiddenPathError, SymlinkEscapeError)
    ):
        return 403
    if isinstance(
        exc,
        (RoomNotInitializedError, ArtifactNotFoundError, FileNotFoundError, KeyError),
    ):
        return 404
    if isinstance(
        exc,
        (
            ValidationError,
            InvalidQueryParamError,
            RepoScopeError,
            ValueError,
            tomllib.TOMLDecodeError,
            LookupError,
            LockError,
            OrchestrationError,
            BakeoffError,
            CleanlinessError,
            PhaseTransitionError,
        ),
    ):
        return 400
    if isinstance(exc, (sqlite3.Error, OSError)):
        return 500
    return 500


def _error_message_for_exception(exc: Exception) -> str:
    """Return user-facing error text, unwrapping single-arg string KeyError repr quotes."""
    if isinstance(exc, KeyError) and len(exc.args) == 1 and isinstance(exc.args[0], str):
        return exc.args[0]
    return str(exc)


async def _run_plain_text_query(action: Callable[[], dict[str, Any]]) -> Response:
    try:
        result = await anyio.to_thread.run_sync(action)
    except _TEXT_QUERY_ERRORS as exc:
        return PlainTextResponse(
            _error_message_for_exception(exc),
            status_code=_error_status_for_exception(exc),
        )
    return PlainTextResponse(
        result["content"], status_code=200, media_type="text/plain; charset=utf-8"
    )


def _redact_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_json_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_json_value(v) for k, v in value.items()}
    return value


def _redact_stream_line(raw_line: str, *, replay: bool = False) -> str:
    is_replay = bool(replay)
    try:
        parsed = json.loads(raw_line)
    except json.JSONDecodeError:
        return json.dumps(
            {
                "agent_name": "stream",
                "kind": "stdout",
                "text": redact_secrets(raw_line),
                "timestamp": "",
                "replay": is_replay,
            }
        )
    if isinstance(parsed, dict):
        out = _redact_json_value(parsed)
        raw_activity = out.get("activity")
        if isinstance(raw_activity, str):
            cleaned_activity = raw_activity.strip()
            if cleaned_activity:
                out["activity"] = cleaned_activity
            else:
                out.pop("activity", None)
        else:
            out.pop("activity", None)

        for key, limit in (("detail", 120), ("sub_activity", 32)):
            if key not in out:
                continue
            raw_val = out[key]
            if not isinstance(raw_val, str):
                out.pop(key, None)
                continue
            cleaned = redact_secrets(raw_val.strip()).strip()
            if cleaned:
                out[key] = cleaned[:limit]
            else:
                out.pop(key, None)

        out["replay"] = is_replay
        return json.dumps(out)
    return json.dumps(
        {
            "agent_name": "stream",
            "kind": "stdout",
            "text": redact_secrets(str(parsed)),
            "timestamp": "",
            "replay": is_replay,
        }
    )


def _is_valid_streams_dir(streams_dir: Path, staging_root: Path | None) -> bool:
    """Return True if `streams_dir` is a real directory strictly inside `staging_root`."""
    try:
        if is_link_or_junction(streams_dir):
            return False
        if staging_root is not None:
            if is_link_or_junction(staging_root):
                return False
            real_staging = Path(os.path.normcase(os.path.realpath(staging_root)))
            real_streams = Path(os.path.normcase(os.path.realpath(streams_dir)))
            if real_streams == real_staging or not real_streams.is_relative_to(real_staging):
                return False
        return streams_dir.is_dir()
    except OSError:
        return False


def _read_new_stream_lines(
    streams_dir: Path,
    offsets: dict[Path, int],
    partials: dict[Path, bytes],
    flush_partials: bool,
    *,
    replay: bool = False,
    staging_root: Path | None = None,
) -> list[str]:
    """Read newly appended NDJSON stream lines from `streams_dir`, applying redaction."""
    if not _is_valid_streams_dir(streams_dir, staging_root):
        offsets.clear()
        partials.clear()
        return []

    try:
        real_streams_dir = Path(os.path.normcase(os.path.realpath(streams_dir)))
        entries = list(streams_dir.glob("*.ndjson"))
    except OSError:
        offsets.clear()
        partials.clear()
        return []

    dated_files: list[tuple[float, str, Path]] = []
    for entry in entries:
        try:
            if is_link_or_junction(entry):
                continue
            if not entry.is_file():
                continue
            real_entry = Path(os.path.normcase(os.path.realpath(entry)))
            if not real_entry.is_relative_to(real_streams_dir):
                continue
            st = entry.stat()
        except OSError:
            continue
        dated_files.append((st.st_mtime, entry.name, entry))

    dated_files.sort(key=lambda item: (item[0], item[1]))
    files = [item[2] for item in dated_files]

    active_set = set(files)
    for stale in list(offsets):
        if stale not in active_set:
            offsets.pop(stale, None)
            partials.pop(stale, None)

    emitted: list[str] = []
    for file_path in files:
        try:
            size = file_path.stat().st_size
        except OSError:
            continue

        offset = offsets.get(file_path, 0)
        if size < offset:
            offset = 0
            partials[file_path] = b""

        if size > offset:
            try:
                with file_path.open("rb") as handle:
                    handle.seek(offset)
                    chunk = handle.read(size - offset)
            except OSError:
                continue
            offsets[file_path] = offset + len(chunk)
            buf = partials.get(file_path, b"") + chunk
            if b"\n" in buf:
                head, tail = buf.rsplit(b"\n", 1)
                partials[file_path] = tail
                for raw_bytes in head.splitlines():
                    text = raw_bytes.decode("utf-8", errors="replace").strip()
                    if text:
                        emitted.append(_redact_stream_line(text, replay=replay))
            else:
                partials[file_path] = buf

        if flush_partials:
            trailing = partials.pop(file_path, b"").decode("utf-8", errors="replace").strip()
            if trailing:
                emitted.append(_redact_stream_line(trailing, replay=replay))

    return emitted


def _to_jsonable(value: Any) -> Any:
    """Recursively convert dataclasses and `Path` fields into JSON-safe values."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: _to_jsonable(getattr(value, f.name))
            for f in dataclasses.fields(value)
        }
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    return value


async def _parse_json_object(request: Request) -> dict[str, Any]:
    raw_body = await request.body()
    if not raw_body or not raw_body.strip():
        return {}
    try:
        parsed = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON body: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("JSON request body must be an object.")
    return parsed


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Field '{key}' must be a string or null.")
    return value


def _optional_bool(
    payload: dict[str, Any], key: str, *, default: bool = False
) -> bool:
    value = payload.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"Field '{key}' must be a boolean.")
    return value


def _parse_supersedes_field(payload: dict[str, Any]) -> str | None:
    value = payload.get("supersedes")
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Field 'supersedes' must not be a boolean.")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    raise ValueError("Field 'supersedes' must be a string, integer, or null.")


class _AgentUpdatePayload(BaseModel):
    """Strict request payload for updating per-agent settings via Web UI."""

    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool | None = None
    model: str | None = None
    effort: str | None = None

    @model_validator(mode="after")
    def _validate_fields_present(self) -> _AgentUpdatePayload:
        if not self.model_fields_set:
            raise ValueError(
                "At least one of 'enabled', 'model', or 'effort' must be provided."
            )
        if "enabled" in self.model_fields_set and self.enabled is None:
            raise ValueError("Field 'enabled' must not be null.")
        return self


class _DiscoverModelsPayload(BaseModel):
    """Strict request payload for cached or live domain model discovery."""

    model_config = ConfigDict(extra="forbid", strict=True)

    refresh: bool = False
    cache_only: bool = False

    @model_validator(mode="after")
    def _validate_mode(self) -> _DiscoverModelsPayload:
        if self.refresh and self.cache_only:
            raise ValueError("Fields 'refresh' and 'cache_only' cannot both be true.")
        return self


def _error_response_for_exception(exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"error": _error_message_for_exception(exc)},
        status_code=_error_status_for_exception(exc),
    )


async def _run_post_action(
    request: Request,
    action: Callable[[dict[str, Any]], Any],
) -> Response:
    try:
        payload = await _parse_json_object(request)
        result = await anyio.to_thread.run_sync(action, payload)
        return JSONResponse(_to_jsonable(result), status_code=200)
    except _POST_ERRORS as exc:
        return _error_response_for_exception(exc)


def _resolve_static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def create_ui_app(
    repo_root: Path,
    *,
    bound_port: int,
    launch_token: str | None = None,
    bearer_token: str | None = None,
) -> tuple[Starlette, str, str]:
    """Create the authenticated loopback Starlette ASGI app and its launch/bearer tokens."""
    if isinstance(bound_port, bool) or not isinstance(bound_port, int) or not (1 <= bound_port <= 65535):
        raise UiServerError(f"Invalid bound_port: {bound_port!r}")

    resolved_repo = Path(repo_root)
    resolved_launch = secrets.token_urlsafe(32) if launch_token is None else launch_token
    resolved_bearer = secrets.token_urlsafe(32) if bearer_token is None else bearer_token
    if not resolved_launch or not resolved_bearer:
        raise UiServerError("Launch and bearer tokens must be non-empty.")

    auth_state = _AuthState(resolved_launch, resolved_bearer)
    stop_event = threading.Event()
    static_dir = _resolve_static_dir()
    discovery_lock = anyio.Lock()
    cached_discovery: tuple[settings.DiscoveryFingerprint, dict[str, Any], float] | None = None

    def _current_discovery_fingerprint() -> settings.DiscoveryFingerprint:
        _, _, _, _, cfg = queries.prepare_domain_config(resolved_repo)
        return settings.compute_discovery_fingerprint(cfg)

    async def auth_endpoint(request: Request) -> Response:
        token = request.query_params.get("token")
        session_token = auth_state.consume_launch_token(token)
        if session_token is None:
            return JSONResponse(
                {"error": "Invalid or already consumed launch token"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        response = RedirectResponse(
            url="/",
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )
        response.raw_headers.append(
            (
                b"set-cookie",
                f"{_COOKIE_NAME}={session_token}; HttpOnly; SameSite=Strict; Path=/".encode(
                    "latin-1"
                ),
            )
        )
        return response

    async def index_endpoint(request: Request) -> Response:
        del request
        if not static_dir.is_dir():
            return PlainTextResponse("Static UI not found", status_code=404)
        real_static = Path(os.path.realpath(static_dir))
        index_path = static_dir / "index.html"
        real_index = Path(os.path.realpath(index_path))
        if not real_index.is_relative_to(real_static):
            return PlainTextResponse("Forbidden", status_code=403)
        if not real_index.is_file():
            return PlainTextResponse("Static UI not found", status_code=404)
        return FileResponse(real_index, media_type="text/html; charset=utf-8")

    async def state_endpoint(request: Request) -> Response:
        del request
        try:
            state = await anyio.to_thread.run_sync(
                queries.collect_room_state, resolved_repo
            )
        except _STATE_QUERY_ERRORS as exc:
            return _error_response_for_exception(exc)
        return JSONResponse(state, status_code=200, headers={"Cache-Control": "no-store"})

    async def artifact_endpoint(request: Request) -> Response:
        raw_round = str(request.path_params.get("round_no", ""))
        raw_agent = str(request.path_params.get("agent_name", ""))
        if not (raw_round.isascii() and raw_round.isdigit()):
            return PlainTextResponse("Invalid round_no", status_code=400)
        round_no = int(raw_round)
        if round_no < 1 or str(round_no) != raw_round:
            return PlainTextResponse("round_no must be >= 1", status_code=400)

        return await _run_plain_text_query(
            lambda: queries.read_registered_artifact(
                resolved_repo, round_no, raw_agent, max_chars=None
            )
        )

    async def worktree_diff_endpoint(request: Request) -> Response:
        raw_wt_id = str(request.path_params.get("worktree_id", ""))
        if not (raw_wt_id.isascii() and raw_wt_id.isdigit()):
            return PlainTextResponse("Invalid worktree_id", status_code=400)
        wt_id = int(raw_wt_id)
        if wt_id < 1:
            return PlainTextResponse("Invalid worktree_id", status_code=400)

        return await _run_plain_text_query(
            lambda: queries.read_worktree_diff(
                resolved_repo, wt_id, max_chars=None
            )
        )

    async def stream_endpoint(request: Request) -> Response:
        once_param = request.query_params.get("once", "").strip().lower()
        once_mode = once_param in ("1", "true", "yes")

        async def event_generator():
            try:
                state = await anyio.to_thread.run_sync(
                    queries.collect_room_state, resolved_repo
                )
                last_snapshot_json = json.dumps(state)
                yield f"event: snapshot\ndata: {last_snapshot_json}\n\n"
                staging_root = await anyio.to_thread.run_sync(
                    get_staging_root, resolved_repo
                )
            except _SSE_POLL_ERRORS as exc:
                yield f"event: error\ndata: {json.dumps({'error': _error_message_for_exception(exc)})}\n\n"
                return

            offsets: dict[Path, int] = {}
            partials: dict[Path, bytes] = {}
            streams_dir = staging_root / "streams"

            try:
                initial_lines = await anyio.to_thread.run_sync(
                    functools.partial(
                        _read_new_stream_lines,
                        streams_dir,
                        offsets,
                        partials,
                        once_mode,
                        replay=True,
                        staging_root=staging_root,
                    )
                )
            except _SSE_POLL_ERRORS as exc:
                yield f"event: error\ndata: {json.dumps({'error': _error_message_for_exception(exc)})}\n\n"
                return
            for payload_json in initial_lines:
                yield f"event: stream\ndata: {payload_json}\n\n"

            if once_mode:
                return

            last_emit = time.monotonic()
            last_state_check = last_emit

            while not stop_event.is_set():
                if await request.is_disconnected():
                    break

                for _ in range(_STREAM_POLL_STEPS):
                    if stop_event.is_set():
                        return
                    await anyio.sleep(_STREAM_POLL_STEP_SEC)
                    if stop_event.is_set() or await request.is_disconnected():
                        return

                emitted = False
                try:
                    new_lines = await anyio.to_thread.run_sync(
                        functools.partial(
                            _read_new_stream_lines,
                            streams_dir,
                            offsets,
                            partials,
                            False,
                            replay=False,
                            staging_root=staging_root,
                        )
                    )
                except _SSE_POLL_ERRORS:
                    pass
                else:
                    for payload_json in new_lines:
                        yield f"event: stream\ndata: {payload_json}\n\n"
                        emitted = True
                        last_emit = time.monotonic()

                now = time.monotonic()
                if now - last_state_check >= _STATE_POLL_INTERVAL_SEC:
                    last_state_check = now
                    try:
                        state = await anyio.to_thread.run_sync(
                            queries.collect_room_state, resolved_repo
                        )
                        snapshot_json = json.dumps(state)
                        if snapshot_json != last_snapshot_json:
                            last_snapshot_json = snapshot_json
                            yield f"event: snapshot\ndata: {snapshot_json}\n\n"
                            emitted = True
                            last_emit = time.monotonic()
                    except _SSE_POLL_ERRORS:
                        pass

                if not emitted and (now - last_emit) >= _HEARTBEAT_INTERVAL_SEC:
                    yield "event: heartbeat\ndata: {}\n\n"
                    last_emit = time.monotonic()

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    async def lock_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            title = _optional_str(payload, "title")
            body = _optional_str(payload, "body")
            supersedes = _parse_supersedes_field(payload)
            return run_lock(
                resolved_repo,
                title=title,
                body=body,
                supersedes=supersedes,
                edit=False,
            )

        return await _run_post_action(request, _exec)

    async def council_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            task = _optional_str(payload, "task")
            allow_partial = _optional_bool(payload, "allow_partial", default=False)
            return run_council(resolved_repo, task=task, allow_partial=allow_partial)

        return await _run_post_action(request, _exec)

    async def critique_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            fresh = _optional_bool(payload, "fresh", default=False)
            allow_partial = _optional_bool(payload, "allow_partial", default=False)
            return run_critique(resolved_repo, fresh=fresh, allow_partial=allow_partial)

        return await _run_post_action(request, _exec)

    async def retry_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            force = _optional_bool(payload, "force", default=False)
            return run_retry(resolved_repo, force=force)

        return await _run_post_action(request, _exec)

    async def bakeoff_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            spec = _optional_str(payload, "spec")
            allow_dirty = _optional_bool(payload, "allow_dirty", default=False)
            return run_bakeoff(resolved_repo, spec=spec, allow_dirty=allow_dirty)

        return await _run_post_action(request, _exec)

    async def clean_endpoint(request: Request) -> Response:
        def _exec(payload: dict[str, Any]) -> Any:
            clean_all = _optional_bool(payload, "all", default=False)
            return run_clean(resolved_repo, clean_all=clean_all)

        return await _run_post_action(request, _exec)

    async def update_agent_endpoint(request: Request) -> Response:
        agent_name = str(request.path_params.get("agent_name", ""))

        def _exec(payload: dict[str, Any]) -> Any:
            if not agent_name or AGENT_NAME_RE.fullmatch(agent_name) is None:
                raise ValueError(
                    "Path parameter 'agent_name' must match ^[A-Za-z0-9_-]+$."
                )
            parsed = _AgentUpdatePayload.model_validate(payload)
            kwargs: dict[str, Any] = {}
            if "enabled" in parsed.model_fields_set:
                kwargs["enabled"] = parsed.enabled
            if "model" in parsed.model_fields_set:
                kwargs["model"] = parsed.model
            if "effort" in parsed.model_fields_set:
                kwargs["effort"] = parsed.effort
            return settings.update_agent_settings(
                resolved_repo,
                agent_name,
                **kwargs,
            )

        return await _run_post_action(request, _exec)

    def _promote_disk_cache(
        fp_disk: settings.DiscoveryFingerprint,
        disk_payload: dict[str, Any],
        rem_ttl: float | None,
        *,
        only_if_stale_or_absent: bool,
    ) -> None:
        nonlocal cached_discovery
        if rem_ttl is None or rem_ttl <= 0:
            return
        now_mono = time.monotonic()
        if only_if_stale_or_absent:
            latest = cached_discovery
            if latest is not None and now_mono < latest[2]:
                return
        ttl = min(float(settings._MODEL_CACHE_TTL_SEC), rem_ttl)
        cached_discovery = (fp_disk, disk_payload, now_mono + ttl)

    async def discover_models_endpoint(request: Request) -> Response:
        nonlocal cached_discovery
        try:
            raw_payload = await _parse_json_object(request)
            parsed = _DiscoverModelsPayload.model_validate(raw_payload)
            if parsed.cache_only:
                current_fp = await anyio.to_thread.run_sync(
                    _current_discovery_fingerprint
                )
                entry = cached_discovery
                if (
                    entry is not None
                    and entry[0] == current_fp
                    and time.monotonic() < entry[2]
                ):
                    return JSONResponse(
                        {**entry[1], "cached": True, "stale": False},
                        status_code=200,
                    )
                fp_disk, disk_payload, is_stale, rem_ttl = (
                    await anyio.to_thread.run_sync(
                        settings.read_cached_domain_models, resolved_repo
                    )
                )
                if disk_payload is None:
                    return JSONResponse(
                        {"cached": False, "discovered_at": None, "agents": None},
                        status_code=200,
                    )
                if not is_stale:
                    _promote_disk_cache(
                        fp_disk,
                        disk_payload,
                        rem_ttl,
                        only_if_stale_or_absent=True,
                    )
                return JSONResponse(
                    {**disk_payload, "cached": True, "stale": is_stale},
                    status_code=200,
                )

            async with discovery_lock:
                fp_before = await anyio.to_thread.run_sync(
                    _current_discovery_fingerprint
                )
                entry = cached_discovery
                if (
                    not parsed.refresh
                    and entry is not None
                    and entry[0] == fp_before
                    and time.monotonic() < entry[2]
                ):
                    return JSONResponse(
                        {**entry[1], "cached": True, "stale": False},
                        status_code=200,
                    )
                if not parsed.refresh:
                    fp_disk, disk_payload, is_stale, rem_ttl = (
                        await anyio.to_thread.run_sync(
                            settings.read_cached_domain_models, resolved_repo
                        )
                    )
                    if disk_payload is not None and not is_stale:
                        if fp_disk == fp_before:
                            _promote_disk_cache(
                                fp_disk,
                                disk_payload,
                                rem_ttl,
                                only_if_stale_or_absent=False,
                            )
                        return JSONResponse(
                            {**disk_payload, "cached": True, "stale": False},
                            status_code=200,
                        )
                fp_probed, fresh_payload = await settings.discover_domain_models(
                    resolved_repo
                )
                fp_after = await anyio.to_thread.run_sync(
                    _current_discovery_fingerprint
                )
                if fp_probed == fp_after:
                    cached_discovery = (
                        fp_probed,
                        fresh_payload,
                        time.monotonic() + float(settings._MODEL_CACHE_TTL_SEC),
                    )
                return JSONResponse(
                    {**fresh_payload, "cached": False, "stale": False},
                    status_code=200,
                )
        except _POST_ERRORS as exc:
            return _error_response_for_exception(exc)

    async def favicon_endpoint(request: Request) -> Response:
        del request
        return Response(status_code=204)

    routes = [
        Route("/auth", auth_endpoint, methods=["GET"]),
        Route("/favicon.ico", favicon_endpoint, methods=["GET"]),
        Route("/", index_endpoint, methods=["GET"]),
        Route("/api/state", state_endpoint, methods=["GET"]),
        Route(
            "/api/artifacts/{round_no}/{agent_name:path}",
            artifact_endpoint,
            methods=["GET"],
        ),
        Route(
            "/api/worktrees/{worktree_id}/diff",
            worktree_diff_endpoint,
            methods=["GET"],
        ),
        Route("/api/stream", stream_endpoint, methods=["GET"]),
        Route("/api/lock", lock_endpoint, methods=["POST"]),
        Route("/api/council", council_endpoint, methods=["POST"]),
        Route("/api/critique", critique_endpoint, methods=["POST"]),
        Route("/api/retry", retry_endpoint, methods=["POST"]),
        Route("/api/bakeoff", bakeoff_endpoint, methods=["POST"]),
        Route("/api/clean", clean_endpoint, methods=["POST"]),
        Route("/api/agents/{agent_name}", update_agent_endpoint, methods=["POST"]),
        Route("/api/models/discover", discover_models_endpoint, methods=["POST"]),
        Mount(
            "/static",
            app=_SafeStaticFiles(
                directory=static_dir,
                check_dir=False,
                follow_symlink=False,
            ),
            name="static",
        ),
    ]

    app = Starlette(
        routes=routes,
        middleware=[
            Middleware(
                _SecurityMiddleware,
                bound_port=bound_port,
                auth_state=auth_state,
            )
        ],
    )
    app.state.stop_event = stop_event
    return app, resolved_launch, resolved_bearer


def serve_ui(
    repo_root: Path,
    *,
    port: int | None = None,
    on_ready: Callable[[UiServerHandle], None] | None = None,
) -> None:
    """Validate room state, bind `127.0.0.1`, and serve the authenticated UI."""
    resolved_repo = Path(repo_root)
    rika_dir = resolved_repo / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise UiServerError(
            "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    try:
        cfg = load_config(rika_dir)
    except (FileNotFoundError, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise UiServerError(f"Failed to load .rika/config.toml: {exc}") from exc

    if cfg.ui.host != "127.0.0.1":
        raise UiServerError(
            f"ui.host must be '127.0.0.1', got {cfg.ui.host!r}"
        )

    target_port = cfg.ui.port if port is None else port
    if (
        isinstance(target_port, bool)
        or not isinstance(target_port, int)
        or not (0 <= target_port <= 65535)
    ):
        raise UiServerError(f"Invalid UI port: {target_port!r}")

    db = Database(db_path)
    try:
        db.reconcile_startup_recovery(reap_process_tree)
        db.get_room()
    except (sqlite3.Error, KeyError) as exc:
        raise UiServerError(f"Failed to prepare Rika domain state: {exc}") from exc

    probe_cfg = uvicorn.Config(
        lambda scope, receive, send: None,
        host="127.0.0.1",
        port=target_port,
        log_level="warning",
        access_log=False,
        proxy_headers=False,
    )
    try:
        sock = probe_cfg.bind_socket()
    except (OSError, SystemExit) as exc:
        _close_leaked_bind_socket(exc)
        raise UiServerError(f"Failed to bind 127.0.0.1:{target_port}: {exc}") from exc

    try:
        sock.set_inheritable(False)
        bound_port = int(sock.getsockname()[1])
        app, launch_token, bearer_token = create_ui_app(
            resolved_repo,
            bound_port=bound_port,
        )
        login_url = f"http://127.0.0.1:{bound_port}/auth?token={launch_token}"
        handle = UiServerHandle(
            host="127.0.0.1",
            port=bound_port,
            launch_token=launch_token,
            bearer_token=bearer_token,
            login_url=login_url,
            app=app,
            server=None,
            stop_event=app.state.stop_event,
        )
        server_cfg = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=bound_port,
            log_level="warning",
            access_log=False,
            proxy_headers=False,
            timeout_graceful_shutdown=2,
        )
        server = _ReadyNotifyingServer(
            server_cfg,
            handle=handle,
            on_ready=on_ready,
        )
        handle.server = server
        try:
            server.run(sockets=[sock])
        except (OSError, SystemExit) as exc:
            raise UiServerError(f"UI server failed: {exc}") from exc
    finally:
        try:
            sock.close()
        except OSError:
            pass
