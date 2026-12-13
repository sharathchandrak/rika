"""Authenticated 127.0.0.1 Starlette + SSE server for Rika."""

from __future__ import annotations

import dataclasses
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

from rika.bakeoff import BakeoffError, run_bakeoff, run_clean
from rika.blackboard import collect_round_manifest_entries, get_staging_root, redact_secrets
from rika.cleanliness import CleanlinessError
from rika.config import RikaConfig, load_config
from rika.db import Database, LeaseError, PhaseTransitionError
from rika.lock import LockError, run_lock
from rika.orchestrator import OrchestrationError, run_council, run_critique, run_retry
from rika.proc import reap_process_tree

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

_ARTIFACT_FILE_RE = re.compile(r"^r(\d+)_([A-Za-z0-9_-]+)\.md$")
_AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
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
    ValueError,
    LookupError,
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


def _load_optional_config(rika_dir: Path) -> RikaConfig:
    config_path = rika_dir / "config.toml"
    if config_path.is_file():
        return load_config(rika_dir)
    return RikaConfig()


def _read_optional_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _is_registered_artifact(repo_root: Path, round_no: int, agent_name: str) -> bool:
    if not agent_name or agent_name == "rika":
        return False
    rika_dir = repo_root / ".rika"
    db = Database(rika_dir / "state.sqlite")
    if db.get_round(round_no) is None:
        return False
    cfg = _load_optional_config(rika_dir)
    return agent_name in cfg.agents or db.has_round_agent(round_no, agent_name)


def _collect_room_state(repo_root: Path) -> dict[str, Any]:
    """Assemble the full room state JSON payload for `/api/state` and SSE snapshots."""
    rika_dir = repo_root / ".rika"
    db_path = rika_dir / "state.sqlite"
    if not db_path.is_file():
        raise UiServerError(
            "Rika room is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
        )

    cfg = _load_optional_config(rika_dir)
    db = Database(db_path)
    room = db.get_room()

    enabled_agents = [name for name, prof in cfg.agents.items() if prof.enabled]
    min_quorum = int(cfg.room.min_quorum)
    effective_quorum = min(min_quorum, len(enabled_agents)) if enabled_agents else 0

    brief_md = _read_optional_text(rika_dir / "BRIEF.md")
    decisions_md = _read_optional_text(rika_dir / "DECISIONS.md")
    manifest_md = _read_optional_text(rika_dir / "MANIFEST.md")

    decisions = db.list_decisions()
    rounds = db.list_rounds()
    events = db.list_events()

    health_rows = db.list_agent_health()
    health_by_name = {row["agent_name"]: row for row in health_rows}
    ordered_agents = list(cfg.agents.keys()) + [
        row["agent_name"]
        for row in health_rows
        if row["agent_name"] not in cfg.agents
    ]
    agents: list[dict[str, Any]] = []
    for name in ordered_agents:
        row = health_by_name.get(name)
        profile = cfg.agents.get(name)
        session = db.get_active_session(name)
        turns = int(session["turn_count"]) if session is not None else 0
        agents.append(
            {
                "name": name,
                "adapter": profile.adapter if profile is not None else name,
                "enabled": bool(profile.enabled) if profile is not None else False,
                "status": str(row["status"]) if row is not None else "READY",
                "turns": turns,
                "cooldown_until": row.get("cooldown_until") if row is not None else None,
                "last_error": row.get("last_error") if row is not None else None,
            }
        )

    artifacts_dir = rika_dir / "artifacts"
    real_artifacts_dir = Path(os.path.realpath(artifacts_dir))
    registered_rounds = {int(r["round_no"]) for r in rounds}
    round_event_authors = {
        (int(ev["round_no"]), str(ev["author"]))
        for ev in events
        if ev.get("round_no") is not None and str(ev.get("author") or "") != "rika"
    }
    artifacts: list[dict[str, Any]] = []
    if artifacts_dir.is_dir():
        for rel_entry in collect_round_manifest_entries(rika_dir, max_round=sys.maxsize):
            filename = Path(rel_entry).name
            match = _ARTIFACT_FILE_RE.fullmatch(filename)
            if match is None:
                continue
            round_no = int(match.group(1))
            agent_name = match.group(2)
            if round_no < 1 or round_no not in registered_rounds:
                continue
            if agent_name == "rika" or (
                agent_name not in cfg.agents
                and (round_no, agent_name) not in round_event_authors
            ):
                continue
            candidate = artifacts_dir / filename
            real_candidate = Path(os.path.realpath(candidate))
            if (
                not real_candidate.is_relative_to(real_artifacts_dir)
                or not real_candidate.is_file()
            ):
                continue
            artifacts.append(
                {
                    "round_no": round_no,
                    "agent_name": agent_name,
                    "path": rel_entry,
                }
            )

    worktrees: list[dict[str, Any]] = []
    for wt in db.list_worktrees():
        wt_dict = dict(wt)
        diff_path: str | None = None
        has_diff = False
        if wt_dict.get("status") != "CLEANED":
            run_id = str(wt_dict.get("run_id") or "")
            agent_name = str(wt_dict.get("agent_name") or "")
            if (
                run_id
                and agent_name
                and _SAFE_ID_RE.fullmatch(run_id)
                and _SAFE_ID_RE.fullmatch(agent_name)
                and ".." not in run_id
                and ".." not in agent_name
                and artifacts_dir.is_dir()
            ):
                diff_filename = f"bakeoff_{run_id}_{agent_name}.diff"
                diff_abs = artifacts_dir / diff_filename
                real_diff = Path(os.path.realpath(diff_abs))
                if (
                    real_diff.is_relative_to(real_artifacts_dir)
                    and real_diff.is_file()
                ):
                    diff_path = f".rika/artifacts/{diff_filename}"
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
        "brief_md": brief_md,
        "decisions_md": decisions_md,
        "manifest_md": manifest_md,
        "decisions": decisions,
        "agents": agents,
        "rounds": rounds,
        "events": events,
        "artifacts": artifacts,
        "worktrees": worktrees,
    }


