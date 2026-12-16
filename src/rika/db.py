"""SQLite WAL state engine, room leases, health tracking, and crash recovery."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import psutil

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        phase TEXT NOT NULL CHECK (phase IN ('INIT', 'COUNCIL', 'CRITIQUE', 'LOCKED', 'BAKEOFF')),
        status TEXT NOT NULL CHECK (status IN ('IDLE', 'RUNNING', 'ERROR')),
        current_round INTEGER NOT NULL DEFAULT 0,
        decisions_rev INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS leases (
        room_id TEXT PRIMARY KEY REFERENCES rooms(id),
        lease_token TEXT NOT NULL,
        owner_pid INTEGER NOT NULL,
        owner_create_time REAL,
        command TEXT NOT NULL,
        acquired_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS active_processes (
        pid INTEGER PRIMARY KEY,
        pgid INTEGER,
        process_create_time REAL,
        executable TEXT NOT NULL,
        started_at TEXT NOT NULL,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        round_no INTEGER,
        agent_name TEXT NOT NULL,
        command TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_health (
        room_id TEXT NOT NULL REFERENCES rooms(id),
        agent_name TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('READY', 'RATE_LIMITED', 'ERROR')),
        cooldown_until TEXT,
        last_error TEXT,
        updated_at TEXT NOT NULL,
        reported_model TEXT,
        reported_for_model TEXT,
        reported_for_effort TEXT,
        PRIMARY KEY (room_id, agent_name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        agent_name TEXT NOT NULL,
        cli_session_id TEXT,
        last_seen_seq INTEGER NOT NULL DEFAULT 0,
        turn_count INTEGER NOT NULL DEFAULT 0,
        decisions_rev INTEGER NOT NULL DEFAULT 0,
        cwd TEXT NOT NULL,
        last_turn_status TEXT,
        last_turn_at TEXT,
        is_active INTEGER NOT NULL DEFAULT 1,
        archived_at TEXT,
        model TEXT,
        effort TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_sessions_active
        ON agent_sessions (room_id, agent_name)
        WHERE is_active = 1
    """,
    """
    CREATE TABLE IF NOT EXISTS rounds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        round_no INTEGER NOT NULL,
        attempt_no INTEGER NOT NULL DEFAULT 1,
        mode TEXT NOT NULL CHECK (mode IN ('COUNCIL', 'CRITIQUE')),
        status TEXT NOT NULL CHECK (status IN ('RUNNING', 'PARTIAL_OK', 'COMPLETED', 'QUORUM_NOT_MET', 'FAILED')),
        quorum_required INTEGER NOT NULL,
        succeeded_count INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        UNIQUE (room_id, round_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS round_deltas (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        round_no INTEGER NOT NULL,
        attempt_no INTEGER NOT NULL DEFAULT 1,
        delta_path TEXT NOT NULL,
        content_md TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (room_id, round_no, attempt_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        round_no INTEGER NOT NULL,
        author TEXT NOT NULL,
        type TEXT NOT NULL CHECK (type IN (
            'TURN_OK', 'TURN_RATE_LIMITED', 'TURN_TIMEOUT', 'TURN_ERROR',
            'COOLDOWN_SKIPPED', 'SCHEMA_WARNING', 'ROUND_COMPILED',
            'DECISION_LOCKED', 'BAKEOFF_CHECK'
        )),
        summary_md TEXT,
        artifact_path TEXT,
        exit_code INTEGER,
        duration_ms INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        supersedes_id INTEGER REFERENCES decisions(id),
        locked_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS worktrees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL REFERENCES rooms(id),
        run_id TEXT NOT NULL,
        agent_name TEXT NOT NULL,
        branch_name TEXT NOT NULL,
        path TEXT NOT NULL,
        base_commit TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'PASSED', 'FAILED', 'ERROR', 'CLEANED')),
        check_exit_code INTEGER,
        check_summary TEXT,
        created_at TEXT NOT NULL,
        cleaned_at TEXT
    )
    """,
)


class LeaseError(RuntimeError):
    """Raised when a room lease cannot be acquired, renewed, released, or verified."""


class PhaseTransitionError(ValueError):
    """Raised when a room phase transition is not permitted."""


ALLOWED_PHASE_TRANSITIONS: dict[str, frozenset[str]] = {
    "INIT": frozenset({"COUNCIL"}),
    "COUNCIL": frozenset({"CRITIQUE", "LOCKED"}),
    "CRITIQUE": frozenset({"CRITIQUE", "LOCKED"}),
    "LOCKED": frozenset({"LOCKED", "CRITIQUE", "BAKEOFF"}),
    "BAKEOFF": frozenset({"LOCKED", "BAKEOFF"}),
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return _utc_now()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return _normalize_utc(dt).strftime(UTC_FORMAT)


def _parse_utc(value: str) -> datetime:
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    return _normalize_utc(parsed)


def _get_process_create_time(pid: int) -> float | None:
    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return None


def _is_process_alive(pid: int, expected_create_time: float | None) -> bool:
    if pid <= 0 or not psutil.pid_exists(pid):
        return False
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if expected_create_time is None:
            return True
        actual_create_time = float(proc.create_time())
    except (psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
        return False
    except psutil.AccessDenied:
        return expected_create_time is None
    return abs(actual_create_time - expected_create_time) < 1.0


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _default_agent_health(agent_name: str, room_id: str) -> dict[str, Any]:
    return {
        "room_id": room_id,
        "agent_name": agent_name,
        "status": "READY",
        "cooldown_until": None,
        "last_error": None,
        "updated_at": None,
        "reported_model": None,
        "reported_for_model": None,
        "reported_for_effort": None,
    }


def _normalize_health_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    data.setdefault("reported_model", None)
    data.setdefault("reported_for_model", None)
    data.setdefault("reported_for_effort", None)
    return data


def _project_health_row(row: sqlite3.Row | dict[str, Any], now: datetime) -> dict[str, Any]:
    data = _normalize_health_row(row)
    if data["cooldown_until"] is not None and _parse_utc(str(data["cooldown_until"])) <= now:
        data["status"] = "READY"
        data["cooldown_until"] = None
        data["last_error"] = None
    return data


_AGENT_HEALTH_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("reported_model", "TEXT"),
    ("reported_for_model", "TEXT"),
    ("reported_for_effort", "TEXT"),
)
_AGENT_SESSIONS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("model", "TEXT"),
    ("effort", "TEXT"),
)


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str] | None:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    if not rows:
        return None
    return {
        str(row["name"] if isinstance(row, sqlite3.Row) else row[1])
        for row in rows
    }


