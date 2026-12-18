"""SQLite WAL state engine, room leases, health tracking, and crash recovery."""

from __future__ import annotations

import hashlib
import json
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
        command TEXT NOT NULL,
        task_id INTEGER,
        role TEXT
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

_SWARM_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS swarm_runs (
        id TEXT PRIMARY KEY,
        room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id),
        goal_md TEXT NOT NULL DEFAULT '',
        base_branch TEXT NOT NULL DEFAULT '',
        base_commit TEXT NOT NULL DEFAULT '',
        integration_branch TEXT NOT NULL DEFAULT '',
        integration_worktree TEXT NOT NULL DEFAULT '',
        orchestrator_agent TEXT NOT NULL DEFAULT 'agy',
        verifier_agent TEXT NOT NULL DEFAULT 'codex',
        orchestrator_session_id TEXT,
        orchestrator_decisions_rev INTEGER NOT NULL DEFAULT 0,
        orchestrator_model TEXT NOT NULL DEFAULT '',
        orchestrator_effort TEXT NOT NULL DEFAULT '',
        max_total_workers INTEGER NOT NULL DEFAULT 3,
        review_plan INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK (status IN ('RUNNING','PAUSING','PAUSED','COMPLETED','FAILED','CANCELLED','INTERRUPTED')),
        cycle_count INTEGER NOT NULL DEFAULT 0,
        no_progress_count INTEGER NOT NULL DEFAULT 0,
        scope_grace_used INTEGER NOT NULL DEFAULT 0,
        total_tasks INTEGER NOT NULL DEFAULT 0,
        total_llm_turns INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        finished_at TEXT,
        stop_reason TEXT,
        promoted_at TEXT,
        cleaned_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_swarm_runs_room_started
        ON swarm_runs (room_id, started_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS swarm_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL REFERENCES swarm_runs(id),
        task_key TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 100,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
        allowed_paths_json TEXT NOT NULL DEFAULT '["*"]',
        depends_on_json TEXT NOT NULL DEFAULT '[]',
        preferred_agent TEXT,
        assigned_agent TEXT,
        verifier_agent TEXT,
        cross_cli_verified INTEGER,
        status TEXT NOT NULL CHECK (status IN (
            'QUEUED','RUNNING','VERIFYING','FINISHED','REDO','INVALID','UNFINISHED','INTERRUPTED','CANCELLED'
        )),
        retry_count INTEGER NOT NULL DEFAULT 0,
        remediated_after_attempt_no INTEGER NOT NULL DEFAULT 0,
        rate_limit_count INTEGER NOT NULL DEFAULT 0,
        last_feedback TEXT,
        last_diff_path TEXT,
        merged_base_commit TEXT,
        merged_commit TEXT,
        handoff_md TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (run_id, task_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_swarm_tasks_run_status
        ON swarm_tasks (run_id, status, priority, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS swarm_task_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES swarm_tasks(id),
        run_id TEXT NOT NULL REFERENCES swarm_runs(id),
        attempt_no INTEGER NOT NULL,
        worker_agent TEXT NOT NULL,
        verifier_agent TEXT,
        worktree_path TEXT,
        start_commit TEXT NOT NULL,
        tier1_checks_configured INTEGER NOT NULL DEFAULT 0,
        tier1_status TEXT CHECK (tier1_status IS NULL OR tier1_status IN ('PASSED','FAILED','NONE_CONFIGURED','SKIPPED')),
        tier1_summary TEXT,
        tier1_failures_json TEXT,
        tier2_verdict TEXT CHECK (tier2_verdict IS NULL OR tier2_verdict IN ('FINISHED','REDO','INVALID','UNFINISHED','SKIPPED')),
        tier2_summary TEXT,
        verdict_json TEXT,
        diff_path TEXT,
        outcome TEXT NOT NULL CHECK (outcome IN (
            'RUNNING','OK','REDO','RATE_LIMITED','TIMEOUT','ERROR','INVALID','UNFINISHED','CONFLICT','INTERRUPTED','SKIPPED'
        )),
        error_detail TEXT,
        started_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_swarm_attempts_task
        ON swarm_task_attempts (task_id, attempt_no)
    """,
    """
    CREATE TABLE IF NOT EXISTS swarm_controls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id),
        run_id TEXT NOT NULL REFERENCES swarm_runs(id),
        task_id INTEGER,
        command TEXT NOT NULL CHECK (command IN ('PAUSE','PAUSE_IMMEDIATE','RESUME','CANCEL','INJECT','EDIT','OVERRIDE')),
        payload_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL CHECK (status IN ('PENDING','APPLIED','REJECTED')),
        error_detail TEXT,
        created_at TEXT NOT NULL,
        applied_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_swarm_controls_run_status
        ON swarm_controls (run_id, status, id)
    """,
)

_MEMORY_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS domain_memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id),
        memory_key TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('convention', 'invariant')),
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        path_prefixes_json TEXT NOT NULL DEFAULT '["*"]',
        source_ref TEXT NOT NULL DEFAULT '',
        hit_count INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        last_confirmed_at TEXT NOT NULL,
        UNIQUE (room_id, memory_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_domain_memories_room_confirmed
        ON domain_memories (room_id, last_confirmed_at DESC, id DESC)
    """,
)

_SCHEMA_STATEMENTS = (*_SCHEMA_STATEMENTS, *_SWARM_SCHEMA_STATEMENTS, *_MEMORY_SCHEMA_STATEMENTS)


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
_ACTIVE_PROCESSES_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("task_id", "INTEGER"),
    ("role", "TEXT"),
)
_SWARM_RUNS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("orchestrator_decisions_rev", "INTEGER NOT NULL DEFAULT 0"),
    ("orchestrator_model", "TEXT NOT NULL DEFAULT ''"),
    ("orchestrator_effort", "TEXT NOT NULL DEFAULT ''"),
    ("promoted_at", "TEXT"),
    ("cleaned_at", "TEXT"),
    ("scope_grace_used", "INTEGER NOT NULL DEFAULT 0"),
)
_SWARM_TASKS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("handoff_md", "TEXT"),
    ("merged_base_commit", "TEXT"),
    ("remediated_after_attempt_no", "INTEGER NOT NULL DEFAULT 0"),
)
_SWARM_TASK_ATTEMPTS_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("tier1_failures_json", "TEXT"),
    ("error_detail", "TEXT"),
)

_DOMAIN_MEMORY_KINDS: frozenset[str] = frozenset({"convention", "invariant"})
_MAX_DOMAIN_MEMORIES_PER_ROOM = 40
_MAX_INVARIANT_MEMORIES_PER_ROOM = 24
_RESERVED_CONVENTION_SLOTS = 16

_SWARM_RUN_STATUSES: frozenset[str] = frozenset(
    {"RUNNING", "PAUSING", "PAUSED", "COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED"}
)
_SWARM_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "QUEUED",
        "RUNNING",
        "VERIFYING",
        "FINISHED",
        "REDO",
        "INVALID",
        "UNFINISHED",
        "INTERRUPTED",
        "CANCELLED",
    }
)
_SWARM_CONTROL_COMMANDS: frozenset[str] = frozenset(
    {"PAUSE", "PAUSE_IMMEDIATE", "RESUME", "CANCEL", "INJECT", "EDIT", "OVERRIDE"}
)
_SWARM_CONTROL_STATUSES: frozenset[str] = frozenset({"PENDING", "APPLIED", "REJECTED"})
_SWARM_RUN_UPDATABLE_FIELDS: frozenset[str] = frozenset(
    {
        "goal_md",
        "base_branch",
        "base_commit",
        "integration_branch",
        "integration_worktree",
        "orchestrator_agent",
        "verifier_agent",
        "orchestrator_session_id",
        "orchestrator_decisions_rev",
        "orchestrator_model",
        "orchestrator_effort",
        "max_total_workers",
        "review_plan",
        "status",
        "cycle_count",
        "no_progress_count",
        "scope_grace_used",
        "total_tasks",
        "total_llm_turns",
        "updated_at",
        "finished_at",
        "stop_reason",
        "promoted_at",
        "cleaned_at",
    }
)
_SWARM_TASK_LIST_FIELDS: dict[str, str] = {
    "acceptance_criteria": "acceptance_criteria_json",
    "allowed_paths": "allowed_paths_json",
    "depends_on": "depends_on_json",
}
_SWARM_TASK_UPDATABLE_FIELDS: frozenset[str] = frozenset(
    {
        "priority",
        "title",
        "description",
        "acceptance_criteria_json",
        "allowed_paths_json",
        "depends_on_json",
        "preferred_agent",
        "assigned_agent",
        "verifier_agent",
        "cross_cli_verified",
        "status",
        "retry_count",
        "remediated_after_attempt_no",
        "rate_limit_count",
        "last_feedback",
        "last_diff_path",
        "merged_base_commit",
        "merged_commit",
        "handoff_md",
        "updated_at",
    }
)
_SWARM_UPSERT_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "task_key",
        "key",
        "status",
        "title",
        "description",
        "acceptance_criteria",
        "allowed_paths",
        "depends_on",
        "preferred_agent",
        "priority",
        "notes",
    }
)