def _redact_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_json_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_json_value(v) for k, v in value.items()}
    return value


def _redact_stream_line(raw_line: str) -> str:
    try:
        parsed = json.loads(raw_line)
    except json.JSONDecodeError:
        return json.dumps(
            {
                "agent_name": "stream",
                "kind": "stdout",
                "text": redact_secrets(raw_line),
                "timestamp": "",
            }
        )
    if isinstance(parsed, dict):
        return json.dumps(_redact_json_value(parsed))
    return json.dumps(
        {
            "agent_name": "stream",
            "kind": "stdout",
            "text": redact_secrets(str(parsed)),
            "timestamp": "",
        }
    )


def _read_new_stream_lines(
    streams_dir: Path,
    offsets: dict[Path, int],
    partials: dict[Path, bytes],
    flush_partials: bool,
) -> list[str]:
    """Read newly appended NDJSON stream lines from `streams_dir`, applying redaction."""
    if not streams_dir.is_dir():
        offsets.clear()
        partials.clear()
        return []

    real_streams_dir = Path(os.path.realpath(streams_dir))
    files: list[Path] = []
    for entry in sorted(streams_dir.glob("*.ndjson")):
        if entry.is_symlink() or not entry.is_file():
            continue
        real_entry = Path(os.path.realpath(entry))
        if real_entry.is_relative_to(real_streams_dir):
            files.append(entry)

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
                        emitted.append(_redact_stream_line(text))
            else:
                partials[file_path] = buf

        if flush_partials:
            trailing = partials.pop(file_path, b"").decode("utf-8", errors="replace").strip()
            if trailing:
                emitted.append(_redact_stream_line(trailing))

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