def _ensure_schema_migrations(conn: sqlite3.Connection) -> bool:
    """Idempotently add Wave 5 columns; return True iff both tables exist with all columns."""
    all_present = True
    for table_name, columns in (
        ("agent_health", _AGENT_HEALTH_MIGRATIONS),
        ("agent_sessions", _AGENT_SESSIONS_MIGRATIONS),
    ):
        existing = _table_columns(conn, table_name)
        if existing is None:
            all_present = False
            continue
        for col_name, col_type in columns:
            if col_name not in existing:
                conn.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"
                )
                existing.add(col_name)
    return all_present


def _normalize_reported_model(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    from rika.blackboard import redact_secrets

    redacted = redact_secrets(stripped).strip()
    return redacted or None


def _has_provenance_mismatch(
    row: sqlite3.Row | None,
    norm_model: str,
    norm_effort: str,
) -> bool:
    if row is None:
        return False
    rep_model = row["reported_for_model"]
    rep_effort = row["reported_for_effort"]
    return (
        (rep_model is not None and str(rep_model).strip() != norm_model)
        or (rep_effort is not None and str(rep_effort).strip().lower() != norm_effort)
    )


def _sql_get_room(conn: sqlite3.Connection, room_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if row is None:
        raise KeyError(f"Room not found: {room_id}")
    return _row_to_dict(row)


def _sql_get_agent_health(
    conn: sqlite3.Connection,
    agent_name: str,
    room_id: str,
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM agent_health WHERE room_id = ? AND agent_name = ?",
        (room_id, agent_name),
    ).fetchone()


def _sql_list_agent_health(conn: sqlite3.Connection, room_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM agent_health WHERE room_id = ? ORDER BY agent_name ASC",
        (room_id,),
    ).fetchall()


def _sql_get_active_session(
    conn: sqlite3.Connection,
    agent_name: str,
    room_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM agent_sessions WHERE room_id = ? AND agent_name = ? AND is_active = 1",
        (room_id, agent_name),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_get_latest_round(conn: sqlite3.Connection, room_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM rounds WHERE room_id = ? ORDER BY round_no DESC LIMIT 1",
        (room_id,),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_get_round(
    conn: sqlite3.Connection,
    round_no: int,
    room_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM rounds WHERE room_id = ? AND round_no = ?",
        (room_id, round_no),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_list_rounds(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM rounds WHERE room_id = ? ORDER BY round_no ASC",
        (room_id,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _sql_get_round_delta(
    conn: sqlite3.Connection,
    round_no: int,
    room_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM round_deltas
        WHERE room_id = ? AND round_no = ?
        ORDER BY attempt_no DESC
        LIMIT 1
        """,
        (room_id, round_no),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_get_latest_round_delta(conn: sqlite3.Connection, room_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM round_deltas
        WHERE room_id = ?
        ORDER BY round_no DESC, attempt_no DESC
        LIMIT 1
        """,
        (room_id,),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_has_round_agent(
    conn: sqlite3.Connection,
    round_no: int,
    agent_name: str,
    room_id: str,
) -> bool:
    if round_no < 1 or not agent_name or agent_name == "rika":
        return False
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE room_id = ?
          AND round_no = ?
          AND round_no >= 1
          AND author = ?
          AND author != ''
          AND author != 'rika'
          AND type != 'BAKEOFF_CHECK'
        LIMIT 1
        """,
        (room_id, round_no, agent_name),
    ).fetchone()
    return row is not None


def _sql_list_round_agents(conn: sqlite3.Connection, room_id: str) -> set[tuple[int, str]]:
    rows = conn.execute(
        """
        SELECT DISTINCT round_no, author
        FROM events
        WHERE room_id = ?
          AND round_no >= 1
          AND author != ''
          AND author != 'rika'
          AND type != 'BAKEOFF_CHECK'
        """,
        (room_id,),
    ).fetchall()
    return {(int(row["round_no"]), str(row["author"])) for row in rows}


def _sql_list_decisions(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM decisions WHERE room_id = ? ORDER BY id ASC",
        (room_id,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _sql_count_decisions(conn: sqlite3.Connection, room_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM decisions WHERE room_id = ?",
        (room_id,),
    ).fetchone()
    return int(row["cnt"]) if row is not None else 0


def _sql_list_events(
    conn: sqlite3.Connection,
    limit: int,
    room_id: str,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    rows = conn.execute(
        """
        SELECT * FROM (
            SELECT * FROM events
            WHERE room_id = ?
            ORDER BY seq DESC
            LIMIT ?
        ) sub
        ORDER BY sub.seq ASC
        """,
        (room_id, limit),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _sql_list_worktrees(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM worktrees WHERE room_id = ? ORDER BY id ASC",
        (room_id,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _sql_get_worktree(
    conn: sqlite3.Connection,
    worktree_id: int,
    room_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM worktrees WHERE id = ? AND room_id = ?",
        (worktree_id, room_id),
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _sql_list_active_processes(conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT pid, process_create_time, agent_name, command, started_at
        FROM active_processes
        WHERE room_id = ?
        ORDER BY started_at DESC, pid DESC
        """,
        (room_id,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _sql_count_agent_total_turns(conn: sqlite3.Connection, room_id: str) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT author, COUNT(*) AS cnt
        FROM events
        WHERE room_id = ?
          AND author != 'rika'
          AND author != ''
          AND type = 'TURN_OK'
        GROUP BY author
        """,
        (room_id,),
    ).fetchall()
    return {str(row["author"]): int(row["cnt"]) for row in rows}


def _is_lease_row_live(row: sqlite3.Row, now: datetime) -> bool:
    is_unexpired = _parse_utc(row["expires_at"]) > now
    is_alive = _is_process_alive(int(row["owner_pid"]), row["owner_create_time"])
    return is_unexpired and is_alive


class _ReadQueryMixin:
    """Shared read query methods delegated to module-level SQL helpers."""

    def _read_connection(self) -> AbstractContextManager[sqlite3.Connection]:
        raise NotImplementedError

    def get_room(self, room_id: str = "default") -> dict[str, Any]:
        """Return the room row as a dict, raising `KeyError` if missing."""
        with self._read_connection() as conn:
            return _sql_get_room(conn, room_id)

    def get_active_session(
        self,
        agent_name: str,
        room_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return the active session for `agent_name`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_active_session(conn, agent_name, room_id)

    def get_latest_round(self, room_id: str = "default") -> dict[str, Any] | None:
        """Return the highest-numbered round for `room_id`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_latest_round(conn, room_id)

    def get_round(
        self,
        round_no: int,
        room_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return the round row for `(room_id, round_no)`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_round(conn, round_no, room_id)

    def list_rounds(self, room_id: str = "default") -> list[dict[str, Any]]:
        """List all rounds for `room_id` ordered by `round_no ASC`."""
        with self._read_connection() as conn:
            return _sql_list_rounds(conn, room_id)

    def get_round_delta(
        self,
        round_no: int,
        room_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return the latest `attempt_no` delta row for `round_no`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_round_delta(conn, round_no, room_id)

    def get_latest_round_delta(self, room_id: str = "default") -> dict[str, Any] | None:
        """Return the latest delta row across all rounds for `room_id`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_latest_round_delta(conn, room_id)

    def has_round_agent(
        self,
        round_no: int,
        agent_name: str,
        room_id: str = "default",
    ) -> bool:
        """Return True if `agent_name` (non-system) has a round event recorded for `round_no`."""
        if round_no < 1 or not agent_name or agent_name == "rika":
            return False
        with self._read_connection() as conn:
            return _sql_has_round_agent(conn, round_no, agent_name, room_id)

    def list_round_agents(self, room_id: str = "default") -> set[tuple[int, str]]:
        """Return all `(round_no, author)` pairs for non-system round events."""
        with self._read_connection() as conn:
            return _sql_list_round_agents(conn, room_id)

    def list_decisions(self, room_id: str = "default") -> list[dict[str, Any]]:
        """List all canonical decisions for `room_id` ordered by ID."""
        with self._read_connection() as conn:
            return _sql_list_decisions(conn, room_id)

    def count_decisions(self, room_id: str = "default") -> int:
        """Return total number of locked decisions for `room_id`."""
        with self._read_connection() as conn:
            return _sql_count_decisions(conn, room_id)

    def list_events(
        self,
        limit: int = 200,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """Return the latest `limit` events for `room_id` ordered by `seq ASC`."""
        if limit <= 0:
            return []
        with self._read_connection() as conn:
            return _sql_list_events(conn, limit, room_id)

    def list_worktrees(self, room_id: str = "default") -> list[dict[str, Any]]:
        """List all worktree records for `room_id` ordered by ID."""
        with self._read_connection() as conn:
            return _sql_list_worktrees(conn, room_id)

    def get_worktree(
        self,
        worktree_id: int,
        room_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return a worktree record by ID for `room_id`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_worktree(conn, worktree_id, room_id)

    def list_active_processes(self, room_id: str = "default") -> list[dict[str, Any]]:
        """List registered active processes for `room_id` ordered newest first."""
        with self._read_connection() as conn:
            return _sql_list_active_processes(conn, room_id)

    def count_agent_total_turns(self, room_id: str = "default") -> dict[str, int]:
        """Return cumulative ``TURN_OK`` counts keyed by agent author for ``room_id``."""
        with self._read_connection() as conn:
            return _sql_count_agent_total_turns(conn, room_id)

    def is_lease_active(
        self,
        room_id: str = "default",
        now_utc: datetime | None = None,
    ) -> bool:
        """Return whether `room_id` currently holds a live, unexpired lease."""
        now = _normalize_utc(now_utc)
        with self._read_connection() as conn:
            row = conn.execute(
                "SELECT owner_pid, owner_create_time, expires_at FROM leases WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            if row is None:
                return False
            return _is_lease_row_live(row, now)


class ReadOnlyDatabase(_ReadQueryMixin):
    """Strictly read-only SQLite query facade with snapshot and pure health projection."""

    def __init__(self, db_path: Path) -> None:
        """Initialize the read-only database wrapper for `db_path`."""
        self.db_path = Path(db_path)
        self._local = threading.local()

    @contextmanager
    def connect_read_only(self) -> Iterator[sqlite3.Connection]:
        """Open a `?mode=ro` SQLite connection without creating files or mutating WAL state."""
        if not self.db_path.is_file():
            raise FileNotFoundError(f"SQLite database not found: {self.db_path}")
        uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def snapshot(self) -> Iterator[ReadOnlyDatabase]:
        """Execute reads inside a single `BEGIN DEFERRED` / `ROLLBACK` snapshot."""
        if getattr(self._local, "conn", None) is not None:
            yield self
            return
        with self.connect_read_only() as conn:
            conn.execute("BEGIN DEFERRED")
            self._local.conn = conn
            try:
                yield self
            finally:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                finally:
                    self._local.conn = None

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, "conn", None)
        if active is not None:
            yield active
            return
        with self.connect_read_only() as conn:
            yield conn

    def get_agent_health(
        self,
        agent_name: str,
        now_utc: datetime | None = None,
        room_id: str = "default",
    ) -> dict[str, Any]:
        """Project an agent's health without issuing SQLite writes."""
        now = _normalize_utc(now_utc)
        with self._read_connection() as conn:
            row = _sql_get_agent_health(conn, agent_name, room_id)
        if row is None:
            return _default_agent_health(agent_name, room_id)
        return _project_health_row(row, now)

    def list_agent_health(
        self,
        now_utc: datetime | None = None,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """List all agent health rows, projecting expired cooldowns in memory."""
        now = _normalize_utc(now_utc)
        with self._read_connection() as conn:
            rows = _sql_list_agent_health(conn, room_id)
        return [_project_health_row(row, now) for row in rows]


class Database(_ReadQueryMixin):
    """SQLite WAL state engine for a Rika orchestration room."""

    def __init__(self, db_path: Path) -> None:
        """Initialize the database wrapper for `db_path`."""
        self.db_path = Path(db_path)
        self._schema_migrated = False
        self._migration_lock = threading.Lock()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a WAL-configured SQLite connection and close it on exit."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    def _read_connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return self.connect()

    @contextmanager
    def _write_tx(
        self,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> Iterator[sqlite3.Connection]:
        """Run a `BEGIN IMMEDIATE` write transaction with optional lease fencing."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            migrated_now = False
            try:
                if lease_token is not None:
                    self.assert_lease_held(conn, lease_token, room_id=room_id)
                with self._migration_lock:
                    if not self._schema_migrated:
                        migrated_now = _ensure_schema_migrations(conn)
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    conn.execute("COMMIT")
                if migrated_now:
                    with self._migration_lock:
                        self._schema_migrated = True

    def init_schema(self) -> None:
        """Create all tables and indexes idempotently."""
        migrated = False
        with self._write_tx() as conn:
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)
            migrated = _ensure_schema_migrations(conn)
        if migrated:
            with self._migration_lock:
                self._schema_migrated = True

    def ensure_default_room(self) -> None:
        """Insert the default room row if it does not already exist."""
        now_str = _format_utc(_utc_now())
        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO rooms (
                    id, name, phase, status, current_round, decisions_rev, created_at, updated_at
                ) VALUES ('default', 'default', 'INIT', 'IDLE', 0, 0, ?, ?)
                """,
                (now_str, now_str),
            )

    def assert_lease_held(
        self,
        conn: sqlite3.Connection,
        lease_token: str,
        room_id: str = "default",
    ) -> None:
        """Verify `lease_token` matches an active, unexpired lease for `room_id`."""
        row = conn.execute(
            "SELECT lease_token, expires_at FROM leases WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        if row is None:
            raise LeaseError(f"No active lease for room '{room_id}'")
        if row["lease_token"] != lease_token:
            raise LeaseError(f"Invalid or stale lease token for room '{room_id}'")
        if _parse_utc(row["expires_at"]) <= _utc_now():
            raise LeaseError(f"Lease expired for room '{room_id}'")

    def verify_lease_held(self, lease_token: str, room_id: str = "default") -> None:
        """Verify `lease_token` matches an active, unexpired lease via a read-only check."""
        with self.connect() as conn:
            self.assert_lease_held(conn, lease_token, room_id=room_id)

    @contextmanager
    def lease_session(
        self,
        command: str,
        owner_pid: int,
        owner_create_time: float | None,
        *,
        ttl_sec: int = 60,
        room_id: str = "default",
    ) -> Iterator[str]:
        """Acquire a room lease for a context block and release it cleanly on exit."""
        lease_token = self.acquire_lease(
            command=command,
            owner_pid=owner_pid,
            owner_create_time=owner_create_time,
            ttl_sec=ttl_sec,
            room_id=room_id,
        )
        try:
            yield lease_token
        finally:
            try:
                self.release_lease(lease_token, room_id=room_id)
            except LeaseError:
                pass

    def _is_lease_live(
        self,
        conn: sqlite3.Connection,
        room_id: str = "default",
        now: datetime | None = None,
    ) -> bool:
        """Return whether `room_id` currently has an unexpired lease with a live owner."""
        row = conn.execute(
            "SELECT owner_pid, owner_create_time, expires_at FROM leases WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        if row is None:
            return False
        return _is_lease_row_live(row, _normalize_utc(now))

    def acquire_lease(
        self,
        command: str,
        owner_pid: int,
        owner_create_time: float | None,
        ttl_sec: int = 60,
        room_id: str = "default",
    ) -> str:
        """Acquire the room mutex lease, reclaiming stale dead/expired leases."""
        now = _utc_now()
        now_str = _format_utc(now)
        expires_str = _format_utc(now + timedelta(seconds=ttl_sec))
        lease_token = uuid.uuid4().hex

        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT owner_pid, owner_create_time, command, expires_at FROM leases WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            if existing is not None and _is_lease_row_live(existing, now):
                raise LeaseError(
                    f"Room '{room_id}' is already leased by PID {existing['owner_pid']} "
                    f"({existing['command']}) until {existing['expires_at']}"
                )

            conn.execute(
                """
                INSERT OR REPLACE INTO leases (
                    room_id, lease_token, owner_pid, owner_create_time,
                    command, acquired_at, heartbeat_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_id,
                    lease_token,
                    owner_pid,
                    owner_create_time,
                    command,
                    now_str,
                    now_str,
                    expires_str,
                ),
            )
        return lease_token

    def renew_lease(
        self,
        lease_token: str,
        ttl_sec: int = 60,
        room_id: str = "default",
    ) -> None:
        """Extend the heartbeat and expiry of an active held lease."""
        now = _utc_now()
        now_str = _format_utc(now)
        expires_str = _format_utc(now + timedelta(seconds=ttl_sec))
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                "UPDATE leases SET heartbeat_at = ?, expires_at = ? WHERE room_id = ? AND lease_token = ?",
                (now_str, expires_str, room_id, lease_token),
            )

    def release_lease(self, lease_token: str, room_id: str = "default") -> None:
        """Release the room lease if owned by `lease_token`."""
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT lease_token FROM leases WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            if row is None or row["lease_token"] != lease_token:
                raise LeaseError(f"Lease token not held for room '{room_id}'")
            conn.execute(
                "DELETE FROM leases WHERE room_id = ? AND lease_token = ?",
                (room_id, lease_token),
            )

    def register_process(
        self,
        pid: int,
        pgid: int | None,
        create_time: float | None,
        executable: str,
        agent_name: str,
        command: str,
        round_no: int | None = None,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> None:
        """Record an active subprocess in `active_processes`."""
        started_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO active_processes (
                    pid, pgid, process_create_time, executable, started_at,
                    room_id, round_no, agent_name, command
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    pgid,
                    create_time,
                    executable,
                    started_at,
                    room_id,
                    round_no,
                    agent_name,
                    command,
                ),
            )

    def unregister_process(
        self,
        pid: int,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> None:
        """Remove a finished subprocess from `active_processes`."""
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                "DELETE FROM active_processes WHERE pid = ? AND room_id = ?",
                (pid, room_id),
            )

    def set_agent_health(
        self,
        agent_name: str,
        status: str,
        cooldown_until: str | None = None,
        last_error: str | None = None,
        lease_token: str | None = None,
        room_id: str = "default",
        *,
        reported_model: str | None = None,
        configured_model: str = "",
        configured_effort: str = "",
        clear_reported_model: bool = False,
        clear_on_provenance_mismatch: bool = False,
    ) -> None:
        """Upsert an agent's health, cooldown state, and provenance-checked reported model."""
        updated_at = _format_utc(_utc_now())
        norm_reported = _normalize_reported_model(reported_model)
        norm_model = configured_model.strip()
        norm_effort = configured_effort.strip().lower()

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            should_clear = clear_reported_model
            if not should_clear and norm_reported is None and clear_on_provenance_mismatch:
                existing = conn.execute(
                    """
                    SELECT reported_for_model, reported_for_effort
                    FROM agent_health
                    WHERE room_id = ? AND agent_name = ?
                    """,
                    (room_id, agent_name),
                ).fetchone()
                should_clear = _has_provenance_mismatch(existing, norm_model, norm_effort)

            if should_clear:
                conn.execute(
                    """
                    INSERT INTO agent_health (
                        room_id, agent_name, status, cooldown_until, last_error, updated_at,
                        reported_model, reported_for_model, reported_for_effort
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL)
                    ON CONFLICT(room_id, agent_name) DO UPDATE SET
                        status = excluded.status,
                        cooldown_until = excluded.cooldown_until,
                        last_error = excluded.last_error,
                        updated_at = excluded.updated_at,
                        reported_model = NULL,
                        reported_for_model = NULL,
                        reported_for_effort = NULL
                    """,
                    (room_id, agent_name, status, cooldown_until, last_error, updated_at),
                )
            elif norm_reported is not None:
                conn.execute(
                    """
                    INSERT INTO agent_health (
                        room_id, agent_name, status, cooldown_until, last_error, updated_at,
                        reported_model, reported_for_model, reported_for_effort
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(room_id, agent_name) DO UPDATE SET
                        status = excluded.status,
                        cooldown_until = excluded.cooldown_until,
                        last_error = excluded.last_error,
                        updated_at = excluded.updated_at,
                        reported_model = excluded.reported_model,
                        reported_for_model = excluded.reported_for_model,
                        reported_for_effort = excluded.reported_for_effort
                    """,
                    (
                        room_id,
                        agent_name,
                        status,
                        cooldown_until,
                        last_error,
                        updated_at,
                        norm_reported,
                        norm_model,
                        norm_effort,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO agent_health (
                        room_id, agent_name, status, cooldown_until, last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(room_id, agent_name) DO UPDATE SET
                        status = excluded.status,
                        cooldown_until = excluded.cooldown_until,
                        last_error = excluded.last_error,
                        updated_at = excluded.updated_at
                    """,
                    (room_id, agent_name, status, cooldown_until, last_error, updated_at),
                )

    def reconcile_agent_config_drift(
        self,
        agent_name: str,
        *,
        configured_model: str,
        configured_effort: str,
        lease_token: str,
        room_id: str = "default",
    ) -> bool:
        """Archive mismatched active session and clear stale health provenance under lease."""
        norm_model = configured_model.strip()
        norm_effort = configured_effort.strip().lower()
        session_archived = False

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            sess = conn.execute(
                """
                SELECT id, model, effort
                FROM agent_sessions
                WHERE room_id = ? AND agent_name = ? AND is_active = 1
                """,
                (room_id, agent_name),
            ).fetchone()
            if sess is not None:
                sess_model = str(sess["model"] or "").strip()
                sess_effort = str(sess["effort"] or "").strip().lower()
                if (sess_model, sess_effort) != (norm_model, norm_effort):
                    archived_at = _format_utc(_utc_now())
                    conn.execute(
                        """
                        UPDATE agent_sessions
                        SET is_active = 0, archived_at = ?
                        WHERE id = ?
                        """,
                        (archived_at, int(sess["id"])),
                    )
                    session_archived = True

            health = conn.execute(
                """
                SELECT reported_for_model, reported_for_effort
                FROM agent_health
                WHERE room_id = ? AND agent_name = ?
                """,
                (room_id, agent_name),
            ).fetchone()
            if _has_provenance_mismatch(health, norm_model, norm_effort):
                conn.execute(
                    """
                    UPDATE agent_health
                    SET reported_model = NULL,
                        reported_for_model = NULL,
                        reported_for_effort = NULL
                    WHERE room_id = ? AND agent_name = ?
                    """,
                    (room_id, agent_name),
                )

        return session_archived

    def _reset_expired_health_rows(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        now: datetime,
        agent_name: str | None = None,
    ) -> None:
        """Reset any `agent_health` rows whose `cooldown_until <= now` to READY."""
        query = (
            "SELECT agent_name, cooldown_until FROM agent_health "
            "WHERE room_id = ? AND cooldown_until IS NOT NULL"
        )
        params: tuple[Any, ...] = (room_id,)
        if agent_name is not None:
            query += " AND agent_name = ?"
            params = (room_id, agent_name)

        expired_agents = [
            row["agent_name"]
            for row in conn.execute(query, params).fetchall()
            if _parse_utc(row["cooldown_until"]) <= now
        ]
        if not expired_agents:
            return

        now_str = _format_utc(now)
        for name in expired_agents:
            conn.execute(
                """
                UPDATE agent_health
                SET status = 'READY', cooldown_until = NULL, last_error = NULL, updated_at = ?
                WHERE room_id = ? AND agent_name = ?
                """,
                (now_str, room_id, name),
            )

    def get_agent_health(
        self,
        agent_name: str,
        now_utc: datetime | None = None,
        room_id: str = "default",
    ) -> dict[str, Any]:
        """Fetch an agent's health, auto-resetting expired cooldowns to `READY`."""
        now = _normalize_utc(now_utc)
        with self.connect() as conn:
            row = _sql_get_agent_health(conn, agent_name, room_id)
            if row is not None and row["cooldown_until"] is not None:
                if _parse_utc(row["cooldown_until"]) <= now:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        self._reset_expired_health_rows(conn, room_id, now, agent_name=agent_name)
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
                    row = _sql_get_agent_health(conn, agent_name, room_id)

        if row is None:
            return _default_agent_health(agent_name, room_id)
        return _normalize_health_row(row)

    def list_agent_health(
        self,
        now_utc: datetime | None = None,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """List all recorded agent health rows, auto-resetting expired cooldowns."""
        now = _normalize_utc(now_utc)
        with self.connect() as conn:
            rows = _sql_list_agent_health(conn, room_id)
            if any(
                row["cooldown_until"] is not None and _parse_utc(row["cooldown_until"]) <= now
                for row in rows
            ):
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._reset_expired_health_rows(conn, room_id, now)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                rows = _sql_list_agent_health(conn, room_id)
        return [_normalize_health_row(row) for row in rows]

    def clear_cooldown(
        self,
        agent_name: str,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> int:
        """Reset cooldown/error state for `agent_name` or `'all'`, returning rows cleared."""
        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            if lease_token is None and self._is_lease_live(conn, room_id=room_id):
                raise LeaseError("Cannot clear cooldown without holding active room lease")
            if agent_name == "all":
                cur = conn.execute(
                    """
                    UPDATE agent_health
                    SET status = 'READY', cooldown_until = NULL, last_error = NULL, updated_at = ?
                    WHERE room_id = ?
                      AND (status != 'READY' OR cooldown_until IS NOT NULL OR last_error IS NOT NULL)
                    """,
                    (now_str, room_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE agent_health
                    SET status = 'READY', cooldown_until = NULL, last_error = NULL, updated_at = ?
                    WHERE room_id = ? AND agent_name = ?
                      AND (status != 'READY' OR cooldown_until IS NOT NULL OR last_error IS NOT NULL)
                    """,
                    (now_str, room_id, agent_name),
                )
            return cur.rowcount

    def upsert_session(
        self,
        agent_name: str,
        cli_session_id: str | None,
        last_seen_seq: int,
        turn_count: int,
        decisions_rev: int,
        cwd: str,
        last_turn_status: str | None,
        last_turn_at: str | None,
        lease_token: str | None = None,
        room_id: str = "default",
        model: str = "",
        effort: str = "",
    ) -> int:
        """Create or update the active session row for `agent_name`, returning its ID."""
        norm_model = model.strip()
        norm_effort = effort.strip().lower()
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            existing = conn.execute(
                "SELECT id FROM agent_sessions WHERE room_id = ? AND agent_name = ? AND is_active = 1",
                (room_id, agent_name),
            ).fetchone()
            if existing is not None:
                session_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE agent_sessions
                    SET cli_session_id = ?,
                        last_seen_seq = ?,
                        turn_count = ?,
                        decisions_rev = ?,
                        cwd = ?,
                        last_turn_status = ?,
                        last_turn_at = ?,
                        model = ?,
                        effort = ?
                    WHERE id = ?
                    """,
                    (
                        cli_session_id,
                        last_seen_seq,
                        turn_count,
                        decisions_rev,
                        cwd,
                        last_turn_status,
                        last_turn_at,
                        norm_model,
                        norm_effort,
                        session_id,
                    ),
                )
                return session_id

            cur = conn.execute(
                """
                INSERT INTO agent_sessions (
                    room_id, agent_name, cli_session_id, last_seen_seq, turn_count,
                    decisions_rev, cwd, last_turn_status, last_turn_at, is_active, archived_at,
                    model, effort
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, ?, ?)
                """,
                (
                    room_id,
                    agent_name,
                    cli_session_id,
                    last_seen_seq,
                    turn_count,
                    decisions_rev,
                    cwd,
                    last_turn_status,
                    last_turn_at,
                    norm_model,
                    norm_effort,
                ),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def _archive_all_sessions(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        archived_at: str,
    ) -> int:
        """Mark all active sessions for `room_id` as archived within an open transaction."""
        cur = conn.execute(
            """
            UPDATE agent_sessions
            SET is_active = 0, archived_at = ?
            WHERE room_id = ? AND is_active = 1
            """,
            (archived_at, room_id),
        )
        return cur.rowcount

    def archive_session(
        self,
        agent_name: str,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> None:
        """Mark any active session for `agent_name` as archived."""
        archived_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                """
                UPDATE agent_sessions
                SET is_active = 0, archived_at = ?
                WHERE room_id = ? AND agent_name = ? AND is_active = 1
                """,
                (archived_at, room_id, agent_name),
            )

    def archive_all_sessions(
        self,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Mark all active sessions for `room_id` as archived and return the count."""
        archived_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            return self._archive_all_sessions(conn, room_id, archived_at)

    def create_round(
        self,
        round_no: int,
        attempt_no: int,
        mode: Literal["COUNCIL", "CRITIQUE"],
        quorum_required: int,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Create or retry a `rounds` row and mark `rooms.status = 'RUNNING'`."""
        if round_no < 1:
            raise ValueError(f"round_no must be >= 1, got {round_no}")
        if attempt_no < 1:
            raise ValueError(f"attempt_no must be >= 1, got {attempt_no}")
        if quorum_required < 1:
            raise ValueError(f"quorum_required must be >= 1, got {quorum_required}")
        if mode not in ("COUNCIL", "CRITIQUE"):
            raise ValueError(f"Invalid round mode: {mode}")

        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            room_row = conn.execute(
                "SELECT id FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")

            existing = conn.execute(
                "SELECT id, attempt_no, status FROM rounds WHERE room_id = ? AND round_no = ?",
                (room_id, round_no),
            ).fetchone()

            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO rounds (
                        room_id, round_no, attempt_no, mode, status,
                        quorum_required, succeeded_count, started_at, finished_at
                    ) VALUES (?, ?, ?, ?, 'RUNNING', ?, 0, ?, NULL)
                    """,
                    (room_id, round_no, attempt_no, mode, quorum_required, now_str),
                )
                assert cur.lastrowid is not None
                round_id = int(cur.lastrowid)
            else:
                if (
                    existing["status"] not in ("FAILED", "QUORUM_NOT_MET", "PARTIAL_OK")
                    or attempt_no <= int(existing["attempt_no"])
                ):
                    raise ValueError(
                        f"Cannot rerun round {round_no} (status={existing['status']}, "
                        f"existing_attempt={existing['attempt_no']}, requested_attempt={attempt_no})"
                    )
                round_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE rounds
                    SET attempt_no = ?,
                        mode = ?,
                        quorum_required = ?,
                        status = 'RUNNING',
                        succeeded_count = 0,
                        started_at = ?,
                        finished_at = NULL
                    WHERE id = ?
                    """,
                    (attempt_no, mode, quorum_required, now_str, round_id),
                )

            conn.execute(
                "UPDATE rooms SET status = 'RUNNING', updated_at = ? WHERE id = ?",
                (now_str, room_id),
            )
            return round_id

    def finish_round(
        self,
        round_no: int,
        status: Literal["PARTIAL_OK", "COMPLETED", "QUORUM_NOT_MET", "FAILED"],
        succeeded_count: int,
        lease_token: str,
        room_status: Literal["IDLE", "ERROR"] = "IDLE",
        new_phase: str | None = None,
        current_round: int | None = None,
        room_id: str = "default",
    ) -> None:
        """Finalize a round row and update room status, phase, and `current_round`."""
        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            round_row = conn.execute(
                "SELECT id FROM rounds WHERE room_id = ? AND round_no = ?",
                (room_id, round_no),
            ).fetchone()
            if round_row is None:
                raise LookupError(f"Round {round_no} not found for room '{room_id}'")

            room_row = conn.execute(
                "SELECT phase, current_round FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")

            current_phase = str(room_row["phase"])
            if new_phase is not None and new_phase != current_phase:
                allowed = ALLOWED_PHASE_TRANSITIONS.get(current_phase, frozenset())
                if new_phase not in allowed:
                    raise PhaseTransitionError(
                        f"Cannot transition room '{room_id}' from {current_phase} to {new_phase}"
                    )

            conn.execute(
                """
                UPDATE rounds
                SET status = ?, succeeded_count = ?, finished_at = ?
                WHERE id = ?
                """,
                (status, succeeded_count, now_str, int(round_row["id"])),
            )

            target_phase = new_phase if new_phase is not None else current_phase
            target_round = (
                current_round if current_round is not None else int(room_row["current_round"])
            )
            conn.execute(
                """
                UPDATE rooms
                SET status = ?, phase = ?, current_round = ?, updated_at = ?
                WHERE id = ?
                """,
                (room_status, target_phase, target_round, now_str, room_id),
            )

    def record_round_delta(
        self,
        round_no: int,
        attempt_no: int,
        delta_path: str,
        content_md: str,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Insert a compiled round delta row and return its `seq`."""
        created_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                """
                INSERT INTO round_deltas (
                    room_id, round_no, attempt_no, delta_path, content_md, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (room_id, round_no, attempt_no, delta_path, content_md, created_at),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def get_unread_deltas(
        self,
        last_seen_seq: int,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """Return deltas with `seq > last_seen_seq`, deduplicated to latest attempt per round."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT rd.*
                FROM round_deltas rd
                INNER JOIN (
                    SELECT round_no, MAX(attempt_no) AS max_attempt
                    FROM round_deltas
                    WHERE room_id = ? AND seq > ?
                    GROUP BY round_no
                ) latest
                  ON rd.round_no = latest.round_no AND rd.attempt_no = latest.max_attempt
                WHERE rd.room_id = ? AND rd.seq > ?
                ORDER BY rd.round_no ASC
                """,
                (room_id, last_seen_seq, room_id, last_seen_seq),
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def list_round_agent_outcomes(
        self,
        round_no: int,
        room_id: str = "default",
    ) -> dict[str, dict[str, Any]]:
        """Return the latest turn outcome event per non-`rika` agent for `round_no`."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*
                FROM events e
                INNER JOIN (
                    SELECT author, MAX(seq) AS max_seq
                    FROM events
                    WHERE room_id = ?
                      AND round_no = ?
                      AND author != 'rika'
                      AND type IN (
                          'TURN_OK', 'TURN_RATE_LIMITED', 'TURN_TIMEOUT',
                          'TURN_ERROR', 'COOLDOWN_SKIPPED'
                      )
                    GROUP BY author
                ) latest
                  ON e.seq = latest.max_seq
                ORDER BY e.seq ASC
                """,
                (room_id, round_no),
            ).fetchall()
        return {str(row["author"]): _row_to_dict(row) for row in rows}

    def has_prior_turn_ok(
        self,
        agent_name: str,
        before_round_no: int,
        room_id: str = "default",
    ) -> bool:
        """Return whether `agent_name` succeeded in any round strictly before `before_round_no`."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM events
                WHERE room_id = ? AND author = ? AND type = 'TURN_OK' AND round_no < ?
                LIMIT 1
                """,
                (room_id, agent_name, before_round_no),
            ).fetchone()
        return row is not None

    def lock_decision(
        self,
        title: str,
        body: str,
        supersedes_id: int | None,
        lease_token: str,
        room_id: str = "default",
    ) -> tuple[int, int, list[dict[str, Any]]]:
        """Lock a decision atomically, transition phase to `LOCKED`, and archive sessions."""
        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            room_row = conn.execute(
                "SELECT phase, decisions_rev FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")

            current_phase = str(room_row["phase"])
            if current_phase != "LOCKED" and "LOCKED" not in ALLOWED_PHASE_TRANSITIONS.get(
                current_phase, frozenset()
            ):
                raise PhaseTransitionError(
                    f"Cannot lock decision while room '{room_id}' is in phase {current_phase}"
                )

            if supersedes_id is not None:
                if supersedes_id < 1:
                    raise LookupError(f"Invalid supersedes_id: {supersedes_id}")
                target = conn.execute(
                    "SELECT id FROM decisions WHERE id = ? AND room_id = ?",
                    (supersedes_id, room_id),
                ).fetchone()
                if target is None:
                    raise LookupError(
                        f"Superseded decision D-{supersedes_id} not found in room '{room_id}'"
                    )

            cur = conn.execute(
                """
                INSERT INTO decisions (room_id, title, body, supersedes_id, locked_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (room_id, title, body, supersedes_id, now_str),
            )
            assert cur.lastrowid is not None
            decision_id = int(cur.lastrowid)

            new_rev = int(room_row["decisions_rev"]) + 1
            conn.execute(
                """
                UPDATE rooms
                SET phase = 'LOCKED', decisions_rev = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_rev, now_str, room_id),
            )

            self._archive_all_sessions(conn, room_id, now_str)
            self._insert_event(
                conn,
                round_no=None,
                author="rika",
                event_type="DECISION_LOCKED",
                summary_md=f"Locked D-{decision_id}: {title}",
                room_id=room_id,
                created_at=now_str,
            )

            rows = conn.execute(
                "SELECT * FROM decisions WHERE room_id = ? ORDER BY id ASC",
                (room_id,),
            ).fetchall()
            decisions = [_row_to_dict(row) for row in rows]
            return decision_id, new_rev, decisions

    def create_worktree(
        self,
        run_id: str,
        agent_name: str,
        branch_name: str,
        path: str,
        base_commit: str,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Insert an `ACTIVE` worktree record for a bake-off run and return its ID."""
        created_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                """
                INSERT INTO worktrees (
                    room_id, run_id, agent_name, branch_name, path, base_commit,
                    status, check_exit_code, check_summary, created_at, cleaned_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, NULL, ?, NULL)
                """,
                (room_id, run_id, agent_name, branch_name, path, base_commit, created_at),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def update_worktree_result(
        self,
        worktree_id: int,
        status: Literal["ACTIVE", "PASSED", "FAILED", "ERROR", "CLEANED"],
        check_exit_code: int | None,
        check_summary: str | None,
        lease_token: str,
        room_id: str = "default",
    ) -> None:
        """Update worktree status and redacted check result, raising `LookupError` if missing."""
        if status not in ("ACTIVE", "PASSED", "FAILED", "ERROR", "CLEANED"):
            raise ValueError(f"Invalid worktree status: {status!r}")

        redacted_summary: str | None = None
        if check_summary is not None:
            from rika.blackboard import redact_secrets

            redacted_summary = redact_secrets(check_summary)

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            if status == "CLEANED":
                cleaned_at = _format_utc(_utc_now())
                cur = conn.execute(
                    """
                    UPDATE worktrees
                    SET status = ?, check_exit_code = ?, check_summary = ?,
                        cleaned_at = COALESCE(cleaned_at, ?)
                    WHERE id = ? AND room_id = ?
                    """,
                    (status, check_exit_code, redacted_summary, cleaned_at, worktree_id, room_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE worktrees
                    SET status = ?, check_exit_code = ?, check_summary = ?
                    WHERE id = ? AND room_id = ?
                    """,
                    (status, check_exit_code, redacted_summary, worktree_id, room_id),
                )
            if cur.rowcount == 0:
                raise LookupError(f"Worktree {worktree_id} not found in room '{room_id}'")

    def mark_worktree_cleaned(
        self,
        worktree_id: int,
        lease_token: str,
        room_id: str = "default",
    ) -> None:
        """Mark a worktree record as `CLEANED` with timestamp, raising `LookupError` if missing."""
        cleaned_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                """
                UPDATE worktrees
                SET status = 'CLEANED', cleaned_at = COALESCE(cleaned_at, ?)
                WHERE id = ? AND room_id = ?
                """,
                (cleaned_at, worktree_id, room_id),
            )
            if cur.rowcount == 0:
                raise LookupError(f"Worktree {worktree_id} not found in room '{room_id}'")

    def set_room_state(
        self,
        phase: str | None = None,
        status: Literal["IDLE", "RUNNING", "ERROR"] | None = None,
        *,
        lease_token: str,
        room_id: str = "default",
    ) -> None:
        """Update room phase and/or status with transition validation under lease fencing."""
        if status is not None and status not in ("IDLE", "RUNNING", "ERROR"):
            raise ValueError(f"Invalid room status: {status!r}")

        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            room_row = conn.execute(
                "SELECT phase, status FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")

            current_phase = str(room_row["phase"])
            if phase is not None and phase != current_phase:
                allowed = ALLOWED_PHASE_TRANSITIONS.get(current_phase, frozenset())
                if phase not in allowed:
                    raise PhaseTransitionError(
                        f"Cannot transition room '{room_id}' from {current_phase} to {phase}"
                    )

            target_phase = phase if phase is not None else current_phase
            target_status = status if status is not None else str(room_row["status"])
            conn.execute(
                """
                UPDATE rooms
                SET phase = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (target_phase, target_status, now_str, room_id),
            )

    def _insert_event(
        self,
        conn: sqlite3.Connection,
        round_no: int | None,
        author: str,
        event_type: str,
        summary_md: str | None = None,
        artifact_path: str | None = None,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        room_id: str = "default",
        created_at: str | None = None,
    ) -> int:
        """Insert an event inside an open transaction, redacting secrets from `summary_md`."""
        resolved_round_no = round_no
        if resolved_round_no is None:
            room_row = conn.execute(
                "SELECT current_round FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")
            resolved_round_no = int(room_row["current_round"])

        redacted_summary = summary_md
        if redacted_summary is not None:
            from rika.blackboard import redact_secrets

            redacted_summary = redact_secrets(redacted_summary)

        timestamp = created_at if created_at is not None else _format_utc(_utc_now())
        cur = conn.execute(
            """
            INSERT INTO events (
                room_id, round_no, author, type, summary_md,
                artifact_path, exit_code, duration_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                resolved_round_no,
                author,
                event_type,
                redacted_summary,
                artifact_path,
                exit_code,
                duration_ms,
                timestamp,
            ),
        )
        assert cur.lastrowid is not None
        return int(cur.lastrowid)

    def log_event(
        self,
        round_no: int | None,
        author: str,
        event_type: str,
        summary_md: str | None = None,
        artifact_path: str | None = None,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        lease_token: str | None = None,
        room_id: str = "default",
    ) -> int:
        """Append an event to `events` and return its sequence ID."""
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            return self._insert_event(
                conn,
                round_no=round_no,
                author=author,
                event_type=event_type,
                summary_md=summary_md,
                artifact_path=artifact_path,
                exit_code=exit_code,
                duration_ms=duration_ms,
                room_id=room_id,
            )

    def _reap_unowned_processes(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        reap_fn: Callable[[int, int | None, float | None], bool],
    ) -> tuple[list[int], bool]:
        """Reap `active_processes` rows, guarding against self-kill and PID reuse."""
        rows = conn.execute(
            "SELECT pid, pgid, process_create_time FROM active_processes WHERE room_id = ?",
            (room_id,),
        ).fetchall()
        reaped_pids: list[int] = []
        modified = False
        current_pid = os.getpid()

        for row in rows:
            pid = int(row["pid"])
            pgid = row["pgid"]
            pct = row["process_create_time"]

            if pid == current_pid:
                if pct is not None:
                    actual_ct = _get_process_create_time(pid)
                    if actual_ct is None or abs(actual_ct - pct) >= 1.0:
                        conn.execute("DELETE FROM active_processes WHERE pid = ?", (pid,))
                        modified = True
                continue

            if pct is not None and pid > 0 and psutil.pid_exists(pid):
                actual_ct = _get_process_create_time(pid)
                if actual_ct is None or abs(actual_ct - pct) >= 1.0:
                    conn.execute("DELETE FROM active_processes WHERE pid = ?", (pid,))
                    modified = True
                    continue

            reaped = bool(reap_fn(pid, pgid, pct))
            still_exists = pid > 0 and psutil.pid_exists(pid)
            if reaped or not still_exists:
                conn.execute("DELETE FROM active_processes WHERE pid = ?", (pid,))
                modified = True
                if reaped:
                    reaped_pids.append(pid)

        return reaped_pids, modified

    def reconcile_startup_recovery(
        self,
        reap_fn: Callable[[int, int | None, float | None], bool],
        room_id: str = "default",
    ) -> list[int]:
        """Reclaim dead leases, reap orphaned processes, and recover interrupted runs."""
        now = _utc_now()
        now_str = _format_utc(now)

        with self._write_tx() as conn:
            lease = conn.execute(
                "SELECT owner_pid, owner_create_time, expires_at FROM leases WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            if lease is not None:
                if _is_lease_row_live(lease, now):
                    return []

            modified = False
            if lease is not None:
                conn.execute("DELETE FROM leases WHERE room_id = ?", (room_id,))
                modified = True

            reaped_pids, proc_modified = self._reap_unowned_processes(conn, room_id, reap_fn)
            modified = modified or proc_modified

            running_rounds = conn.execute(
                "SELECT id, round_no, attempt_no FROM rounds WHERE room_id = ? AND status = 'RUNNING'",
                (room_id,),
            ).fetchall()
            for rnd in running_rounds:
                has_attempt1_delta = False
                if int(rnd["attempt_no"]) > 1:
                    has_attempt1_delta = (
                        conn.execute(
                            """
                            SELECT 1 FROM round_deltas
                            WHERE room_id = ? AND round_no = ? AND attempt_no = 1
                            """,
                            (room_id, rnd["round_no"]),
                        ).fetchone()
                        is not None
                    )
                new_status = "PARTIAL_OK" if has_attempt1_delta else "FAILED"
                conn.execute(
                    """
                    UPDATE rounds
                    SET status = ?, finished_at = COALESCE(finished_at, ?)
                    WHERE id = ?
                    """,
                    (new_status, now_str, rnd["id"]),
                )
                modified = True

            wt_cur = conn.execute(
                "UPDATE worktrees SET status = 'ERROR' WHERE room_id = ? AND status = 'ACTIVE'",
                (room_id,),
            )
            if wt_cur.rowcount > 0:
                modified = True

            room_row = conn.execute(
                "SELECT status, current_round FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is not None:
                if room_row["status"] == "RUNNING":
                    modified = True
                if modified and room_row["status"] != "ERROR":
                    conn.execute(
                        "UPDATE rooms SET status = 'IDLE', updated_at = ? WHERE id = ?",
                        (now_str, room_id),
                    )
                if modified:
                    conn.execute(
                        """
                        INSERT INTO events (
                            room_id, round_no, author, type, summary_md, created_at
                        ) VALUES (?, ?, 'rika', 'TURN_ERROR', ?, ?)
                        """,
                        (
                            room_id,
                            int(room_row["current_round"]),
                            "Startup recovery reconciled interrupted run",
                            now_str,
                        ),
                    )

            return reaped_pids