def _redact_text(value: str | None) -> str | None:
    if value is None:
        return None
    from rika.blackboard import redact_secrets

    return redact_secrets(value)


def _normalize_error_detail(value: str | None, *, max_chars: int = 1500) -> str | None:
    """Strip, redact secrets from, and bound an optional error detail string."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    redacted = _redact_text(stripped)
    if redacted is None:
        return None
    return redacted[:max_chars]


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str] | None:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    if not rows:
        return None
    return {
        str(row["name"] if isinstance(row, sqlite3.Row) else row[1])
        for row in rows
    }


def _ensure_table_columns(
    conn: sqlite3.Connection,
    table_name: str,
    migrations: tuple[tuple[str, str], ...],
) -> bool:
    existing = _table_columns(conn, table_name)
    if existing is None:
        return False
    for col_name, col_type in migrations:
        if col_name not in existing:
            conn.execute(
                f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"
            )
            existing.add(col_name)
    return True


def _ensure_schema_migrations(conn: sqlite3.Connection) -> bool:
    """Idempotently migrate Wave 5/7 columns and additive swarm tables."""
    all_present = True
    for table_name, columns in (
        ("agent_health", _AGENT_HEALTH_MIGRATIONS),
        ("agent_sessions", _AGENT_SESSIONS_MIGRATIONS),
        ("active_processes", _ACTIVE_PROCESSES_MIGRATIONS),
    ):
        if not _ensure_table_columns(conn, table_name, columns):
            all_present = False

    if _table_columns(conn, "rooms") is not None:
        for statement in _SWARM_SCHEMA_STATEMENTS:
            conn.execute(statement)
        if not _ensure_table_columns(conn, "swarm_runs", _SWARM_RUNS_MIGRATIONS):
            all_present = False
        if not _ensure_table_columns(conn, "swarm_tasks", _SWARM_TASKS_MIGRATIONS):
            all_present = False
        if not _ensure_table_columns(
            conn, "swarm_task_attempts", _SWARM_TASK_ATTEMPTS_MIGRATIONS
        ):
            all_present = False
        for statement in _MEMORY_SCHEMA_STATEMENTS:
            conn.execute(statement)
    else:
        all_present = False
    return all_present


def _decode_json_str_list(raw: Any, default: list[str]) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return list(default)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return list(default)
    if not isinstance(parsed, list):
        return list(default)
    return [str(item) for item in parsed]


def _decode_swarm_run_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    data.setdefault("scope_grace_used", 0)
    return data


def _decode_swarm_attempt_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    data.setdefault("tier1_failures_json", None)
    data.setdefault("error_detail", None)
    return data


def _decode_swarm_task_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    data["acceptance_criteria"] = _decode_json_str_list(
        data.get("acceptance_criteria_json"), []
    )
    data["allowed_paths"] = _decode_json_str_list(
        data.get("allowed_paths_json"), ["*"]
    )
    data["depends_on"] = _decode_json_str_list(
        data.get("depends_on_json"), []
    )
    data.setdefault("handoff_md", None)
    data.setdefault("merged_base_commit", None)
    data.setdefault("remediated_after_attempt_no", 0)
    return data


def _decode_swarm_control_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    raw_payload = data.get("payload_json")
    decoded: dict[str, Any] = {}
    if isinstance(raw_payload, str) and raw_payload.strip():
        try:
            parsed = json.loads(raw_payload)
            if isinstance(parsed, dict):
                decoded = parsed
        except json.JSONDecodeError:
            decoded = {}
    data["payload"] = decoded
    return data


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
        SELECT *
        FROM active_processes
        WHERE room_id = ?
        ORDER BY started_at DESC, pid DESC
        """,
        (room_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        data = _row_to_dict(row)
        data.setdefault("task_id", None)
        data.setdefault("role", None)
        result.append(data)
    return result


def _sql_get_latest_swarm_run(conn: sqlite3.Connection, room_id: str) -> dict[str, Any] | None:
    if not _table_exists(conn, "swarm_runs"):
        return None
    row = conn.execute(
        "SELECT * FROM swarm_runs WHERE room_id = ? ORDER BY started_at DESC, rowid DESC LIMIT 1",
        (room_id,),
    ).fetchone()
    return _decode_swarm_run_row(row) if row is not None else None


def _sql_get_swarm_run(
    conn: sqlite3.Connection,
    run_id: str,
    room_id: str,
) -> dict[str, Any] | None:
    if not _table_exists(conn, "swarm_runs"):
        return None
    row = conn.execute(
        "SELECT * FROM swarm_runs WHERE id = ? AND room_id = ?",
        (run_id, room_id),
    ).fetchone()
    return _decode_swarm_run_row(row) if row is not None else None


def _sql_list_swarm_tasks(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    if not _table_exists(conn, "swarm_runs") or not _table_exists(conn, "swarm_tasks"):
        return []
    rows = conn.execute(
        "SELECT * FROM swarm_tasks WHERE run_id = ? ORDER BY priority ASC, id ASC",
        (run_id,),
    ).fetchall()
    return [_decode_swarm_task_row(row) for row in rows]


def _sql_get_swarm_task(
    conn: sqlite3.Connection,
    task_id: int,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    if not _table_exists(conn, "swarm_runs") or not _table_exists(conn, "swarm_tasks"):
        return None
    if run_id is None:
        row = conn.execute("SELECT * FROM swarm_tasks WHERE id = ?", (task_id,)).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM swarm_tasks WHERE id = ? AND run_id = ?",
            (task_id, run_id),
        ).fetchone()
    return _decode_swarm_task_row(row) if row is not None else None


def _sql_list_swarm_task_attempts(
    conn: sqlite3.Connection,
    run_id: str,
    task_id: int | None = None,
) -> list[dict[str, Any]]:
    if not _table_exists(conn, "swarm_runs") or not _table_exists(conn, "swarm_task_attempts"):
        return []
    if task_id is None:
        rows = conn.execute(
            "SELECT * FROM swarm_task_attempts WHERE run_id = ? ORDER BY task_id ASC, attempt_no ASC, id ASC",
            (run_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM swarm_task_attempts WHERE run_id = ? AND task_id = ? ORDER BY attempt_no ASC, id ASC",
            (run_id, task_id),
        ).fetchall()
    return [_decode_swarm_attempt_row(row) for row in rows]


def _sql_interrupt_running_attempts(
    conn: sqlite3.Connection,
    *,
    run_id: str | None,
    room_id: str | None,
    reason: str,
    now_str: str,
) -> int:
    if run_id is None and room_id is None:
        raise ValueError("Either run_id or room_id must be provided")
    if not _table_exists(conn, "swarm_task_attempts"):
        return 0
    if room_id is not None and not _table_exists(conn, "swarm_runs"):
        return 0
    detail = _normalize_error_detail(reason)
    clauses = ["outcome = 'RUNNING'"]
    params: list[Any] = [now_str, detail]
    if run_id is not None:
        clauses.append("run_id = ?")
        params.append(run_id)
    if room_id is not None:
        clauses.append("run_id IN (SELECT id FROM swarm_runs WHERE room_id = ?)")
        params.append(room_id)
    where_sql = " AND ".join(clauses)
    cur = conn.execute(
        f"""
        UPDATE swarm_task_attempts
        SET outcome = 'INTERRUPTED',
            finished_at = COALESCE(finished_at, ?),
            error_detail = COALESCE(error_detail, ?)
        WHERE {where_sql}
        """,
        params,
    )
    return int(cur.rowcount)


def _sql_list_swarm_controls(
    conn: sqlite3.Connection,
    run_id: str,
    status: str | None = None,
) -> list[dict[str, Any]]:
    if not _table_exists(conn, "swarm_runs") or not _table_exists(conn, "swarm_controls"):
        return []
    if status is None:
        rows = conn.execute(
            "SELECT * FROM swarm_controls WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM swarm_controls WHERE run_id = ? AND status = ? ORDER BY id ASC",
            (run_id, status),
        ).fetchall()
    return [_decode_swarm_control_row(row) for row in rows]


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


def _decode_domain_memory_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = _row_to_dict(row) if isinstance(row, sqlite3.Row) else dict(row)
    data["path_prefixes"] = _decode_json_str_list(data.get("path_prefixes_json"), ["*"])
    return data


def _sql_list_domain_memories(
    conn: sqlite3.Connection,
    kind: Literal["convention", "invariant"] | None,
    room_id: str,
) -> list[dict[str, Any]]:
    if kind is not None and kind not in _DOMAIN_MEMORY_KINDS:
        raise ValueError(f"Invalid domain memory kind: {kind!r}")
    if not _table_exists(conn, "domain_memories"):
        return []
    if kind is None:
        rows = conn.execute(
            """
            SELECT * FROM domain_memories
            WHERE room_id = ?
            ORDER BY last_confirmed_at DESC, id DESC
            """,
            (room_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM domain_memories
            WHERE room_id = ? AND kind = ?
            ORDER BY last_confirmed_at DESC, id DESC
            """,
            (room_id, kind),
        ).fetchall()
    return [_decode_domain_memory_row(row) for row in rows]


def _is_lease_row_live(row: sqlite3.Row, now: datetime) -> bool:
    is_unexpired = _parse_utc(row["expires_at"]) > now
    is_alive = _is_process_alive(int(row["owner_pid"]), row["owner_create_time"])
    return is_unexpired and is_alive


def _is_lease_active_conn(
    conn: sqlite3.Connection,
    room_id: str = "default",
    now_utc: datetime | None = None,
) -> bool:
    """Return whether `room_id` currently holds a live, unexpired lease on `conn`."""
    if not _table_exists(conn, "leases"):
        return False
    row = conn.execute(
        "SELECT owner_pid, owner_create_time, expires_at FROM leases WHERE room_id = ?",
        (room_id,),
    ).fetchone()
    return row is not None and _is_lease_row_live(row, _normalize_utc(now_utc))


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
        with self._read_connection() as conn:
            return _is_lease_active_conn(conn, room_id=room_id, now_utc=now_utc)

    def list_domain_memories(
        self,
        kind: Literal["convention", "invariant"] | None = None,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """List empirical domain memories for `room_id` ordered newest-confirmed first."""
        with self._read_connection() as conn:
            return _sql_list_domain_memories(conn, kind, room_id)

    def get_latest_swarm_run(self, room_id: str = "default") -> dict[str, Any] | None:
        """Return the latest swarm run for `room_id`, or `None` if absent/unmigrated."""
        with self._read_connection() as conn:
            return _sql_get_latest_swarm_run(conn, room_id)

    def get_swarm_run(
        self,
        run_id: str,
        room_id: str = "default",
    ) -> dict[str, Any] | None:
        """Return the swarm run row for `run_id`, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_swarm_run(conn, run_id, room_id)

    def list_swarm_tasks(self, run_id: str) -> list[dict[str, Any]]:
        """List all tasks for `run_id` with decoded list fields."""
        with self._read_connection() as conn:
            return _sql_list_swarm_tasks(conn, run_id)

    def get_swarm_task(
        self,
        task_id: int,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Return a single swarm task with decoded list fields, or `None`."""
        with self._read_connection() as conn:
            return _sql_get_swarm_task(conn, task_id, run_id)

    def list_swarm_task_attempts(
        self,
        run_id: str,
        task_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """List task execution attempts for `run_id` (optionally filtered by `task_id`)."""
        with self._read_connection() as conn:
            return _sql_list_swarm_task_attempts(conn, run_id, task_id)

    def list_swarm_controls(
        self,
        run_id: str,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List control requests for `run_id` with decoded `payload` dicts."""
        with self._read_connection() as conn:
            return _sql_list_swarm_controls(conn, run_id, status)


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

    def is_lease_active(
        self,
        room_id: str = "default",
        now_utc: datetime | None = None,
    ) -> bool:
        """Return whether `room_id` holds a live lease without opening missing/0-byte DBs."""
        if not self.db_path.is_file():
            return False
        try:
            if self.db_path.stat().st_size == 0:
                return False
        except OSError:
            return False
        return super().is_lease_active(room_id=room_id, now_utc=now_utc)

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

    def list_dirty_agent_names(
        self,
        agent_names: list[str] | None = None,
        *,
        include_active_cooldown: bool = False,
        now_utc: datetime | None = None,
        room_id: str = "default",
    ) -> set[str]:
        """Return raw on-disk dirty agent names without clearing active cooldowns by default."""
        target_names = set(agent_names) if agent_names is not None else None
        if target_names is not None and not target_names:
            return set()
        if not self.db_path.is_file():
            return set()
        try:
            if self.db_path.stat().st_size == 0:
                return set()
        except OSError:
            return set()

        now = _normalize_utc(now_utc)
        with self._read_connection() as conn:
            if not _table_exists(conn, "agent_health"):
                return set()
            rows = _sql_list_agent_health(conn, room_id)

        dirty: set[str] = set()
        for row in rows:
            name = str(row["agent_name"])
            if target_names is not None and name not in target_names:
                continue
            status = str(row["status"])
            cooldown_until = row["cooldown_until"]
            last_error = row["last_error"]
            if status == "READY" and cooldown_until is None and last_error is None:
                continue
            if (
                not include_active_cooldown
                and cooldown_until is not None
                and _parse_utc(str(cooldown_until)) > now
            ):
                continue
            dirty.add(name)
        return dirty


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
        reject_if_leased: bool = False,
        auto_migrate: bool = True,
    ) -> Iterator[sqlite3.Connection]:
        """Run a `BEGIN IMMEDIATE` write transaction with optional lease fencing."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            migrated_now = False
            try:
                if lease_token is not None:
                    self.assert_lease_held(conn, lease_token, room_id=room_id)
                elif reject_if_leased and _is_lease_active_conn(conn, room_id=room_id):
                    raise LeaseError(f"Room '{room_id}' is currently leased")
                if auto_migrate:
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
        if ReadOnlyDatabase(self.db_path).is_lease_active():
            raise LeaseError("Room 'default' is currently leased")
        migrated = False
        with self._write_tx(auto_migrate=False, reject_if_leased=True) as conn:
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)
            migrated = _ensure_schema_migrations(conn)
        if migrated:
            with self._migration_lock:
                self._schema_migrated = True

    def ensure_default_room(self) -> None:
        """Insert the default room row if it does not already exist."""
        now_str = _format_utc(_utc_now())
        with self._write_tx(reject_if_leased=True) as conn:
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
        return _is_lease_active_conn(conn, room_id=room_id, now_utc=now)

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
        task_id: int | None = None,
        role: str | None = None,
    ) -> None:
        """Record an active subprocess in `active_processes`."""
        started_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO active_processes (
                    pid, pgid, process_create_time, executable, started_at,
                    room_id, round_no, agent_name, command, task_id, role
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    task_id,
                    role,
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
            if _table_exists(conn, "swarm_runs"):
                conn.execute(
                    "UPDATE swarm_runs SET orchestrator_session_id = NULL WHERE room_id = ?",
                    (room_id,),
                )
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
        *,
        command_prefixes: tuple[str, ...] | None = None,
    ) -> tuple[list[int], bool]:
        """Reap `active_processes` rows, guarding against self-kill and PID reuse."""
        rows = conn.execute(
            "SELECT pid, pgid, process_create_time, command FROM active_processes WHERE room_id = ?",
            (room_id,),
        ).fetchall()
        reaped_pids: list[int] = []
        modified = False
        current_pid = os.getpid()

        for row in rows:
            if command_prefixes is not None:
                cmd = str(row["command"] or "")
                if not any(
                    cmd == pref or (pref.endswith(":") and cmd.startswith(pref))
                    for pref in command_prefixes
                ):
                    continue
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
        *,
        swarm_only: bool = False,
        command_filter: tuple[str, ...] | None = None,
    ) -> list[int]:
        """Reclaim dead leases, reap orphaned processes, and recover interrupted runs."""
        now = _utc_now()
        now_str = _format_utc(now)
        if ReadOnlyDatabase(self.db_path).is_lease_active(room_id=room_id):
            return []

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

            effective_filter = ("swarm", "swarm:") if (swarm_only and command_filter is None) else command_filter
            reaped_pids, proc_modified = self._reap_unowned_processes(
                conn,
                room_id,
                reap_fn,
                command_prefixes=effective_filter,
            )
            modified = modified or proc_modified

            if not swarm_only:
                running_rounds = (
                    conn.execute(
                        "SELECT id, round_no, attempt_no FROM rounds WHERE room_id = ? AND status = 'RUNNING'",
                        (room_id,),
                    ).fetchall()
                    if _table_exists(conn, "rounds")
                    else []
                )
                has_round_deltas = _table_exists(conn, "round_deltas")
                for rnd in running_rounds:
                    has_attempt1_delta = False
                    if int(rnd["attempt_no"]) > 1 and has_round_deltas:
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

                if _table_exists(conn, "worktrees"):
                    wt_cur = conn.execute(
                        "UPDATE worktrees SET status = 'ERROR' WHERE room_id = ? AND status = 'ACTIVE'",
                        (room_id,),
                    )
                    if wt_cur.rowcount > 0:
                        modified = True

            if _table_exists(conn, "swarm_runs"):
                sr_cur = conn.execute(
                    """
                    UPDATE swarm_runs
                    SET status = 'INTERRUPTED',
                        stop_reason = 'Interrupted by process exit / crash recovery',
                        updated_at = ?
                    WHERE room_id = ? AND status IN ('RUNNING', 'PAUSING')
                    """,
                    (now_str, room_id),
                )
                if sr_cur.rowcount > 0:
                    modified = True
                if _table_exists(conn, "swarm_tasks"):
                    st_cur = conn.execute(
                        """
                        UPDATE swarm_tasks
                        SET status = 'INTERRUPTED',
                            verifier_agent = NULL,
                            cross_cli_verified = NULL,
                            updated_at = ?
                        WHERE run_id IN (SELECT id FROM swarm_runs WHERE room_id = ?)
                          AND status IN ('RUNNING', 'VERIFYING')
                        """,
                        (now_str, room_id),
                    )
                    if st_cur.rowcount > 0:
                        modified = True
                if (
                    _sql_interrupt_running_attempts(
                        conn,
                        run_id=None,
                        room_id=room_id,
                        reason="Interrupted by process exit / crash recovery",
                        now_str=now_str,
                    )
                    > 0
                ):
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

    def create_swarm_run(
        self,
        run_id: str,
        goal_md: str,
        base_branch: str,
        base_commit: str,
        integration_branch: str,
        integration_worktree: str,
        orchestrator_agent: str,
        verifier_agent: str,
        max_total_workers: int,
        review_plan: bool,
        *,
        orchestrator_decisions_rev: int = 0,
        orchestrator_model: str = "",
        orchestrator_effort: str = "",
        lease_token: str,
        room_id: str = "default",
    ) -> dict[str, Any]:
        """Insert a new `RUNNING` swarm run under lease fencing and return its row."""
        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            room_row = conn.execute(
                "SELECT id FROM rooms WHERE id = ?",
                (room_id,),
            ).fetchone()
            if room_row is None:
                raise KeyError(f"Room not found: {room_id}")

            conn.execute(
                """
                INSERT INTO swarm_runs (
                    id, room_id, goal_md, base_branch, base_commit,
                    integration_branch, integration_worktree,
                    orchestrator_agent, verifier_agent,
                    orchestrator_session_id, orchestrator_decisions_rev,
                    orchestrator_model, orchestrator_effort,
                    max_total_workers, review_plan, status,
                    cycle_count, no_progress_count, total_tasks, total_llm_turns,
                    started_at, updated_at, finished_at, stop_reason,
                    promoted_at, cleaned_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'RUNNING',
                    0, 0, 0, 0, ?, ?, NULL, NULL, NULL, NULL
                )
                """,
                (
                    run_id,
                    room_id,
                    goal_md,
                    base_branch,
                    base_commit,
                    integration_branch,
                    integration_worktree,
                    orchestrator_agent,
                    verifier_agent,
                    int(orchestrator_decisions_rev),
                    orchestrator_model,
                    orchestrator_effort,
                    int(max_total_workers),
                    1 if review_plan else 0,
                    now_str,
                    now_str,
                ),
            )
            row = conn.execute(
                "SELECT * FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            assert row is not None
            return _decode_swarm_run_row(row)

    def update_swarm_run(
        self,
        run_id: str,
        *,
        lease_token: str,
        room_id: str = "default",
        **fields: Any,
    ) -> dict[str, Any]:
        """Update allowlisted columns on `swarm_runs` under lease fencing."""
        unknown = sorted(set(fields) - _SWARM_RUN_UPDATABLE_FIELDS)
        if unknown:
            raise ValueError(f"Unsupported swarm_runs field(s): {', '.join(unknown)}")
        if "status" in fields and fields["status"] not in _SWARM_RUN_STATUSES:
            raise ValueError(f"Invalid swarm_runs status: {fields['status']!r}")

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            if not fields:
                row = conn.execute(
                    "SELECT * FROM swarm_runs WHERE id = ? AND room_id = ?",
                    (run_id, room_id),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Swarm run not found: {run_id}")
                return _decode_swarm_run_row(row)

            assignments: dict[str, Any] = dict(fields)
            if "review_plan" in assignments:
                assignments["review_plan"] = 1 if assignments["review_plan"] else 0
            if "stop_reason" in assignments and isinstance(assignments["stop_reason"], str):
                assignments["stop_reason"] = _redact_text(assignments["stop_reason"])
            assignments.setdefault("updated_at", _format_utc(_utc_now()))

            cols = list(assignments.keys())
            set_clause = ", ".join(f"{col} = ?" for col in cols)
            params = [assignments[col] for col in cols] + [run_id, room_id]
            cur = conn.execute(
                f"UPDATE swarm_runs SET {set_clause} WHERE id = ? AND room_id = ?",
                params,
            )
            if cur.rowcount == 0:
                raise KeyError(f"Swarm run not found: {run_id}")
            row = conn.execute(
                "SELECT * FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            assert row is not None
            return _decode_swarm_run_row(row)

    @staticmethod
    def _get_max_swarm_attempt_no(conn: sqlite3.Connection, task_id: int) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(attempt_no), 0) AS max_att FROM swarm_task_attempts WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return int(row["max_att"]) if row is not None else 0

    @staticmethod
    def _is_swarm_scope_widened(
        existing_row: sqlite3.Row,
        assignments: dict[str, Any],
        old_status: str,
        target_status: str,
    ) -> bool:
        editable = ("QUEUED", "REDO", "UNFINISHED", "INTERRUPTED")
        if (
            "allowed_paths_json" not in assignments
            or old_status not in editable
            or target_status not in editable
        ):
            return False
        old_paths = frozenset(_decode_json_str_list(existing_row["allowed_paths_json"], ["*"]))
        new_paths = frozenset(_decode_json_str_list(assignments["allowed_paths_json"], ["*"]))
        return old_paths != new_paths

    def upsert_swarm_tasks(
        self,
        run_id: str,
        new_tasks: list[dict[str, Any]],
        updates: list[dict[str, Any]],
        *,
        lease_token: str,
        feedback_max_chars: int = 1500,
        room_id: str = "default",
    ) -> list[dict[str, Any]]:
        """Insert new tasks, apply bounded updates, refresh `total_tasks`, and return affected rows."""
        now_str = _format_utc(_utc_now())
        max_fb = max(0, int(feedback_max_chars))
        affected_ids: set[int] = set()

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            run_row = conn.execute(
                "SELECT id FROM swarm_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                raise KeyError(f"Swarm run not found: {run_id}")

            for task in new_tasks:
                task_key = str(task["task_key"] if "task_key" in task else task["key"])
                raw_status = task.get("status")
                status = str(raw_status) if raw_status is not None else "QUEUED"
                if status not in _SWARM_TASK_STATUSES:
                    raise ValueError(f"Invalid swarm task status: {status!r}")
                raw_paths = task.get("allowed_paths")
                allowed_paths = ["*"] if raw_paths is None else raw_paths
                raw_notes = task.get("notes")
                last_feedback: str | None = None
                if raw_notes is not None:
                    last_feedback = (_redact_text(str(raw_notes)) or "")[:max_fb]
                raw_priority = task.get("priority")
                priority = int(raw_priority) if raw_priority is not None else 100
                raw_desc = task.get("description")
                description = str(raw_desc) if raw_desc is not None else ""

                cur = conn.execute(
                    """
                    INSERT INTO swarm_tasks (
                        run_id, task_key, priority, title, description,
                        acceptance_criteria_json, allowed_paths_json, depends_on_json,
                        preferred_agent, status, last_feedback, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        task_key,
                        priority,
                        str(task["title"]),
                        description,
                        json.dumps([str(x) for x in (task.get("acceptance_criteria") or [])]),
                        json.dumps([str(x) for x in allowed_paths]),
                        json.dumps([str(x) for x in (task.get("depends_on") or [])]),
                        task.get("preferred_agent"),
                        status,
                        last_feedback,
                        now_str,
                        now_str,
                    ),
                )
                assert cur.lastrowid is not None
                affected_ids.add(int(cur.lastrowid))

            for upd in updates:
                unknown = sorted(set(upd.keys()) - _SWARM_UPSERT_UPDATE_KEYS)
                if unknown:
                    raise ValueError(f"Unsupported task update key(s): {', '.join(unknown)}")
                task_key = str(upd["task_key"] if "task_key" in upd else upd["key"])
                existing = conn.execute(
                    "SELECT id, status, allowed_paths_json FROM swarm_tasks WHERE run_id = ? AND task_key = ?",
                    (run_id, task_key),
                ).fetchone()
                if existing is None:
                    raise KeyError(f"Task '{task_key}' not found in swarm run '{run_id}'")
                task_id = int(existing["id"])
                old_status = str(existing["status"])

                assignments: dict[str, Any] = {}
                if upd.get("status") is not None:
                    new_status = str(upd["status"])
                    if new_status not in _SWARM_TASK_STATUSES:
                        raise ValueError(f"Invalid swarm task status: {new_status!r}")
                    assignments["status"] = new_status
                for str_col in ("title", "description"):
                    if upd.get(str_col) is not None:
                        assignments[str_col] = str(upd[str_col])
                if upd.get("priority") is not None:
                    assignments["priority"] = int(upd["priority"])
                for list_key, json_col in _SWARM_TASK_LIST_FIELDS.items():
                    if upd.get(list_key) is not None:
                        assignments[json_col] = json.dumps([str(x) for x in upd[list_key]])
                if "preferred_agent" in upd:
                    assignments["preferred_agent"] = upd["preferred_agent"]
                if upd.get("notes") is not None:
                    assignments["last_feedback"] = (_redact_text(str(upd["notes"])) or "")[:max_fb]

                target_status = str(assignments.get("status", old_status))
                if self._is_swarm_scope_widened(existing, assignments, old_status, target_status):
                    assignments["retry_count"] = 0
                    assignments["remediated_after_attempt_no"] = self._get_max_swarm_attempt_no(
                        conn, task_id
                    )
                    assignments["verifier_agent"] = None
                    assignments["cross_cli_verified"] = None
                elif target_status == "QUEUED":
                    assignments["verifier_agent"] = None
                    assignments["cross_cli_verified"] = None
                    if old_status == "UNFINISHED":
                        assignments["retry_count"] = 0
                elif target_status == "CANCELLED" and old_status in (
                    "QUEUED",
                    "RUNNING",
                    "VERIFYING",
                    "INTERRUPTED",
                ):
                    assignments["verifier_agent"] = None
                    assignments["cross_cli_verified"] = None

                assignments["updated_at"] = now_str

                cols = list(assignments.keys())
                set_clause = ", ".join(f"{col} = ?" for col in cols)
                params = [assignments[col] for col in cols] + [task_id]
                conn.execute(f"UPDATE swarm_tasks SET {set_clause} WHERE id = ?", params)
                affected_ids.add(task_id)

            conn.execute(
                """
                UPDATE swarm_runs
                SET total_tasks = (SELECT COUNT(*) FROM swarm_tasks WHERE run_id = ?),
                    updated_at = ?
                WHERE id = ?
                """,
                (run_id, now_str, run_id),
            )

            if not affected_ids:
                return []
            ordered_ids = sorted(affected_ids)
            placeholders = ", ".join("?" for _ in ordered_ids)
            rows = conn.execute(
                f"SELECT * FROM swarm_tasks WHERE run_id = ? AND id IN ({placeholders}) ORDER BY id ASC",
                [run_id, *ordered_ids],
            ).fetchall()
            return [_decode_swarm_task_row(row) for row in rows]

    def update_swarm_task(
        self,
        task_id: int,
        *,
        lease_token: str,
        room_id: str = "default",
        remediate: bool = False,
        **fields: Any,
    ) -> dict[str, Any]:
        """Update allowlisted columns on a `swarm_tasks` row under lease fencing."""
        assignments: dict[str, Any] = {}
        for key, value in fields.items():
            if key in _SWARM_TASK_LIST_FIELDS:
                json_col = _SWARM_TASK_LIST_FIELDS[key]
                if json_col in fields:
                    raise ValueError(f"Cannot pass both '{key}' and '{json_col}'")
                assignments[json_col] = json.dumps([str(x) for x in value])
            elif key in _SWARM_TASK_UPDATABLE_FIELDS:
                assignments[key] = value
            else:
                raise ValueError(f"Unsupported swarm_tasks field: {key}")

        if "status" in assignments and assignments["status"] not in _SWARM_TASK_STATUSES:
            raise ValueError(f"Invalid swarm task status: {assignments['status']!r}")
        if "last_feedback" in assignments and isinstance(assignments["last_feedback"], str):
            assignments["last_feedback"] = _redact_text(assignments["last_feedback"])
        if "handoff_md" in assignments and isinstance(assignments["handoff_md"], str):
            assignments["handoff_md"] = _redact_text(assignments["handoff_md"])
        if "cross_cli_verified" in assignments and isinstance(assignments["cross_cli_verified"], bool):
            assignments["cross_cli_verified"] = 1 if assignments["cross_cli_verified"] else 0

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            if not assignments:
                row = conn.execute("SELECT * FROM swarm_tasks WHERE id = ?", (task_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Swarm task not found: {task_id}")
                return _decode_swarm_task_row(row)

            existing = conn.execute(
                "SELECT id, status, allowed_paths_json FROM swarm_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"Swarm task not found: {task_id}")

            old_status = str(existing["status"])
            target_status = str(assignments.get("status", old_status))
            widened = self._is_swarm_scope_widened(
                existing, assignments, old_status, target_status
            )
            explicit_remediate = bool(
                remediate
                and target_status == "QUEUED"
                and old_status
                in ("REDO", "UNFINISHED", "INTERRUPTED", "INVALID", "CANCELLED")
            )
            if widened or explicit_remediate:
                assignments["retry_count"] = 0
                assignments["remediated_after_attempt_no"] = self._get_max_swarm_attempt_no(
                    conn, task_id
                )
                assignments.setdefault("verifier_agent", None)
                assignments.setdefault("cross_cli_verified", None)
            elif target_status in ("QUEUED", "RUNNING", "INTERRUPTED") or (
                target_status == "CANCELLED"
                and old_status in ("QUEUED", "RUNNING", "VERIFYING", "INTERRUPTED")
            ):
                assignments.setdefault("verifier_agent", None)
                assignments.setdefault("cross_cli_verified", None)

            assignments.setdefault("updated_at", _format_utc(_utc_now()))
            cols = list(assignments.keys())
            set_clause = ", ".join(f"{col} = ?" for col in cols)
            params = [assignments[col] for col in cols] + [task_id]
            cur = conn.execute(f"UPDATE swarm_tasks SET {set_clause} WHERE id = ?", params)
            if cur.rowcount == 0:
                raise KeyError(f"Swarm task not found: {task_id}")
            row = conn.execute("SELECT * FROM swarm_tasks WHERE id = ?", (task_id,)).fetchone()
            assert row is not None
            return _decode_swarm_task_row(row)

    def create_swarm_attempt(
        self,
        task_id: int,
        run_id: str,
        attempt_no: int,
        worker_agent: str,
        start_commit: str,
        worktree_path: str | None = None,
        *,
        tier1_checks_configured: bool = False,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Create a `RUNNING` swarm task attempt row and return its ID."""
        started_at = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                """
                INSERT INTO swarm_task_attempts (
                    task_id, run_id, attempt_no, worker_agent, worktree_path,
                    start_commit, tier1_checks_configured, outcome, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?)
                """,
                (
                    task_id,
                    run_id,
                    int(attempt_no),
                    worker_agent,
                    worktree_path,
                    start_commit,
                    1 if tier1_checks_configured else 0,
                    started_at,
                ),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def create_failed_swarm_attempt(
        self,
        *,
        task_id: int,
        run_id: str,
        worker_agent: str,
        start_commit: str = "",
        error_detail: str,
        outcome: str = "ERROR",
        tier1_status: str = "SKIPPED",
        worktree_path: str | None = None,
        tier1_checks_configured: bool = False,
        attempt_no: int | None = None,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Atomically record a pre-attempt or immediate failed swarm task attempt."""
        started_at = _format_utc(_utc_now())
        normalized_detail = _normalize_error_detail(error_detail)
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            resolved_attempt_no = attempt_no
            if resolved_attempt_no is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM swarm_task_attempts WHERE run_id = ? AND task_id = ?",
                    (run_id, int(task_id)),
                ).fetchone()
                assert row is not None
                resolved_attempt_no = int(row[0])
            else:
                resolved_attempt_no = int(resolved_attempt_no)
            cur = conn.execute(
                """
                INSERT INTO swarm_task_attempts (
                    task_id, run_id, attempt_no, worker_agent, worktree_path,
                    start_commit, tier1_checks_configured, tier1_status,
                    outcome, error_detail, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(task_id),
                    run_id,
                    resolved_attempt_no,
                    worker_agent,
                    worktree_path,
                    start_commit,
                    1 if tier1_checks_configured else 0,
                    tier1_status,
                    outcome,
                    normalized_detail,
                    started_at,
                    started_at,
                ),
            )
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def finish_swarm_attempt(
        self,
        attempt_id: int,
        *,
        lease_token: str,
        outcome: str,
        verifier_agent: str | None = None,
        tier1_checks_configured: bool | None = None,
        tier1_status: str | None = None,
        tier1_summary: str | None = None,
        tier1_failures_json: str | None = None,
        tier2_verdict: str | None = None,
        tier2_summary: str | None = None,
        verdict_json: str | None = None,
        diff_path: str | None = None,
        error_detail: str | None = None,
        room_id: str = "default",
    ) -> None:
        """Finalize a swarm task attempt with redacted verification diagnostics."""
        finished_at = _format_utc(_utc_now())
        assignments: dict[str, Any] = {
            "outcome": outcome,
            "finished_at": finished_at,
        }
        if verifier_agent is not None:
            assignments["verifier_agent"] = verifier_agent
        if tier1_checks_configured is not None:
            assignments["tier1_checks_configured"] = 1 if tier1_checks_configured else 0
        if tier1_status is not None:
            assignments["tier1_status"] = tier1_status
        if tier1_summary is not None:
            assignments["tier1_summary"] = _redact_text(tier1_summary)
        if tier1_failures_json is not None:
            assignments["tier1_failures_json"] = _redact_text(tier1_failures_json)
        if tier2_verdict is not None:
            assignments["tier2_verdict"] = tier2_verdict
        if tier2_summary is not None:
            assignments["tier2_summary"] = _redact_text(tier2_summary)
        if verdict_json is not None:
            assignments["verdict_json"] = _redact_text(verdict_json)
        if diff_path is not None:
            assignments["diff_path"] = diff_path
        if outcome == "OK":
            assignments["error_detail"] = None
        elif error_detail is not None:
            assignments["error_detail"] = _normalize_error_detail(error_detail)

        cols = list(assignments.keys())
        set_clause = ", ".join(f"{col} = ?" for col in cols)
        params = [assignments[col] for col in cols] + [attempt_id]
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                f"UPDATE swarm_task_attempts SET {set_clause} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                raise KeyError(f"Swarm attempt not found: {attempt_id}")

    def finalize_swarm_task_merge(
        self,
        *,
        run_id: str,
        task_id: int,
        attempt_id: int,
        merged_base_commit: str,
        merged_commit: str,
        handoff_md: str,
        tier1_status: str,
        tier1_summary: str,
        verifier_agent: str | None,
        cross_cli_verified: bool | None,
        tier2_summary: str | None,
        diff_path: str | None,
        lease_token: str,
        verdict_json: str | None = None,
        last_feedback: str | None = None,
        room_id: str = "default",
    ) -> bool:
        """Atomically finalize attempt + task as `FINISHED` iff run is active and task is `VERIFYING`."""
        now_str = _format_utc(_utc_now())
        redacted_handoff = _redact_text(handoff_md) if handoff_md is not None else ""
        redacted_t1 = _redact_text(tier1_summary)
        redacted_t2 = _redact_text(tier2_summary)
        redacted_verdict_json = _redact_text(verdict_json)
        fb_source = tier2_summary if last_feedback is None else last_feedback
        redacted_fb = _redact_text(fb_source)
        cross_val = None if cross_cli_verified is None else (1 if cross_cli_verified else 0)

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            run_row = conn.execute(
                "SELECT status FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            if run_row is None or str(run_row["status"]) not in ("RUNNING", "PAUSING"):
                return False

            task_row = conn.execute(
                "SELECT status FROM swarm_tasks WHERE id = ? AND run_id = ?",
                (int(task_id), run_id),
            ).fetchone()
            if task_row is None or str(task_row["status"]) != "VERIFYING":
                return False

            att_cur = conn.execute(
                """
                UPDATE swarm_task_attempts
                SET outcome = 'OK',
                    finished_at = ?,
                    verifier_agent = ?,
                    tier1_status = ?,
                    tier1_summary = ?,
                    tier2_verdict = 'FINISHED',
                    tier2_summary = ?,
                    verdict_json = COALESCE(?, verdict_json),
                    diff_path = ?,
                    error_detail = NULL
                WHERE id = ? AND task_id = ? AND run_id = ?
                """,
                (
                    now_str,
                    verifier_agent,
                    tier1_status,
                    redacted_t1,
                    redacted_t2,
                    redacted_verdict_json,
                    diff_path,
                    int(attempt_id),
                    int(task_id),
                    run_id,
                ),
            )
            if att_cur.rowcount == 0:
                raise KeyError(f"Swarm attempt not found: {attempt_id}")

            task_cur = conn.execute(
                """
                UPDATE swarm_tasks
                SET status = 'FINISHED',
                    handoff_md = ?,
                    merged_base_commit = ?,
                    merged_commit = ?,
                    last_diff_path = ?,
                    verifier_agent = ?,
                    cross_cli_verified = ?,
                    last_feedback = ?,
                    updated_at = ?
                WHERE id = ? AND run_id = ? AND status = 'VERIFYING'
                """,
                (
                    redacted_handoff,
                    merged_base_commit,
                    merged_commit,
                    diff_path,
                    verifier_agent,
                    cross_val,
                    redacted_fb,
                    now_str,
                    int(task_id),
                    run_id,
                ),
            )
            return task_cur.rowcount > 0

    def _insert_swarm_control(
        self,
        conn: sqlite3.Connection,
        *,
        room_id: str,
        run_id: str,
        task_id: int | None,
        command: str,
        payload: dict[str, Any] | None,
        status: str,
        created_at: str,
        applied_at: str | None = None,
        error_detail: str | None = None,
    ) -> dict[str, Any]:
        payload_json = json.dumps(payload if payload is not None else {})
        cur = conn.execute(
            """
            INSERT INTO swarm_controls (
                room_id, run_id, task_id, command, payload_json,
                status, error_detail, created_at, applied_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                run_id,
                task_id,
                command,
                payload_json,
                status,
                _redact_text(error_detail),
                created_at,
                applied_at,
            ),
        )
        assert cur.lastrowid is not None
        row = conn.execute(
            "SELECT * FROM swarm_controls WHERE id = ?",
            (int(cur.lastrowid),),
        ).fetchone()
        assert row is not None
        return _decode_swarm_control_row(row)

    def submit_swarm_control(
        self,
        run_id: str,
        command: str,
        *,
        task_id: int | None = None,
        payload: dict[str, Any] | None = None,
        room_id: str = "default",
    ) -> tuple[bool, int | None, dict[str, Any]]:
        """Atomically enqueue or pre-check a swarm control against the live lease-x-status matrix."""
        if command not in _SWARM_CONTROL_COMMANDS:
            raise ValueError(f"Invalid swarm control command: {command!r}")

        now = _utc_now()
        now_str = _format_utc(now)

        with self._write_tx() as conn:
            if not _table_exists(conn, "swarm_runs"):
                raise KeyError(f"Unknown swarm run: {run_id}")

            raw_run = conn.execute(
                "SELECT * FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            if raw_run is None:
                raise KeyError(f"Unknown swarm run: {run_id}")

            run_row = _row_to_dict(raw_run)
            run_status = str(run_row["status"])
            if run_status in ("COMPLETED", "FAILED", "CANCELLED"):
                raise ValueError(f"Swarm run {run_id} is terminal ({run_status})")

            lease_row = conn.execute(
                "SELECT owner_pid, owner_create_time, command, expires_at FROM leases WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            lease_live = lease_row is not None and _is_lease_row_live(lease_row, now)

            if lease_live:
                lease_cmd = str(lease_row["command"])
                if lease_cmd != "swarm":
                    raise LeaseError(f"Room lease is currently held by '{lease_cmd}'")
                if run_status == "PAUSED":
                    raise LeaseError("Swarm run is shutting down to PAUSED; retry once idle")
                if run_status not in ("RUNNING", "PAUSING"):
                    raise LeaseError(f"Swarm run is {run_status}; retry once ready")

                if command == "PAUSE":
                    conn.execute(
                        "UPDATE swarm_runs SET status = 'PAUSING', updated_at = ? WHERE id = ? AND room_id = ?",
                        (now_str, run_id, room_id),
                    )
                    ctrl_row = self._insert_swarm_control(
                        conn,
                        room_id=room_id,
                        run_id=run_id,
                        task_id=task_id,
                        command="PAUSE",
                        payload=payload,
                        status="PENDING",
                        created_at=now_str,
                    )
                    return True, int(ctrl_row["id"]), ctrl_row

                if command == "RESUME":
                    if run_status == "RUNNING":
                        raise LeaseError("Swarm run is already RUNNING")
                    conn.execute(
                        "UPDATE swarm_runs SET status = 'RUNNING', updated_at = ? WHERE id = ? AND room_id = ?",
                        (now_str, run_id, room_id),
                    )
                    conn.execute(
                        """
                        UPDATE swarm_controls
                        SET status = 'APPLIED',
                            error_detail = 'Superseded by RESUME',
                            applied_at = COALESCE(applied_at, ?)
                        WHERE run_id = ? AND room_id = ? AND command = 'PAUSE' AND status = 'PENDING'
                        """,
                        (now_str, run_id, room_id),
                    )
                    ctrl_row = self._insert_swarm_control(
                        conn,
                        room_id=room_id,
                        run_id=run_id,
                        task_id=task_id,
                        command="RESUME",
                        payload=payload,
                        status="APPLIED",
                        created_at=now_str,
                        applied_at=now_str,
                    )
                    return True, int(ctrl_row["id"]), ctrl_row

                ctrl_row = self._insert_swarm_control(
                    conn,
                    room_id=room_id,
                    run_id=run_id,
                    task_id=task_id,
                    command=command,
                    payload=payload,
                    status="PENDING",
                    created_at=now_str,
                )
                return True, int(ctrl_row["id"]), ctrl_row

            if run_status in ("RUNNING", "PAUSING"):
                raise LeaseError(
                    "Swarm coordinator appears crashed (no live lease); run 'rika swarm resume' first"
                )

            if command in ("PAUSE", "PAUSE_IMMEDIATE"):
                raise ValueError(f"Cannot pause swarm while status is {run_status}")
            if command == "RESUME":
                raise ValueError("Use resume_swarm when coordinator is paused/interrupted")

            return False, None, run_row

    def record_applied_swarm_control(
        self,
        run_id: str,
        command: str,
        *,
        task_id: int | None = None,
        payload: dict[str, Any] | None = None,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Record an immediately applied swarm control row under lease fencing."""
        if command not in _SWARM_CONTROL_COMMANDS:
            raise ValueError(f"Invalid swarm control command: {command!r}")
        now_str = _format_utc(_utc_now())
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            ctrl_row = self._insert_swarm_control(
                conn,
                room_id=room_id,
                run_id=run_id,
                task_id=task_id,
                command=command,
                payload=payload,
                status="APPLIED",
                created_at=now_str,
                applied_at=now_str,
            )
            return int(ctrl_row["id"])

    def list_pending_swarm_controls(self, run_id: str) -> list[dict[str, Any]]:
        """List `PENDING` control rows for `run_id` ordered by `id ASC`."""
        return self.list_swarm_controls(run_id, status="PENDING")

    def resolve_swarm_control(
        self,
        control_id: int,
        status: Literal["APPLIED", "REJECTED"],
        *,
        error_detail: str | None = None,
        lease_token: str,
        room_id: str = "default",
    ) -> None:
        """Resolve a swarm control row as `APPLIED` or `REJECTED` under lease fencing."""
        if status not in ("APPLIED", "REJECTED"):
            raise ValueError(f"Invalid control resolution status: {status!r}")
        now_str = _format_utc(_utc_now())
        redacted_detail = _redact_text(error_detail)
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            cur = conn.execute(
                """
                UPDATE swarm_controls
                SET status = ?, error_detail = ?, applied_at = COALESCE(applied_at, ?)
                WHERE id = ?
                """,
                (status, redacted_detail, now_str, control_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Swarm control not found: {control_id}")

    def finalize_swarm_run_if_no_pending_controls(
        self,
        run_id: str,
        *,
        status: str,
        stop_reason: str | None,
        lease_token: str,
        room_id: str = "default",
    ) -> bool:
        """Atomically finalize `swarm_runs` iff no `PENDING` controls remain for `run_id`."""
        if status not in _SWARM_RUN_STATUSES:
            raise ValueError(f"Invalid swarm_runs status: {status!r}")
        now_str = _format_utc(_utc_now())
        redacted_reason = _redact_text(stop_reason)
        finished_at = now_str if status in ("COMPLETED", "FAILED", "CANCELLED") else None

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            run_row = conn.execute(
                "SELECT id, status FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            if run_row is None:
                raise KeyError(f"Swarm run not found: {run_id}")
            if status == "COMPLETED" and str(run_row["status"]) == "PAUSING":
                return False

            pending = conn.execute(
                "SELECT 1 FROM swarm_controls WHERE run_id = ? AND status = 'PENDING' LIMIT 1",
                (run_id,),
            ).fetchone()
            if pending is not None:
                return False

            conn.execute(
                """
                UPDATE swarm_runs
                SET status = ?, stop_reason = ?, updated_at = ?, finished_at = ?
                WHERE id = ? AND room_id = ?
                """,
                (status, redacted_reason, now_str, finished_at, run_id, room_id),
            )
            return True

    def clear_self_swarm_lease(self, room_id: str = "default") -> bool:
        """Clear a `'swarm'` lease owned by the current PID (e.g. shutdown timeout fallback)."""
        with self._write_tx() as conn:
            cur = conn.execute(
                "DELETE FROM leases WHERE room_id = ? AND command = 'swarm' AND owner_pid = ?",
                (room_id, os.getpid()),
            )
            return cur.rowcount > 0

    def recover_aborted_swarm_run(
        self,
        run_id: str,
        *,
        status: Literal["INTERRUPTED", "FAILED"] = "INTERRUPTED",
        stop_reason: str,
        lease_token: str | None = None,
        log_error: bool = False,
        room_id: str = "default",
    ) -> bool:
        """Mark a non-terminal `RUNNING`/`PAUSING` run and active tasks/attempts aborted."""
        if status not in ("INTERRUPTED", "FAILED"):
            raise ValueError(f"Invalid recovery status: {status!r}")
        now_str = _format_utc(_utc_now())
        redacted_reason = _redact_text(stop_reason)
        finished_at = now_str if status == "FAILED" else None

        def _apply(conn: sqlite3.Connection) -> bool:
            if not _table_exists(conn, "swarm_runs"):
                return False
            row = conn.execute(
                "SELECT status FROM swarm_runs WHERE id = ? AND room_id = ?",
                (run_id, room_id),
            ).fetchone()
            if row is None or str(row["status"]) not in ("RUNNING", "PAUSING"):
                return False

            if _table_exists(conn, "swarm_tasks"):
                conn.execute(
                    """
                    UPDATE swarm_tasks
                    SET status = 'INTERRUPTED',
                        verifier_agent = NULL,
                        cross_cli_verified = NULL,
                        updated_at = ?
                    WHERE run_id = ? AND status IN ('RUNNING', 'VERIFYING')
                    """,
                    (now_str, run_id),
                )
            _sql_interrupt_running_attempts(
                conn,
                run_id=run_id,
                room_id=room_id,
                reason=stop_reason,
                now_str=now_str,
            )
            conn.execute(
                """
                UPDATE swarm_runs
                SET status = ?, stop_reason = ?, updated_at = ?, finished_at = COALESCE(?, finished_at)
                WHERE id = ? AND room_id = ? AND status IN ('RUNNING', 'PAUSING')
                """,
                (status, redacted_reason, now_str, finished_at, run_id, room_id),
            )
            if log_error and _table_exists(conn, "events"):
                room_row = conn.execute(
                    "SELECT current_round FROM rooms WHERE id = ?",
                    (room_id,),
                ).fetchone()
                cur_round = int(room_row["current_round"]) if room_row is not None else 0
                conn.execute(
                    """
                    INSERT INTO events (
                        room_id, round_no, author, type, summary_md, created_at
                    ) VALUES (?, ?, 'rika', 'TURN_ERROR', ?, ?)
                    """,
                    (room_id, cur_round, redacted_reason, now_str),
                )
            return True

        if lease_token is not None:
            try:
                with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
                    return _apply(conn)
            except LeaseError:
                pass
        with self._write_tx(room_id=room_id) as conn:
            return _apply(conn)

    def _evict_domain_memories(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        keep_id: int,
    ) -> None:
        """Enforce room memory caps (`invariant <= 24`, total `<= 40` keeping `>= 16` conventions)."""
        inv_rows = conn.execute(
            """
            SELECT id FROM domain_memories
            WHERE room_id = ? AND kind = 'invariant'
            ORDER BY last_confirmed_at ASC, id ASC
            """,
            (room_id,),
        ).fetchall()
        inv_excess = len(inv_rows) - _MAX_INVARIANT_MEMORIES_PER_ROOM
        if inv_excess > 0:
            to_delete = [
                int(row["id"])
                for row in inv_rows
                if int(row["id"]) != keep_id
            ][:inv_excess]
            for del_id in to_delete:
                conn.execute("DELETE FROM domain_memories WHERE id = ?", (del_id,))

        all_rows = conn.execute(
            """
            SELECT id, kind FROM domain_memories
            WHERE room_id = ?
            ORDER BY last_confirmed_at ASC, id ASC
            """,
            (room_id,),
        ).fetchall()
        total = len(all_rows)
        if total <= _MAX_DOMAIN_MEMORIES_PER_ROOM:
            return
        convention_count = sum(1 for row in all_rows if row["kind"] == "convention")
        for row in all_rows:
            if total <= _MAX_DOMAIN_MEMORIES_PER_ROOM:
                break
            row_id = int(row["id"])
            if row_id == keep_id:
                continue
            if row["kind"] == "convention":
                if convention_count <= _RESERVED_CONVENTION_SLOTS:
                    continue
                convention_count -= 1
            conn.execute("DELETE FROM domain_memories WHERE id = ?", (row_id,))
            total -= 1

    def upsert_domain_memory(
        self,
        *,
        kind: Literal["convention", "invariant"],
        title: str,
        body: str,
        path_prefixes: list[str],
        source_ref: str = "",
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Upsert a scoped empirical domain memory under lease fencing and enforce slot caps."""
        if kind not in _DOMAIN_MEMORY_KINDS:
            raise ValueError(f"Invalid domain memory kind: {kind!r}")

        from rika.compiler import _sanitize_payload
        from rika.swarm_schemas import validate_allowed_paths

        normalized_prefixes = sorted(validate_allowed_paths(path_prefixes), key=str.casefold)
        clean_title = _sanitize_payload(title).strip()
        clean_body = _sanitize_payload(body).strip()
        clean_source_ref = _sanitize_payload(source_ref).strip()
        if not clean_title or clean_title == "[REDACTED]":
            raise ValueError("Domain memory title cannot be empty or purely redacted")
        if not clean_body or clean_body == "[REDACTED]":
            raise ValueError("Domain memory body cannot be empty or purely redacted")

        collapsed_title = " ".join(clean_title.split()).casefold()
        sorted_folded_prefixes = [prefix.casefold() for prefix in normalized_prefixes]
        key_payload = json.dumps(
            [kind, sorted_folded_prefixes, collapsed_title],
            separators=(",", ":"),
            ensure_ascii=False,
        )
        memory_key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:32]
        prefixes_json = json.dumps(normalized_prefixes)
        now_str = _format_utc(_utc_now())

        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            conn.execute(
                """
                INSERT INTO domain_memories (
                    room_id, memory_key, kind, title, body, path_prefixes_json,
                    source_ref, hit_count, created_at, last_confirmed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(room_id, memory_key) DO UPDATE SET
                    title = excluded.title,
                    body = excluded.body,
                    path_prefixes_json = excluded.path_prefixes_json,
                    source_ref = excluded.source_ref,
                    hit_count = domain_memories.hit_count + 1,
                    last_confirmed_at = excluded.last_confirmed_at
                """,
                (
                    room_id,
                    memory_key,
                    kind,
                    clean_title,
                    clean_body,
                    prefixes_json,
                    clean_source_ref,
                    now_str,
                    now_str,
                ),
            )
            row = conn.execute(
                "SELECT id FROM domain_memories WHERE room_id = ? AND memory_key = ?",
                (room_id, memory_key),
            ).fetchone()
            assert row is not None
            memory_id = int(row["id"])
            self._evict_domain_memories(conn, room_id, memory_id)
            return memory_id

    def clear_domain_memories(
        self,
        *,
        memory_id: int | None = None,
        lease_token: str,
        room_id: str = "default",
    ) -> int:
        """Delete one domain memory row (`KeyError` if absent) or all room memories under lease."""
        with self._write_tx(lease_token=lease_token, room_id=room_id) as conn:
            if memory_id is not None:
                cur = conn.execute(
                    "DELETE FROM domain_memories WHERE room_id = ? AND id = ?",
                    (room_id, int(memory_id)),
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Domain memory not found: {memory_id}")
                return int(cur.rowcount)
            cur = conn.execute(
                "DELETE FROM domain_memories WHERE room_id = ?",
                (room_id,),
            )
            return int(cur.rowcount)