def _error_response_for_exception(exc: Exception) -> JSONResponse:
    status_code = (
        409
        if isinstance(exc, LeaseError) or isinstance(exc.__cause__, LeaseError)
        else 400
    )
    return JSONResponse({"error": str(exc)}, status_code=status_code)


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
            state = await anyio.to_thread.run_sync(_collect_room_state, resolved_repo)
        except (UiServerError, FileNotFoundError, KeyError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except (ValueError, tomllib.TOMLDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except sqlite3.Error as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse(state, status_code=200, headers={"Cache-Control": "no-store"})

    async def artifact_endpoint(request: Request) -> Response:
        raw_round = str(request.path_params.get("round_no", ""))
        raw_agent = str(request.path_params.get("agent_name", ""))
        if not (raw_round.isascii() and raw_round.isdigit()):
            return PlainTextResponse("Invalid round_no", status_code=400)
        round_no = int(raw_round)
        if round_no < 1 or str(round_no) != raw_round:
            return PlainTextResponse("round_no must be >= 1", status_code=400)
        if not _AGENT_NAME_RE.fullmatch(raw_agent):
            return PlainTextResponse("Invalid agent_name", status_code=400)

        filename = f"r{round_no}_{raw_agent}.md"
        if _ARTIFACT_FILE_RE.fullmatch(filename) is None:
            return PlainTextResponse("Invalid artifact identifier", status_code=400)

        db_path = resolved_repo / ".rika" / "state.sqlite"
        if not db_path.is_file():
            return PlainTextResponse("Room not initialized", status_code=404)

        try:
            registered = await anyio.to_thread.run_sync(
                _is_registered_artifact, resolved_repo, round_no, raw_agent
            )
        except (ValueError, tomllib.TOMLDecodeError) as exc:
            return PlainTextResponse(f"Invalid configuration: {exc}", status_code=400)
        except (sqlite3.Error, OSError) as exc:
            return PlainTextResponse(f"Database error: {exc}", status_code=500)
        if not registered:
            return PlainTextResponse("Artifact not found", status_code=404)

        artifacts_dir = resolved_repo / ".rika" / "artifacts"
        if not artifacts_dir.is_dir():
            return PlainTextResponse("Artifact not found", status_code=404)

        real_artifacts = Path(os.path.realpath(artifacts_dir))
        candidate = artifacts_dir / filename
        real_candidate = Path(os.path.realpath(candidate))
        if not real_candidate.is_relative_to(real_artifacts):
            return PlainTextResponse("Forbidden artifact path", status_code=403)
        if not real_candidate.is_file():
            return PlainTextResponse("Artifact not found", status_code=404)

        text = await anyio.to_thread.run_sync(
            lambda: redact_secrets(
                real_candidate.read_text(encoding="utf-8", errors="replace")
            )
        )
        return PlainTextResponse(
            text, status_code=200, media_type="text/plain; charset=utf-8"
        )

    async def worktree_diff_endpoint(request: Request) -> Response:
        raw_wt_id = str(request.path_params.get("worktree_id", ""))
        if not (raw_wt_id.isascii() and raw_wt_id.isdigit()):
            return PlainTextResponse("Invalid worktree_id", status_code=400)
        wt_id = int(raw_wt_id)
        if wt_id < 1:
            return PlainTextResponse("Invalid worktree_id", status_code=400)

        db_path = resolved_repo / ".rika" / "state.sqlite"
        if not db_path.is_file():
            return PlainTextResponse("Room not initialized", status_code=404)

        try:
            wt = await anyio.to_thread.run_sync(lambda: Database(db_path).get_worktree(wt_id))
        except sqlite3.Error as exc:
            return PlainTextResponse(f"Database error: {exc}", status_code=500)
        if wt is None or wt.get("status") == "CLEANED":
            return PlainTextResponse("Worktree diff not found", status_code=404)

        run_id = str(wt.get("run_id") or "")
        agent_name = str(wt.get("agent_name") or "")
        if (
            not run_id
            or not agent_name
            or not _SAFE_ID_RE.fullmatch(run_id)
            or not _SAFE_ID_RE.fullmatch(agent_name)
            or ".." in run_id
            or ".." in agent_name
        ):
            return PlainTextResponse("Invalid worktree diff path", status_code=403)

        artifacts_dir = resolved_repo / ".rika" / "artifacts"
        if not artifacts_dir.is_dir():
            return PlainTextResponse("Worktree diff not found", status_code=404)

        real_artifacts = Path(os.path.realpath(artifacts_dir))
        diff_candidate = artifacts_dir / f"bakeoff_{run_id}_{agent_name}.diff"
        real_diff = Path(os.path.realpath(diff_candidate))
        if not real_diff.is_relative_to(real_artifacts):
            return PlainTextResponse("Forbidden diff path", status_code=403)
        if not real_diff.is_file():
            return PlainTextResponse("Worktree diff not found", status_code=404)

        text = await anyio.to_thread.run_sync(
            lambda: redact_secrets(
                real_diff.read_text(encoding="utf-8", errors="replace")
            )
        )
        return PlainTextResponse(
            text, status_code=200, media_type="text/plain; charset=utf-8"
        )

    async def stream_endpoint(request: Request) -> Response:
        once_param = request.query_params.get("once", "").strip().lower()
        once_mode = once_param in ("1", "true", "yes")

        async def event_generator():
            try:
                state = await anyio.to_thread.run_sync(
                    _collect_room_state, resolved_repo
                )
                last_snapshot_json = json.dumps(state)
                yield f"event: snapshot\ndata: {last_snapshot_json}\n\n"
            except (UiServerError, FileNotFoundError, KeyError, ValueError, sqlite3.Error) as exc:
                yield f"event: error\ndata: {json.dumps({'error': str(exc)})}\n\n"
                return

            offsets: dict[Path, int] = {}
            partials: dict[Path, bytes] = {}
            streams_dir = get_staging_root(resolved_repo) / "streams"

            initial_lines = await anyio.to_thread.run_sync(
                _read_new_stream_lines, streams_dir, offsets, partials, once_mode
            )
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
                new_lines = await anyio.to_thread.run_sync(
                    _read_new_stream_lines, streams_dir, offsets, partials, False
                )
                for payload_json in new_lines:
                    yield f"event: stream\ndata: {payload_json}\n\n"
                    emitted = True
                    last_emit = time.monotonic()

                now = time.monotonic()
                if now - last_state_check >= _STATE_POLL_INTERVAL_SEC:
                    last_state_check = now
                    try:
                        state = await anyio.to_thread.run_sync(
                            _collect_room_state, resolved_repo
                        )
                        snapshot_json = json.dumps(state)
                        if snapshot_json != last_snapshot_json:
                            last_snapshot_json = snapshot_json
                            yield f"event: snapshot\ndata: {snapshot_json}\n\n"
                            emitted = True
                            last_emit = time.monotonic()
                    except (UiServerError, FileNotFoundError, KeyError, ValueError, sqlite3.Error):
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
            "Rika room is not initialized (missing .rika/state.sqlite). Run 'rika init' first."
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
        raise UiServerError(f"Failed to prepare Rika room state: {exc}") from exc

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
