"""Tests for Rika SQLite WAL state engine, leases, health, and startup recovery."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import pytest

from rika.db import Database, LeaseError


def _setup_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    return db


def test_pragmas_wal_and_foreign_keys(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO agent_health (room_id, agent_name, status, updated_at)
                VALUES ('nonexistent', 'agy', 'READY', '2026-01-01T00:00:00Z')
                """
            )


def test_pragmas_set_busy_timeout_before_wal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[str] = []
    orig_connect = sqlite3.connect

    class _RecordingConnection(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)

    def _wrapped_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        kwargs["factory"] = _RecordingConnection
        return orig_connect(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sqlite3, "connect", _wrapped_connect)
    db = Database(tmp_path / "state.sqlite")
    with db.connect():
        pass

    busy_idx = executed.index("PRAGMA busy_timeout=5000")
    wal_idx = executed.index("PRAGMA journal_mode=WAL")
    assert busy_idx < wal_idx


def test_schema_and_default_room(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    db.ensure_default_room()  # idempotent

    room = db.get_room()
    assert room["id"] == "default"
    assert room["phase"] == "INIT"
    assert room["status"] == "IDLE"
    assert room["current_round"] == 0
    assert room["decisions_rev"] == 0

    with pytest.raises(KeyError):
        db.get_room("missing")


def test_lease_acquire_fence_and_stale_reclaim(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", owner_pid=99999999, owner_create_time=1.0, ttl_sec=60)
    tok2 = db.acquire_lease("critique", owner_pid=os.getpid(), owner_create_time=None, ttl_sec=60)
    assert tok2 != tok

    with db.connect() as conn:
        with pytest.raises(LeaseError):
            db.assert_lease_held(conn, tok)
        db.assert_lease_held(conn, tok2)

    # Active live lease blocks another acquire
    with pytest.raises(LeaseError):
        db.acquire_lease("lock", owner_pid=os.getpid(), owner_create_time=None, ttl_sec=60)

    # Renew works for active token, fails for stale token
    db.renew_lease(tok2, ttl_sec=120)
    with pytest.raises(LeaseError):
        db.renew_lease(tok, ttl_sec=60)

    # Release fails for wrong token, succeeds for active token
    with pytest.raises(LeaseError):
        db.release_lease(tok)
    db.release_lease(tok2)

    with db.connect() as conn:
        with pytest.raises(LeaseError):
            db.assert_lease_held(conn, tok2)


def test_lease_expired_is_reclaimable_and_fences_mutations(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    create_time = psutil.Process(os.getpid()).create_time()
    expired_tok = db.acquire_lease(
        "council", owner_pid=os.getpid(), owner_create_time=create_time, ttl_sec=-5
    )

    with pytest.raises(LeaseError):
        db.log_event(
            round_no=1,
            author="rika",
            event_type="TURN_ERROR",
            summary_md="should fail",
            lease_token=expired_tok,
        )

    fresh_tok = db.acquire_lease(
        "critique", owner_pid=os.getpid(), owner_create_time=create_time, ttl_sec=60
    )
    assert fresh_tok != expired_tok
    seq = db.log_event(
        round_no=1,
        author="rika",
        event_type="ROUND_COMPILED",
        summary_md="ok",
        lease_token=fresh_tok,
    )
    assert seq == 1


def test_cooldown_survives_session_archival_and_expires(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    now = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    cooldown_until = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    session_id = db.upsert_session(
        agent_name="codex",
        cli_session_id="cli-123",
        last_seen_seq=4,
        turn_count=2,
        decisions_rev=0,
        cwd="/repo",
        last_turn_status="RATE_LIMITED",
        last_turn_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    assert session_id > 0
    assert db.get_active_session("codex") is not None

    db.set_agent_health(
        agent_name="codex",
        status="RATE_LIMITED",
        cooldown_until=cooldown_until,
        last_error="429 Too Many Requests",
    )
    db.archive_session("codex")
    assert db.get_active_session("codex") is None

    # Default unconfigured agent returns READY
    assert db.get_agent_health("agy")["status"] == "READY"

    # Before expiry, cooldown persists even after session archival
    still_limited = db.get_agent_health("codex", now_utc=now + timedelta(minutes=2))
    assert still_limited["status"] == "RATE_LIMITED"
    assert still_limited["cooldown_until"] == cooldown_until
    assert still_limited["last_error"] == "429 Too Many Requests"

    # At or after expiry, auto-resets to READY and persists reset
    expired = db.get_agent_health("codex", now_utc=now + timedelta(minutes=5))
    assert expired["status"] == "READY"
    assert expired["cooldown_until"] is None
    assert expired["last_error"] is None

    persisted = db.get_agent_health("codex", now_utc=now)
    assert persisted["status"] == "READY"
    assert persisted["cooldown_until"] is None


def test_list_agent_health_and_clear_cooldown(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    now = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

    db.set_agent_health("agy", "RATE_LIMITED", cooldown_until=past, last_error="429")
    db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=future, last_error="429")
    db.set_agent_health("claude", "ERROR", cooldown_until=None, last_error="TIMEOUT")

    rows = db.list_agent_health(now_utc=now)
    by_name = {r["agent_name"]: r for r in rows}
    assert by_name["agy"]["status"] == "READY"
    assert by_name["codex"]["status"] == "RATE_LIMITED"
    assert by_name["claude"]["status"] == "ERROR"

    assert db.clear_cooldown("codex") == 1
    assert db.get_agent_health("codex")["status"] == "READY"
    assert db.clear_cooldown("codex") == 0

    db.set_agent_health("agy", "RATE_LIMITED", cooldown_until=future, last_error="429")
    assert db.clear_cooldown("all") == 2  # agy + claude
    assert all(r["status"] == "READY" and r["last_error"] is None for r in db.list_agent_health())


def test_clear_cooldown_lease_fencing(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429",
    )

    create_time = psutil.Process(os.getpid()).create_time()
    live_tok = db.acquire_lease(
        "council",
        owner_pid=os.getpid(),
        owner_create_time=create_time,
        ttl_sec=60,
    )

    with pytest.raises(LeaseError):
        db.clear_cooldown("codex")
    with pytest.raises(LeaseError):
        db.clear_cooldown("codex", lease_token="wrong-token")
    assert db.get_agent_health("codex")["status"] == "RATE_LIMITED"

    assert db.clear_cooldown("codex", lease_token=live_tok) == 1
    assert db.get_agent_health("codex")["status"] == "READY"

    # Once lease is released, clear_cooldown without token succeeds again.
    db.release_lease(live_tok)
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429",
    )
    assert db.clear_cooldown("codex") == 1
    assert db.get_agent_health("codex")["status"] == "READY"


def test_session_upsert_and_reopen_after_archive(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    sid1 = db.upsert_session(
        agent_name="agy",
        cli_session_id="s1",
        last_seen_seq=1,
        turn_count=1,
        decisions_rev=0,
        cwd="/repo",
        last_turn_status="OK",
        last_turn_at="2026-12-13T10:00:00Z",
    )
    sid2 = db.upsert_session(
        agent_name="agy",
        cli_session_id="s1",
        last_seen_seq=2,
        turn_count=2,
        decisions_rev=0,
        cwd="/repo",
        last_turn_status="OK",
        last_turn_at="2026-12-13T10:01:00Z",
    )
    assert sid2 == sid1
    active = db.get_active_session("agy")
    assert active is not None
    assert active["turn_count"] == 2
    assert active["last_seen_seq"] == 2

    db.archive_session("agy")
    sid3 = db.upsert_session(
        agent_name="agy",
        cli_session_id="s2",
        last_seen_seq=2,
        turn_count=1,
        decisions_rev=1,
        cwd="/repo",
        last_turn_status="OK",
        last_turn_at="2026-12-13T10:02:00Z",
    )
    assert sid3 != sid1


def test_startup_recovery_respects_live_lease(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    create_time = psutil.Process(os.getpid()).create_time()
    tok = db.acquire_lease(
        "council", owner_pid=os.getpid(), owner_create_time=create_time, ttl_sec=60
    )

    with db.connect() as conn:
        conn.execute("UPDATE rooms SET status = 'RUNNING', current_round = 1 WHERE id = 'default'")
        conn.execute(
            """
            INSERT INTO rounds (room_id, round_no, attempt_no, mode, status, quorum_required, succeeded_count, started_at)
            VALUES ('default', 1, 1, 'COUNCIL', 'RUNNING', 2, 0, '2026-12-13T10:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO worktrees (room_id, run_id, agent_name, branch_name, path, base_commit, status, created_at)
            VALUES ('default', 'run1', 'agy', 'rika/run1/agy', '/wt/agy', 'abc123', 'ACTIVE', '2026-12-13T10:00:00Z')
            """
        )

    db.register_process(
        pid=99999998,
        pgid=99999998,
        create_time=123.0,
        executable="agy",
        agent_name="agy",
        command="council",
        round_no=1,
        lease_token=tok,
    )

    called: list[int] = []
    reaped = db.reconcile_startup_recovery(lambda pid, pgid, ct: called.append(pid) or True)
    assert reaped == []
    assert called == []
    assert db.get_room()["status"] == "RUNNING"
    latest = db.get_latest_round()
    assert latest is not None and latest["status"] == "RUNNING"
    assert db.list_worktrees()[0]["status"] == "ACTIVE"
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_startup_recovery_reaps_unowned_crashed_run(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    db.acquire_lease("retry", owner_pid=99999999, owner_create_time=1.0, ttl_sec=60)

    with db.connect() as conn:
        conn.execute("UPDATE rooms SET status = 'RUNNING', current_round = 1 WHERE id = 'default'")
        conn.execute(
            """
            INSERT INTO rounds (room_id, round_no, attempt_no, mode, status, quorum_required, succeeded_count, started_at)
            VALUES ('default', 1, 2, 'COUNCIL', 'RUNNING', 2, 1, '2026-12-13T10:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO round_deltas (room_id, round_no, attempt_no, delta_path, content_md, created_at)
            VALUES ('default', 1, 1, '.rika/deltas/r1_delta.md', 'delta 1', '2026-12-13T10:01:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO worktrees (room_id, run_id, agent_name, branch_name, path, base_commit, status, created_at)
            VALUES ('default', 'run1', 'codex', 'rika/run1/codex', '/wt/codex', 'abc123', 'ACTIVE', '2026-12-13T10:00:00Z')
            """
        )

    db.register_process(
        pid=88888888,
        pgid=88888888,
        create_time=None,
        executable="codex",
        agent_name="codex",
        command="retry",
        round_no=1,
    )

    reap_calls: list[tuple[int, int | None, float | None]] = []

    def _reap(pid: int, pgid: int | None, ct: float | None) -> bool:
        reap_calls.append((pid, pgid, ct))
        return True

    reaped = db.reconcile_startup_recovery(_reap)
    assert reaped == [88888888]
    assert reap_calls == [(88888888, 88888888, None)]

    assert db.get_room()["status"] == "IDLE"
    latest = db.get_latest_round()
    assert latest is not None and latest["status"] == "PARTIAL_OK"
    assert db.list_worktrees()[0]["status"] == "ERROR"

    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        events = conn.execute("SELECT * FROM events").fetchall()
        assert len(events) == 1
        assert events[0]["author"] == "rika"
        assert events[0]["type"] == "TURN_ERROR"
        assert events[0]["summary_md"] == "Startup recovery reconciled interrupted run"

    # Re-running recovery on clean room does nothing and logs no extra event
    assert db.reconcile_startup_recovery(_reap) == []
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_startup_recovery_marks_failed_without_attempt1_delta_and_guards_pid_reuse(
    tmp_path: Path,
) -> None:
    db = _setup_db(tmp_path)
    with db.connect() as conn:
        conn.execute("UPDATE rooms SET status = 'RUNNING', current_round = 1 WHERE id = 'default'")
        conn.execute(
            """
            INSERT INTO rounds (room_id, round_no, attempt_no, mode, status, quorum_required, succeeded_count, started_at)
            VALUES ('default', 1, 2, 'COUNCIL', 'RUNNING', 2, 0, '2026-12-13T10:00:00Z')
            """
        )

    # Register current PID with mismatched create_time (simulates PID reuse) and a dead PID
    real_ct = psutil.Process(os.getpid()).create_time()
    db.register_process(
        pid=os.getpid(),
        pgid=None,
        create_time=real_ct - 1000.0,
        executable="agy",
        agent_name="agy",
        command="council",
        round_no=1,
    )
    db.register_process(
        pid=77777777,
        pgid=None,
        create_time=None,
        executable="claude",
        agent_name="claude",
        command="council",
        round_no=1,
    )

    reap_calls: list[int] = []

    def _reap_false(pid: int, pgid: int | None, ct: float | None) -> bool:
        reap_calls.append(pid)
        return False

    reaped = db.reconcile_startup_recovery(_reap_false)
    assert reaped == []
    # Current process PID must never be passed to reap_fn
    assert os.getpid() not in reap_calls
    assert 77777777 in reap_calls

    latest = db.get_latest_round()
    assert latest is not None and latest["status"] == "FAILED"
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_process_unregister_and_list_decisions(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    db.register_process(
        pid=12345,
        pgid=12345,
        create_time=10.0,
        executable="agy",
        agent_name="agy",
        command="council",
        round_no=1,
    )
    db.unregister_process(12345)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        conn.execute(
            """
            INSERT INTO decisions (room_id, title, body, supersedes_id, locked_at)
            VALUES ('default', 'Use WAL', 'Enable SQLite WAL', NULL, '2026-12-13T10:00:00Z')
            """
        )

    decisions = db.list_decisions()
    assert len(decisions) == 1
    assert decisions[0]["title"] == "Use WAL"
