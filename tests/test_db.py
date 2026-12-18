"""Tests for Rika SQLite WAL state engine, leases, health, and startup recovery."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import pytest

from rika.db import Database, LeaseError, PhaseTransitionError, ReadOnlyDatabase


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


def test_unread_deltas_deduplicates_retry_attempts_by_round(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    seq1 = db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "attempt 1", tok)
    seq2 = db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "attempt 2", tok)
    seq3 = db.record_round_delta(2, 1, ".rika/deltas/r2_delta.md", "round 2", tok)
    unread_all = db.get_unread_deltas(0)
    assert [(r["round_no"], r["attempt_no"], r["seq"]) for r in unread_all] == [
        (1, 2, seq2),
        (2, 1, seq3),
    ]
    assert db.get_unread_deltas(seq1) == unread_all
    assert db.get_unread_deltas(seq3) == []
    latest_r1 = db.get_round_delta(1)
    assert latest_r1 is not None and latest_r1["attempt_no"] == 2
    assert db.get_round_delta(99) is None


def test_create_round_allows_rerun_after_failed_or_quorum_not_met_and_filters_rika_outcomes(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    r_id1 = db.create_round(1, 1, "COUNCIL", 2, tok)
    assert r_id1 > 0
    assert db.get_room()["status"] == "RUNNING"

    # Cannot overwrite an active RUNNING round
    with pytest.raises(ValueError):
        db.create_round(1, 2, "COUNCIL", 2, tok)

    db.log_event(1, "rika", "TURN_ERROR", "system note", lease_token=tok)
    db.log_event(1, "agy", "TURN_RATE_LIMITED", "429", lease_token=tok)
    db.log_event(1, "agy", "TURN_OK", "ok", artifact_path="staged.md", lease_token=tok)
    outcomes = db.list_round_agent_outcomes(1)
    assert list(outcomes.keys()) == ["agy"]
    assert outcomes["agy"]["type"] == "TURN_OK"

    db.finish_round(1, "QUORUM_NOT_MET", 1, tok)
    assert db.get_room()["status"] == "IDLE"

    # Cannot rerun with same or lower attempt_no
    with pytest.raises(ValueError):
        db.create_round(1, 1, "COUNCIL", 2, tok)

    r_id2 = db.create_round(1, 2, "COUNCIL", 2, tok)
    assert r_id2 == r_id1
    latest = db.get_latest_round()
    assert latest is not None
    assert latest["attempt_no"] == 2
    assert latest["status"] == "RUNNING"

    # Cannot rerun a COMPLETED round
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    with pytest.raises(ValueError):
        db.create_round(1, 3, "COUNCIL", 2, tok)


def test_finish_round_validates_round_existence_and_phase_transitions(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)

    with pytest.raises(LookupError):
        db.finish_round(1, "FAILED", 0, tok)

    db.create_round(1, 1, "COUNCIL", 2, tok)
    with pytest.raises(PhaseTransitionError):
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="BAKEOFF")

    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    assert db.get_room()["phase"] == "COUNCIL"
    assert db.get_room()["current_round"] == 1
    assert db.has_prior_turn_ok("agy", before_round_no=2) is False

    db.log_event(1, "agy", "TURN_OK", "ok", lease_token=tok)
    assert db.has_prior_turn_ok("agy", before_round_no=1) is False
    assert db.has_prior_turn_ok("agy", before_round_no=2) is True


def test_lock_decision_validates_phase_supersedes_and_archives_sessions(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    with pytest.raises(PhaseTransitionError):
        db.lock_decision("Too early", "Still in INIT", None, tok)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db.upsert_session("agy", "sess-1", 1, 1, 0, str(tmp_path), "OK", "2026-12-13T00:00:00Z", tok)
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429",
        lease_token=tok,
    )
    with pytest.raises(LookupError):
        db.lock_decision("Bad ref", "Missing target", 99, tok)
    with pytest.raises(LookupError):
        db.lock_decision("Zero ref", "Invalid id", 0, tok)

    d_id, rev, decisions = db.lock_decision("Use WAL", "Canonical SQLite", None, tok)
    assert d_id == 1 and rev == 1 and len(decisions) == 1
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_active_session("agy") is None
    assert db.get_agent_health("codex")["status"] == "RATE_LIMITED"

    # LOCKED -> LOCKED with valid supersedes_id works
    d_id2, rev2, decisions2 = db.lock_decision("Use WAL v2", "Updated", d_id, tok)
    assert d_id2 == 2 and rev2 == 2 and len(decisions2) == 2
    assert decisions2[1]["supersedes_id"] == 1

    with db.connect() as conn:
        lock_events = conn.execute(
            "SELECT * FROM events WHERE type = 'DECISION_LOCKED' ORDER BY seq ASC"
        ).fetchall()
        assert len(lock_events) == 2
        assert all(row["round_no"] == 1 and row["author"] == "rika" for row in lock_events)


def test_log_event_resolves_current_round_and_redacts_secrets_and_archive_all(
    tmp_path: Path,
) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)

    seq = db.log_event(
        None,
        "rika",
        "ROUND_COMPILED",
        summary_md="Authorization: Bearer sk-live-secret987654",
        lease_token=tok,
    )
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM events WHERE seq = ?", (seq,)).fetchone()
        assert row is not None
        assert row["round_no"] == 1
        assert "sk-live-secret987654" not in row["summary_md"]
        assert "[REDACTED]" in row["summary_md"]

    db.upsert_session("agy", "s1", 1, 1, 0, str(tmp_path), "OK", "2026-12-13T00:00:00Z", tok)
    db.upsert_session("codex", "s2", 1, 1, 0, str(tmp_path), "OK", "2026-12-13T00:00:00Z", tok)
    assert db.archive_all_sessions(tok) == 2
    assert db.archive_all_sessions(tok) == 0
    assert db.get_active_session("agy") is None
    assert db.get_active_session("codex") is None


def test_worktree_crud_events_list_and_room_state(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    tok = db.acquire_lease("bakeoff", os.getpid(), None)
    with pytest.raises(PhaseTransitionError):
        db.set_room_state(phase="BAKEOFF", lease_token=tok)
    with pytest.raises(ValueError, match="status"):
        db.set_room_state(status="INVALID", lease_token=tok)  # type: ignore[arg-type]

    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db.lock_decision("Use SQLite", "WAL mode", None, tok)
    db.set_room_state(phase="BAKEOFF", status="RUNNING", lease_token=tok)
    assert db.get_room()["phase"] == "BAKEOFF"
    assert db.get_room()["status"] == "RUNNING"

    # Partial updates preserve the omitted field.
    db.set_room_state(phase=None, status="IDLE", lease_token=tok)
    assert db.get_room()["phase"] == "BAKEOFF"
    assert db.get_room()["status"] == "IDLE"
    db.set_room_state(phase="LOCKED", status=None, lease_token=tok)
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_room()["status"] == "IDLE"

    wt_id = db.create_worktree(
        "20261213T000000Z-abc123",
        "agy",
        "rika/run/agy",
        str(tmp_path / "wt"),
        "deadbeef",
        tok,
    )
    db.update_worktree_result(
        wt_id, "FAILED", 1, "Authorization: Bearer sk-secret-1234", tok
    )
    row = db.get_worktree(wt_id)
    assert row is not None
    assert row["status"] == "FAILED"
    assert row["cleaned_at"] is None
    assert "sk-secret-1234" not in (row["check_summary"] or "")
    assert "[REDACTED]" in (row["check_summary"] or "")

    db.mark_worktree_cleaned(wt_id, tok)
    cleaned_row = db.get_worktree(wt_id)
    assert cleaned_row is not None
    assert cleaned_row["status"] == "CLEANED"
    assert cleaned_row["cleaned_at"] is not None

    wt2_id = db.create_worktree(
        "20261213T000000Z-abc123",
        "codex",
        "rika/run/codex",
        str(tmp_path / "wt2"),
        "deadbeef",
        tok,
    )
    db.update_worktree_result(wt2_id, "CLEANED", 0, None, tok)
    wt2_row = db.get_worktree(wt2_id)
    assert wt2_row is not None
    assert wt2_row["status"] == "CLEANED"
    assert wt2_row["cleaned_at"] is not None

    assert db.get_worktree(999) is None
    with pytest.raises(LookupError):
        db.update_worktree_result(999, "PASSED", 0, "ok", tok)
    with pytest.raises(LookupError):
        db.mark_worktree_cleaned(999, tok)

    db.log_event(1, "rika", "BAKEOFF_CHECK", "first", lease_token=tok)
    db.log_event(1, "rika", "BAKEOFF_CHECK", "second", lease_token=tok)
    events = db.list_events(limit=10)
    assert any(e["type"] == "DECISION_LOCKED" for e in events)
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    latest_two = db.list_events(limit=2)
    assert len(latest_two) == 2
    assert [e["summary_md"] for e in latest_two] == ["first", "second"]
    assert len(db.list_rounds()) == 1


def test_get_round_and_has_round_agent(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "agy", "TURN_OK", "Proposal ok", lease_token=tok)
        db.log_event(1, "rika", "ROUND_COMPILED", "Compiled", lease_token=tok)
    finally:
        db.release_lease(tok)

    round_row = db.get_round(1)
    assert round_row is not None
    assert round_row["round_no"] == 1
    assert round_row["mode"] == "COUNCIL"
    assert db.get_round(99) is None

    assert db.has_round_agent(1, "agy") is True
    assert db.has_round_agent(1, "rika") is False
    assert db.has_round_agent(1, "rogue") is False
    assert db.has_round_agent(99, "agy") is False


def test_read_only_database_missing_file_raises_without_creating_dir_or_db(tmp_path: Path) -> None:
    missing_db = tmp_path / "never_created" / "state.sqlite"
    ro = ReadOnlyDatabase(missing_db)
    with pytest.raises(FileNotFoundError):
        with ro.connect_read_only():
            pass
    assert not missing_db.parent.exists()
    assert not missing_db.exists()


def test_read_only_database_pragmas_and_query_only_blocks_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _setup_db(tmp_path)
    executed: list[str] = []
    orig_connect = sqlite3.connect

    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *a, **kw: orig_connect(*a, **{**kw, "factory": _SpyConn}),  # type: ignore[arg-type]
    )
    ro = ReadOnlyDatabase(db.db_path)
    with ro.connect_read_only() as conn:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM rooms")
    assert not any("journal_mode" in sql.lower() for sql in executed)


def test_read_only_database_projects_expired_cooldown_without_writing(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_agent_health("agy", "RATE_LIMITED", cooldown_until=past, last_error="429 past")
    db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=future, last_error="429 future")
    ro = ReadOnlyDatabase(db.db_path)
    agy = ro.get_agent_health("agy", now_utc=now)
    assert agy["status"] == "READY" and agy["cooldown_until"] is None and agy["last_error"] is None
    assert ro.get_agent_health("unseen", now_utc=now)["status"] == "READY"
    rows = {r["agent_name"]: r for r in ro.list_agent_health(now_utc=now)}
    assert rows["agy"]["status"] == "READY" and rows["codex"]["status"] == "RATE_LIMITED"
    # Raw DB row must still be untouched RATE_LIMITED
    with db.connect() as conn:
        raw = conn.execute(
            "SELECT status, cooldown_until FROM agent_health WHERE agent_name = 'agy'"
        ).fetchone()
    assert raw["status"] == "RATE_LIMITED" and raw["cooldown_until"] == past


def test_read_only_database_snapshot_uses_single_deferred_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _setup_db(tmp_path)
    connect_calls = 0
    executed: list[str] = []
    orig_connect = sqlite3.connect

    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)

    def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect(*args, **{**kwargs, "factory": _SpyConn})  # type: ignore[arg-type]

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)
    ro = ReadOnlyDatabase(db.db_path)
    with ro.snapshot() as snap:
        assert snap.get_room()["id"] == "default"
        assert snap.count_decisions() == 0
        assert snap.list_rounds() == []
    assert connect_calls == 1
    assert executed[0].startswith("PRAGMA") and "BEGIN DEFERRED" in executed
    assert executed[-1] == "ROLLBACK"


def test_read_only_database_snapshot_reentrant_and_rolls_back_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _setup_db(tmp_path)
    connect_calls = 0
    executed: list[str] = []
    orig_connect = sqlite3.connect

    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)

    def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect(*args, **{**kwargs, "factory": _SpyConn})  # type: ignore[arg-type]

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)
    ro = ReadOnlyDatabase(db.db_path)
    with pytest.raises(RuntimeError, match="boom"):
        with ro.snapshot() as outer:
            with outer.snapshot() as inner:
                assert inner is outer
                assert inner.get_room()["id"] == "default"
            raise RuntimeError("boom")
    assert connect_calls == 1
    assert executed.count("BEGIN DEFERRED") == 1
    assert executed[-1] == "ROLLBACK"
    assert ro.get_room()["id"] == "default"
    assert connect_calls == 2


def test_list_round_agents_unbounded_and_excludes_system_and_bakeoff_checks(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "legacy_bot", "TURN_OK", "ok", lease_token=tok)
        db.log_event(1, "rika", "ROUND_COMPILED", "delta", lease_token=tok)
        db.log_event(1, "agy", "BAKEOFF_CHECK", "check", lease_token=tok)
        db.log_event(0, "zero_round_bot", "TURN_OK", "round 0", lease_token=tok)
        db.log_event(1, "", "TURN_ERROR", "empty author", lease_token=tok)
        for idx in range(210):
            db.log_event(1, "rika", "SCHEMA_WARNING", f"w-{idx}", lease_token=tok)
    finally:
        db.release_lease(tok)
    ro = ReadOnlyDatabase(db.db_path)
    pairs = ro.list_round_agents()
    assert pairs == {(1, "legacy_bot")}
    assert db.list_round_agents() == pairs
    assert ro.has_round_agent(1, "legacy_bot") is True
    assert ro.has_round_agent(1, "rika") is False
    assert ro.has_round_agent(1, "agy") is False
    assert ro.has_round_agent(0, "zero_round_bot") is False
    assert db.has_round_agent(1, "agy") is False
    assert db.has_round_agent(0, "zero_round_bot") is False


def test_get_latest_round_delta_and_count_decisions(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    ro = ReadOnlyDatabase(db.db_path)
    assert ro.get_latest_round_delta() is None
    assert db.get_latest_round_delta() is None
    assert ro.count_decisions() == 0
    assert db.count_decisions() == 0

    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "r1a1", tok)
        db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "r1a2", tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.lock_decision("D1", "Body", None, tok)
        db.lock_decision("D2", "Body 2", 1, tok)
    finally:
        db.release_lease(tok)
    latest = ro.get_latest_round_delta()
    assert (
        latest is not None
        and latest["round_no"] == 1
        and latest["attempt_no"] == 2
        and latest["content_md"] == "r1a2"
    )
    assert db.get_latest_round_delta() == latest
    assert ro.count_decisions() == 2
    assert db.count_decisions() == 2


def test_read_only_database_all_read_methods_parity(tmp_path: Path) -> None:
    db_path = tmp_path / "dir with spaces" / "state#1.sqlite"
    db = Database(db_path)
    db.init_schema()
    db.ensure_default_room()
    ro = ReadOnlyDatabase(db.db_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.upsert_session("agy", "cli-1", 1, 1, 0, str(tmp_path), "OK", "2026-12-14T00:00:00Z", tok)
        active_session = ro.get_active_session("agy")
        assert active_session is not None
        assert active_session == db.get_active_session("agy")
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "r1 delta", tok)
        db.log_event(1, "agy", "TURN_OK", "ok", lease_token=tok)
        db.finish_round(1, "COMPLETED", 1, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Use WAL", "Body", None, tok)
        wt_id = db.create_worktree("run1", "agy", "rika/run1/agy", str(tmp_path / "wt"), "abc", tok)
    finally:
        db.release_lease(tok)

    assert ro.get_active_session("agy") is None
    assert ro.get_latest_round() == db.get_latest_round()
    assert ro.get_round(1) == db.get_round(1)
    assert ro.get_round(99) is None
    assert ro.list_rounds() == db.list_rounds()
    assert ro.get_round_delta(1) == db.get_round_delta(1)
    assert ro.get_round_delta(99) is None
    assert ro.list_decisions() == db.list_decisions()
    assert ro.list_events(limit=10) == db.list_events(limit=10)
    assert ro.list_events(limit=0) == []
    assert ro.list_worktrees() == db.list_worktrees()
    assert ro.get_worktree(wt_id) == db.get_worktree(wt_id)
    assert ro.get_worktree(999) is None


def test_is_process_alive_treats_zombie_as_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    from rika import db as rika_db

    class _ZombieProc:
        def status(self) -> str:
            return psutil.STATUS_ZOMBIE

        def create_time(self) -> float:
            return 100.0

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", lambda pid: _ZombieProc())
    assert rika_db._is_process_alive(1234, None) is False
    assert rika_db._is_process_alive(1234, 100.0) is False


def test_is_process_alive_zombie_exception_before_access_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika import db as rika_db

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)

    class _RaiseZombieProc:
        def status(self) -> str:
            raise psutil.ZombieProcess(1234)

    monkeypatch.setattr(psutil, "Process", lambda pid: _RaiseZombieProc())
    assert rika_db._is_process_alive(1234, None) is False
    assert rika_db._is_process_alive(1234, 100.0) is False

    class _RaiseAccessDeniedProc:
        def status(self) -> str:
            raise psutil.AccessDenied(1234)

    monkeypatch.setattr(psutil, "Process", lambda pid: _RaiseAccessDeniedProc())
    assert rika_db._is_process_alive(1234, None) is True
    assert rika_db._is_process_alive(1234, 100.0) is False


def test_legacy_migration_rollback_does_not_poison_migrated_flag(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(db_path)
    # Minimal v0.2.0 schema omitting reported_model, reported_for_*, model, effort:
    conn.executescript("""
        CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);
        CREATE TABLE active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL);
        CREATE TABLE agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (room_id, agent_name));
        CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT);
        INSERT INTO rooms VALUES ('default', 'default', 'INIT', 'IDLE', 0, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO agent_health VALUES ('default', 'agy', 'READY', NULL, NULL, '2026-01-01T00:00:00Z');
        INSERT INTO agent_sessions (
            room_id, agent_name, cli_session_id, last_seen_seq, turn_count,
            decisions_rev, cwd, last_turn_status, last_turn_at, is_active, archived_at
        ) VALUES (
            'default', 'agy', 'legacy-sess-1', 2, 2, 0, '/tmp/repo', 'OK', '2026-01-01T00:00:00Z', 1, NULL
        );
    """)
    conn.commit()
    conn.close()

    mtime_before = db_path.stat().st_mtime_ns
    ro = ReadOnlyDatabase(db_path)
    assert ro.is_lease_active() is False
    health = ro.list_agent_health()
    assert health[0]["reported_model"] is None and health[0]["reported_for_model"] is None
    assert health[0]["reported_for_effort"] is None
    assert ro.get_agent_health("agy")["reported_model"] is None
    legacy_sess = ro.get_active_session("agy")
    assert legacy_sess is not None
    assert legacy_sess["cli_session_id"] == "legacy-sess-1"
    assert legacy_sess["turn_count"] == 2
    assert "model" not in legacy_sess and "effort" not in legacy_sess
    assert db_path.stat().st_mtime_ns == mtime_before

    db = Database(db_path)
    # 0) Pre-migration LeaseError must fail before altering tables and leave _schema_migrated=False.
    with pytest.raises(LeaseError):
        with db._write_tx(lease_token="bad-token"):
            pass
    assert db._schema_migrated is False

    # 1) Uninitialized DB instance failing via caller error inside first _write_tx must NOT set _schema_migrated=True.
    with pytest.raises(RuntimeError, match="abort"):
        with db._write_tx():
            raise RuntimeError("abort")
    assert db._schema_migrated is False

    # 2) Valid write succeeds and completes ALTER TABLE migration cleanly.
    with db.lease_session("test", os.getpid(), None) as tok:
        db.verify_lease_held(tok)
        assert db.is_lease_active() is True
        assert ro.is_lease_active() is True
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
    assert db.is_lease_active() is False
    assert db._schema_migrated is True
    assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"


def test_set_agent_health_provenance_and_drift(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    assert db._schema_migrated is True
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        # clear_reported_model=True must clear all three reported_* columns (no COALESCE bug).
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model=None, configured_model="", configured_effort="", clear_reported_model=True,
        )
        h = db.get_agent_health("agy")
        assert h["reported_model"] is None and h["reported_for_model"] is None and h["reported_for_effort"] is None

        # Non-OK failure preserves matching provenance, clears mismatched provenance, and re-sets expired cooldowns without dropping reported_model.
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        db.set_agent_health(
            "agy", "RATE_LIMITED", cooldown_until="2000-01-01T00:00:00Z", last_error="429", lease_token=tok,
            reported_model=None, configured_model="gemini-4-carbon-low", configured_effort="low", clear_on_provenance_mismatch=True,
        )
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"
        # Expired cooldown auto-reset and clear_cooldown preserve reported_model and provenance.
        expired_h = db.get_agent_health("agy", now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        assert expired_h["status"] == "READY"
        assert expired_h["reported_model"] == "gemini-4-carbon-low"
        assert expired_h["reported_for_model"] == "gemini-4-carbon-low"
        db.set_agent_health(
            "agy", "RATE_LIMITED", cooldown_until="2099-01-01T00:00:00Z", last_error="429", lease_token=tok,
            reported_model=None, configured_model="gemini-4-carbon-low", configured_effort="low", clear_on_provenance_mismatch=True,
        )
        assert db.clear_cooldown("agy", lease_token=tok) == 1
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"
        db.set_agent_health(
            "agy", "ERROR", last_error="err", lease_token=tok,
            reported_model=None, configured_model="other-model", configured_effort="low", clear_on_provenance_mismatch=True,
        )
        assert db.get_agent_health("agy")["reported_model"] is None

        # Empty configured_model/effort are stored as "" (never NULL), and secrets in reported_model are redacted.
        db.set_agent_health(
            "codex", "READY", lease_token=tok,
            reported_model="  Authorization: Bearer sk-secret-99999  ", configured_model="  ", configured_effort="  ",
        )
        codex_h = db.get_agent_health("codex")
        assert codex_h["reported_model"] == "Authorization: Bearer [REDACTED]"
        assert codex_h["reported_for_model"] == ""
        assert codex_h["reported_for_effort"] == ""

        # reconcile_agent_config_drift cleans mismatched health even without an active session.
        assert db.reconcile_agent_config_drift("codex", configured_model="gpt-5", configured_effort="", lease_token=tok) is False
        assert db.get_agent_health("codex")["reported_model"] is None

        db.upsert_session("agy", "sess-1", 1, 1, 0, str(tmp_path), "OK", "2026-12-15T00:00:00Z", lease_token=tok, model="gemini-4-carbon-low", effort="low")
        assert db.reconcile_agent_config_drift("agy", configured_model="gemini-4-carbon-low", configured_effort="LOW", lease_token=tok) is False
        assert db.get_active_session("agy") is not None
        assert db.reconcile_agent_config_drift("agy", configured_model="", configured_effort="low", lease_token=tok) is True
        assert db.get_active_session("agy") is None

        # Unnormalized stored reported_for_* values normalize cleanly inside _has_provenance_mismatch.
        with db._write_tx(lease_token=tok) as conn:
            conn.execute(
                """
                UPDATE agent_health
                SET reported_model = 'gemini-4-carbon-low',
                    reported_for_model = ' gemini-4-carbon-low ',
                    reported_for_effort = ' LOW '
                WHERE room_id = 'default' AND agent_name = 'agy'
                """
            )
        assert db.reconcile_agent_config_drift("agy", configured_model="gemini-4-carbon-low", configured_effort="low", lease_token=tok) is False
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"


def test_lease_session_does_not_mask_body_exception_and_verify_lease_held(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    with pytest.raises(LeaseError):
        db.verify_lease_held("missing-tok")

    with pytest.raises(ValueError, match="inner error"):
        with db.lease_session("test", os.getpid(), None) as tok:
            db.verify_lease_held(tok)
            db.release_lease(tok)
            raise ValueError("inner error")

    assert db.is_lease_active() is False


def test_swarm_schema_migration_from_v04_and_ro_compatibility(tmp_path: Path) -> None:
    db_path = tmp_path / "v04.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL CHECK (phase IN ('INIT', 'COUNCIL', 'CRITIQUE', 'LOCKED', 'BAKEOFF')), status TEXT NOT NULL CHECK (status IN ('IDLE', 'RUNNING', 'ERROR')), current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);
        CREATE TABLE active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL);
        CREATE TABLE agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, reported_model TEXT, reported_for_model TEXT, reported_for_effort TEXT, PRIMARY KEY (room_id, agent_name));
        CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT, model TEXT, effort TEXT);
        CREATE TABLE rounds (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, attempt_no INTEGER NOT NULL DEFAULT 1, mode TEXT NOT NULL, status TEXT NOT NULL, quorum_required INTEGER NOT NULL, succeeded_count INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (room_id, round_no));
        CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, author TEXT NOT NULL, type TEXT NOT NULL, summary_md TEXT, artifact_path TEXT, exit_code INTEGER, duration_ms INTEGER, created_at TEXT NOT NULL);
        CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), title TEXT NOT NULL, body TEXT NOT NULL, supersedes_id INTEGER REFERENCES decisions(id), locked_at TEXT NOT NULL);
        INSERT INTO rooms VALUES ('default', 'default', 'COUNCIL', 'IDLE', 1, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO active_processes VALUES (44444, NULL, NULL, 'agy', '2026-01-01T00:00:00Z', 'default', 1, 'agy', 'council');
    """)
    conn.commit()
    conn.close()

    mtime_before = db_path.stat().st_mtime_ns
    ro = ReadOnlyDatabase(db_path)
    assert ro.get_latest_swarm_run() is None
    assert ro.get_swarm_run("sw1") is None
    assert ro.get_swarm_task(1) is None
    assert ro.list_swarm_tasks("missing") == []
    assert ro.list_swarm_controls("missing") == []
    assert ro.list_swarm_task_attempts("missing") == []
    legacy_procs = ro.list_active_processes()
    assert len(legacy_procs) == 1
    assert legacy_procs[0]["task_id"] is None and legacy_procs[0]["role"] is None
    assert db_path.stat().st_mtime_ns == mtime_before

    db = Database(db_path)
    assert db._schema_migrated is False
    with db.lease_session("swarm", os.getpid(), None) as tok:
        run = db.create_swarm_run(
            run_id="sw1",
            goal_md="Build calculator",
            base_branch="main",
            base_commit="abc123",
            integration_branch="rika/swarm/sw1/integration",
            integration_worktree=str(tmp_path / "wt_int"),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=3,
            review_plan=False,
            orchestrator_decisions_rev=0,
            lease_token=tok,
        )
        assert run["status"] == "RUNNING"
        assert db._schema_migrated is True

        db.update_swarm_run("sw1", orchestrator_session_id="orch-sess-1", lease_token=tok)
        db.register_process(
            pid=55555,
            pgid=None,
            create_time=None,
            executable="codex",
            agent_name="codex",
            command="swarm",
            task_id=1,
            role="worker",
            lease_token=tok,
        )
        procs = {p["pid"]: p for p in ro.list_active_processes()}
        assert procs[55555]["task_id"] == 1
        assert procs[55555]["role"] == "worker"
        assert procs[44444]["task_id"] is None
        assert procs[44444]["role"] is None

        tasks = db.upsert_swarm_tasks(
            run_id="sw1",
            new_tasks=[
                {
                    "task_key": "t1",
                    "priority": 10,
                    "title": "T1",
                    "description": "D1",
                    "acceptance_criteria": ["A1"],
                    "allowed_paths": ["src/"],
                    "depends_on": [],
                    "preferred_agent": None,
                }
            ],
            updates=[],
            lease_token=tok,
        )
        assert tasks[0]["acceptance_criteria"] == ["A1"]
        assert tasks[0]["allowed_paths"] == ["src/"]
        assert tasks[0]["depends_on"] == []
        assert tasks[0]["acceptance_criteria_json"] == '["A1"]'
        assert tasks[0]["allowed_paths_json"] == '["src/"]'
        assert tasks[0]["depends_on_json"] == "[]"

        att_id = db.create_swarm_attempt(
            tasks[0]["id"],
            "sw1",
            1,
            "codex",
            "abc123",
            str(tmp_path / "wt_w1"),
            tier1_checks_configured=False,
            lease_token=tok,
        )
        db.finish_swarm_attempt(
            att_id,
            lease_token=tok,
            outcome="OK",
            tier1_status="NONE_CONFIGURED",
            tier2_verdict="FINISHED",
            tier2_summary="Looks good",
        )
        assert len(ro.list_swarm_task_attempts("sw1", tasks[0]["id"])) == 1

        # Atomic control queue + exit-window fence + PAUSING -> RUNNING resume
        queued, ctrl_id, ctrl_row = db.submit_swarm_control("sw1", "INJECT", payload={"title": "Extra"})
        assert queued is True and ctrl_id is not None and ctrl_row["status"] == "PENDING"
        assert ctrl_row["payload"] == {"title": "Extra"}
        assert "payload_json" in ctrl_row
        assert db.finalize_swarm_run_if_no_pending_controls("sw1", status="COMPLETED", stop_reason="done", lease_token=tok) is False
        db.resolve_swarm_control(ctrl_id, "APPLIED", lease_token=tok)
        db.update_swarm_run("sw1", status="PAUSING", lease_token=tok)
        resumed, res_id, _ = db.submit_swarm_control("sw1", "RESUME")
        assert resumed is True and res_id is not None
        assert db.get_swarm_run("sw1")["status"] == "RUNNING"

        # lock_decision invalidates orchestrator_session_id when decisions_rev increments
        db.lock_decision("D1", "Body", None, tok)
        assert db.get_swarm_run("sw1")["orchestrator_session_id"] is None

        db.update_swarm_task(tasks[0]["id"], status="VERIFYING", lease_token=tok)
        att_open = db.create_swarm_attempt(tasks[0]["id"], "sw1", 2, "agy", "abc123", lease_token=tok)
        assert att_open > att_id

    # Lease released while swarm_run remained RUNNING -> startup recovery marks INTERRUPTED
    db.reconcile_startup_recovery(lambda pid, pgid, pct: False)
    recovered_run = db.get_swarm_run("sw1")
    recovered_task = db.get_swarm_task(tasks[0]["id"])
    assert recovered_run is not None and recovered_run["status"] == "INTERRUPTED"
    assert recovered_run["stop_reason"] == "Interrupted by process exit / crash recovery"
    assert recovered_task is not None and recovered_task["status"] == "INTERRUPTED"
    assert ro.list_swarm_task_attempts("sw1", tasks[0]["id"])[-1]["outcome"] == "INTERRUPTED"


def test_swarm_controls_matrix_upsert_notes_and_pre_rooms_safety(tmp_path: Path) -> None:
    # 0. Pre-rooms transaction must not fail FK creation on swarm tables and keeps _schema_migrated=False.
    empty_db = Database(tmp_path / "empty_pre_rooms.sqlite")
    with empty_db._write_tx() as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    assert empty_db._schema_migrated is False

    db = _setup_db(tmp_path)
    ro = ReadOnlyDatabase(db.db_path)

    # Case 1: Unknown run_id -> KeyError
    with pytest.raises(KeyError):
        db.submit_swarm_control("missing-run", "PAUSE")

    with db.lease_session("swarm", os.getpid(), None) as tok:
        db.create_swarm_run(
            run_id="sw-matrix",
            goal_md="Build API",
            base_branch="main",
            base_commit="deadbeef",
            integration_branch="rika/swarm/sw-matrix/integration",
            integration_worktree=str(tmp_path / "wt_int"),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=2,
            review_plan=True,
            lease_token=tok,
        )

        # upsert_swarm_tasks: notes=None preserves last_feedback; non-None notes redacts & bounds; returns only affected rows
        created = db.upsert_swarm_tasks(
            "sw-matrix",
            new_tasks=[
                {
                    "task_key": "t1",
                    "title": "First",
                    "description": "D1",
                    "acceptance_criteria": ["AC1"],
                    "allowed_paths": ["src/a"],
                    "depends_on": [],
                    "preferred_agent": "codex",
                    "priority": 10,
                },
                {
                    "task_key": "t2",
                    "title": "Second",
                    "description": "D2",
                    "acceptance_criteria": ["AC2"],
                    "allowed_paths": ["src/b"],
                    "depends_on": ["t1"],
                    "preferred_agent": None,
                    "priority": 20,
                },
            ],
            updates=[],
            lease_token=tok,
        )
        assert [t["task_key"] for t in created] == ["t1", "t2"]
        assert db.get_swarm_run("sw-matrix")["total_tasks"] == 2

        updated_only = db.upsert_swarm_tasks(
            "sw-matrix",
            new_tasks=[],
            updates=[
                {
                    "task_key": "t1",
                    "notes": "Bearer sk-secret12345 " + ("z" * 100),
                }
            ],
            lease_token=tok,
            feedback_max_chars=40,
        )
        assert [t["task_key"] for t in updated_only] == ["t1"]
        assert "sk-secret12345" not in (updated_only[0]["last_feedback"] or "")
        assert "[REDACTED]" in (updated_only[0]["last_feedback"] or "")
        assert len(updated_only[0]["last_feedback"] or "") == 40
        saved_feedback = updated_only[0]["last_feedback"]

        # Updating t1 with notes=None must leave last_feedback untouched
        updated_no_notes = db.upsert_swarm_tasks(
            "sw-matrix",
            new_tasks=[],
            updates=[{"task_key": "t1", "title": "First Revised", "notes": None}],
            lease_token=tok,
        )
        assert updated_no_notes[0]["title"] == "First Revised"
        assert updated_no_notes[0]["last_feedback"] == saved_feedback
        # Decoded list + raw JSON keys present on all reads
        ro_task = ro.get_swarm_task(created[0]["id"])
        assert ro_task is not None
        assert ro_task["acceptance_criteria"] == ["AC1"]
        assert ro_task["acceptance_criteria_json"] == '["AC1"]'
        assert ro_task["allowed_paths"] == ["src/a"]
        assert ro_task["depends_on"] == []

        # Allowlisted column rejection on update_swarm_run
        with pytest.raises(ValueError):
            db.update_swarm_run("sw-matrix", id="hacked", lease_token=tok)

        # Case 5: Live 'swarm' lease + RUNNING:
        # RESUME while RUNNING -> LeaseError
        with pytest.raises(LeaseError):
            db.submit_swarm_control("sw-matrix", "RESUME")

        # PAUSE -> atomically sets PAUSING + inserts PENDING PAUSE returning ctrl_row
        queued, pause_id, pause_row = db.submit_swarm_control("sw-matrix", "PAUSE")
        assert queued is True and pause_id is not None
        assert pause_row["command"] == "PAUSE"
        assert pause_row["status"] == "PENDING"
        assert pause_row["payload"] == {} and pause_row["payload_json"] == "{}"
        assert db.get_swarm_run("sw-matrix")["status"] == "PAUSING"
        assert len(db.list_pending_swarm_controls("sw-matrix")) == 1

        # RESUME while PAUSING -> sets RUNNING + supersedes pending PAUSE + inserts APPLIED RESUME
        resumed, res_id, res_row = db.submit_swarm_control("sw-matrix", "RESUME")
        assert resumed is True and res_id is not None
        assert res_row["command"] == "RESUME"
        assert res_row["status"] == "APPLIED"
        assert db.get_swarm_run("sw-matrix")["status"] == "RUNNING"
        assert db.list_pending_swarm_controls("sw-matrix") == []
        controls = {c["id"]: c for c in ro.list_swarm_controls("sw-matrix")}
        assert controls[pause_id]["status"] == "APPLIED"
        assert controls[pause_id]["error_detail"] == "Superseded by RESUME"

        # PAUSE_IMMEDIATE / EDIT / OVERRIDE / CANCEL queued while RUNNING
        for cmd in ("PAUSE_IMMEDIATE", "EDIT", "OVERRIDE", "CANCEL"):
            q, cid, crow = db.submit_swarm_control(
                "sw-matrix", cmd, task_id=created[0]["id"], payload={"k": cmd}
            )
            assert q is True and cid is not None and crow["status"] == "PENDING"
            assert crow["payload"] == {"k": cmd}
            db.resolve_swarm_control(cid, "REJECTED", error_detail="Bearer sk-tok999", lease_token=tok)
            resolved = {c["id"]: c for c in ro.list_swarm_controls("sw-matrix")}[cid]
            assert resolved["status"] == "REJECTED"
            assert "sk-tok999" not in (resolved["error_detail"] or "")

        # Case 4: Live 'swarm' lease + PAUSED (winding down) -> LeaseError
        db.update_swarm_run("sw-matrix", status="PAUSED", lease_token=tok)
        with pytest.raises(LeaseError):
            db.submit_swarm_control("sw-matrix", "INJECT", payload={"title": "x"})

        # Restore RUNNING before releasing lease to test Case 6
        db.update_swarm_run("sw-matrix", status="RUNNING", lease_token=tok)

    # Case 6: No live lease + RUNNING/PAUSING -> LeaseError
    with pytest.raises(LeaseError):
        db.submit_swarm_control("sw-matrix", "PAUSE")

    # Case 3: Live non-'swarm' lease -> LeaseError
    with db.lease_session("council", os.getpid(), None) as non_swarm_tok:
        with pytest.raises(LeaseError):
            db.submit_swarm_control("sw-matrix", "INJECT", payload={"title": "blocked"})

        # Set PAUSED under non-swarm lease, then release to test Case 7
        db.update_swarm_run("sw-matrix", status="PAUSED", lease_token=non_swarm_tok)

    # Case 7: No live lease + PAUSED/INTERRUPTED
    for bad_cmd in ("PAUSE", "PAUSE_IMMEDIATE", "RESUME"):
        with pytest.raises(ValueError):
            db.submit_swarm_control("sw-matrix", bad_cmd)
    for direct_cmd in ("CANCEL", "INJECT", "EDIT", "OVERRIDE"):
        queued, cid, run_row = db.submit_swarm_control("sw-matrix", direct_cmd)
        assert queued is False and cid is None and run_row["id"] == "sw-matrix"

    with db.lease_session("swarm_ctrl", os.getpid(), None) as ctrl_tok:
        applied_id = db.record_applied_swarm_control(
            "sw-matrix", "INJECT", payload={"title": "Direct"}, lease_token=ctrl_tok
        )
        assert applied_id > 0
        assert db.finalize_swarm_run_if_no_pending_controls(
            "sw-matrix", status="COMPLETED", stop_reason="All done", lease_token=ctrl_tok
        ) is True
        finished_run = db.get_swarm_run("sw-matrix")
        assert finished_run is not None
        assert finished_run["status"] == "COMPLETED"
        assert finished_run["finished_at"] is not None

    # Case 2: Terminal status -> ValueError
    for terminal_cmd in ("PAUSE", "RESUME", "INJECT"):
        with pytest.raises(ValueError):
            db.submit_swarm_control("sw-matrix", terminal_cmd)


def test_domain_memories_schema_upsert_eviction_and_ro_compatibility(tmp_path: Path) -> None:
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    legacy_path = tmp_path / "legacy.sqlite"
    with contextlib.closing(sqlite3.connect(legacy_path)) as conn:
        with conn:
            conn.execute(
                "CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT, phase TEXT, status TEXT, "
                "current_round INTEGER, decisions_rev INTEGER, created_at TEXT, updated_at TEXT)"
            )
    ro_legacy = ReadOnlyDatabase(legacy_path)
    assert ro_legacy.list_domain_memories() == []
    assert ro_legacy.is_lease_active() is False
    assert ReadOnlyDatabase(tmp_path / "missing.sqlite").is_lease_active() is False

    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_session(
        "codex", cli_session_id="sess-1", last_seen_seq=0, turn_count=1,
        decisions_rev=0, cwd=str(tmp_path), last_turn_status="OK",
        last_turn_at="2026-12-17T12:00:00Z", lease_token=token,
    )

    with pytest.raises(ValueError):
        db.upsert_domain_memory(
            kind="convention",
            title="sk-1234567890abcdef",
            body="still invalid because title redacted to [REDACTED]",
            path_prefixes=["src"],
            lease_token=token,
        )
    with pytest.raises(ValueError):
        db.upsert_domain_memory(
            kind="invariant",
            title="Valid title",
            body="sk-1234567890abcdef",
            path_prefixes=["src"],
            lease_token=token,
        )

    mem_id_1 = db.upsert_domain_memory(
        kind="convention",
        title="Add src/ to sys.path in pytest",
        body="Use tests/conftest.py to add src/ cleanly.",
        path_prefixes=["tests", "src/"],
        source_ref="swarm:r1:t1",
        lease_token=token,
    )
    mem_id_2 = db.upsert_domain_memory(
        kind="convention",
        title="  Add   src/ to  sys.path in PYTEST ",
        body="Updated body.",
        path_prefixes=["src", "tests"],
        source_ref="swarm:r1:t2",
        lease_token=token,
    )
    assert mem_id_1 == mem_id_2
    assert db.get_active_session("codex")["cli_session_id"] == "sess-1"

    rows = ReadOnlyDatabase(tmp_path / "state.sqlite").list_domain_memories()
    assert len(rows) == 1
    assert rows[0]["hit_count"] == 2
    assert rows[0]["path_prefixes"] == ["src", "tests"]

    # Fill 26 invariants + 16 conventions -> cap invariants at 24 and total at 40 keeping 16 convention slots
    for idx in range(15):
        db.upsert_domain_memory(
            kind="convention", title=f"Convention #{idx}", body=f"Conv body {idx}",
            path_prefixes=["*"], lease_token=token,
        )
    for idx in range(26):
        db.upsert_domain_memory(
            kind="invariant", title=f"Invariant #{idx}", body=f"Inv body {idx}",
            path_prefixes=[f"src/m{idx}.py"], lease_token=token,
        )
    ro = ReadOnlyDatabase(tmp_path / "state.sqlite")
    assert len(ro.list_domain_memories(kind="convention")) == 16
    assert len(ro.list_domain_memories(kind="invariant")) == 24
    assert len(ro.list_domain_memories()) == 40
    assert db.clear_domain_memories(memory_id=mem_id_1, lease_token=token) == 1
    with pytest.raises(KeyError):
        db.clear_domain_memories(memory_id=999999, lease_token=token)
    assert db.clear_domain_memories(lease_token=token) == 39
    assert ro.list_domain_memories() == []
    db.release_lease(token)


def test_pre_wal_and_transactional_lease_guards(tmp_path: Path) -> None:
    from rika.db import Database, LeaseError, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    zero_byte = tmp_path / "empty.sqlite"
    zero_byte.write_bytes(b"")
    assert ReadOnlyDatabase(zero_byte).is_lease_active() is False

    db_path = tmp_path / "state.sqlite"
    db = Database(db_path)
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=120)
    assert ReadOnlyDatabase(db_path).is_lease_active() is True
    with pytest.raises(LeaseError):
        db.init_schema()
    with pytest.raises(LeaseError):
        db.ensure_default_room()
    assert db.reconcile_startup_recovery(lambda _pid, _pgid, _ct: True) == []
    db.release_lease(token)


def test_finalize_swarm_task_merge_atomic_and_unredacted_keys(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time
    from rika.queries import _SWARM_UNREDACTED_KEYS

    assert "handoff_md" not in _SWARM_UNREDACTED_KEYS
    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r1", goal_md="g", base_branch="main", base_commit="c0",
        integration_branch="rika/swarm/r1/integration", integration_worktree=str(tmp_path),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1,
        review_plan=False, lease_token=token,
    )
    run_id = str(run["id"])
    t1 = db.upsert_swarm_tasks(run_id, new_tasks=[{
        "task_key": "t1", "title": "T1", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["src"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    tid = int(t1["id"])
    att_id = db.create_swarm_attempt(tid, run_id, 1, "codex", start_commit="c0", lease_token=token)

    assert db.finalize_swarm_task_merge(
        run_id=run_id, task_id=tid, attempt_id=att_id, merged_base_commit="c0", merged_commit="c1",
        handoff_md="Changed src/a.py", tier1_status="PASSED", tier1_summary="ok",
        verifier_agent="agy", cross_cli_verified=True, tier2_summary="ok",
        diff_path=".rika/artifacts/d.diff", lease_token=token,
    ) is False

    db.update_swarm_task(tid, status="VERIFYING", lease_token=token)
    assert db.finalize_swarm_task_merge(
        run_id=run_id, task_id=tid, attempt_id=att_id, merged_base_commit="c0", merged_commit="c1",
        handoff_md="Changed src/a.py", tier1_status="PASSED", tier1_summary="ok",
        verifier_agent="agy", cross_cli_verified=True, tier2_summary="ok",
        diff_path=".rika/artifacts/d.diff", lease_token=token,
    ) is True
    got = ReadOnlyDatabase(rika_dir / "state.sqlite").get_swarm_task(tid)
    assert got is not None
    assert got["status"] == "FINISHED"
    assert got["handoff_md"] == "Changed src/a.py"
    assert got["merged_base_commit"] == "c0"
    db.release_lease(token)


def test_centralized_remediation_and_verifier_attribution_resets(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        run = db.create_swarm_run(
            run_id="r1",
            goal_md="g",
            base_branch="main",
            base_commit="c0",
            integration_branch="rika/swarm/r1/integration",
            integration_worktree=str(tmp_path),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=1,
            review_plan=False,
            lease_token=token,
        )
        assert run["scope_grace_used"] == 0
        t1 = db.upsert_swarm_tasks(
            "r1",
            new_tasks=[
                {
                    "task_key": "t1",
                    "title": "T1",
                    "description": "",
                    "acceptance_criteria": [],
                    "allowed_paths": ["src/a.py"],
                    "depends_on": [],
                    "preferred_agent": None,
                    "priority": 100,
                }
            ],
            updates=[],
            lease_token=token,
        )[0]
        tid = int(t1["id"])
        assert t1["remediated_after_attempt_no"] == 0
        att1 = db.create_swarm_attempt(tid, "r1", 1, "codex", start_commit="c0", lease_token=token)
        db.finish_swarm_attempt(
            att1,
            lease_token=token,
            outcome="REDO",
            tier1_status="FAILED",
            tier1_summary="failed",
            tier1_failures_json='[["tests/test_a.py", "test_1"]]',
        )
        db.update_swarm_task(
            tid,
            status="UNFINISHED",
            retry_count=2,
            verifier_agent="agy",
            cross_cli_verified=True,
            lease_token=token,
        )

        # Rule 1 widening resets retry_count, updates remediated_after_attempt_no, clears verifier attribution
        updated = db.upsert_swarm_tasks(
            "r1",
            new_tasks=[],
            updates=[
                {
                    "task_key": "t1",
                    "status": "QUEUED",
                    "allowed_paths": ["src/a.py", "tests/test_a.py"],
                }
            ],
            lease_token=token,
        )[0]
        assert updated["retry_count"] == 0
        assert updated["remediated_after_attempt_no"] == 1
        assert updated["verifier_agent"] is None and updated["cross_cli_verified"] is None

        # Rule 2 non-widening UNFINISHED -> QUEUED resets retry_count & clears verifier attribution, keeps remediated_after_attempt_no
        db.create_swarm_attempt(tid, "r1", 2, "codex", start_commit="c0", lease_token=token)
        db.update_swarm_task(
            tid,
            status="UNFINISHED",
            retry_count=2,
            verifier_agent="agy",
            cross_cli_verified=True,
            lease_token=token,
        )
        rule2 = db.upsert_swarm_tasks(
            "r1",
            new_tasks=[],
            updates=[{"task_key": "t1", "status": "QUEUED"}],
            lease_token=token,
        )[0]
        assert rule2["retry_count"] == 0
        assert rule2["remediated_after_attempt_no"] == 1
        assert rule2["verifier_agent"] is None and rule2["cross_cli_verified"] is None

        # Plain REDO -> QUEUED keeps retry_count and remediated_after_attempt_no unchanged, clears verifier attribution
        db.update_swarm_task(
            tid,
            status="REDO",
            retry_count=1,
            verifier_agent="claude",
            cross_cli_verified=False,
            lease_token=token,
        )
        plain_redo = db.upsert_swarm_tasks(
            "r1",
            new_tasks=[],
            updates=[{"task_key": "t1", "status": "QUEUED"}],
            lease_token=token,
        )[0]
        assert plain_redo["retry_count"] == 1
        assert plain_redo["remediated_after_attempt_no"] == 1
        assert plain_redo["verifier_agent"] is None and plain_redo["cross_cli_verified"] is None

        # update_swarm_task preserves verifier attribution on VERIFYING / UNFINISHED / INVALID / REDO->CANCELLED
        v_row = db.update_swarm_task(
            tid, status="VERIFYING", verifier_agent="agy", lease_token=token
        )
        assert v_row["verifier_agent"] == "agy"
        inv_row = db.update_swarm_task(
            tid, status="INVALID", verifier_agent="agy", cross_cli_verified=True, lease_token=token
        )
        assert inv_row["verifier_agent"] == "agy" and inv_row["cross_cli_verified"] == 1
        canc_post = db.update_swarm_task(tid, status="CANCELLED", lease_token=token)
        assert canc_post["verifier_agent"] == "agy"

        # update_swarm_task(..., remediate=True) resets retry_count, bumps remediated_after_attempt_no, clears verifier attribution
        rem_row = db.update_swarm_task(
            tid, status="QUEUED", remediate=True, lease_token=token
        )
        assert rem_row["retry_count"] == 0
        assert rem_row["remediated_after_attempt_no"] == 2
        assert rem_row["verifier_agent"] is None and rem_row["cross_cli_verified"] is None

        # Cancelling pre-verdict VERIFYING clears verifier attribution
        db.update_swarm_task(tid, status="VERIFYING", verifier_agent="codex", lease_token=token)
        canc_pre = db.update_swarm_task(tid, status="CANCELLED", lease_token=token)
        assert canc_pre["verifier_agent"] is None and canc_pre["cross_cli_verified"] is None

        # Bulk INTERRUPTED SQL update (recover_aborted_swarm_run) clears verifier attribution
        db.update_swarm_task(tid, status="VERIFYING", verifier_agent="codex", lease_token=token)
        assert db.recover_aborted_swarm_run(
            "r1", status="INTERRUPTED", stop_reason="abort", lease_token=token
        )
        after_abort = db.get_swarm_task(tid)
        assert after_abort is not None and after_abort["status"] == "INTERRUPTED"
        assert after_abort["verifier_agent"] is None and after_abort["cross_cli_verified"] is None

        # ?mode=ro ReadOnlyDatabase sees defaults and tier1_failures_json
        ro = ReadOnlyDatabase(rika_dir / "state.sqlite")
        atts = ro.list_swarm_task_attempts("r1", tid)
        assert atts[0]["tier1_failures_json"] == '[["tests/test_a.py", "test_1"]]'
        assert atts[1]["tier1_failures_json"] is None
    finally:
        db.release_lease(token)


def test_list_dirty_agent_names_raw_rows_and_active_cooldowns(tmp_path: Path) -> None:
    import os
    from datetime import datetime, timedelta, timezone
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    db_path = tmp_path / "state.sqlite"
    db = Database(db_path)
    db.init_schema()
    db.ensure_default_room()
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.lease_session("test", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("agy", "ERROR", last_error="timeout", lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, last_error="429 old", lease_token=tok)
        db.set_agent_health("claude", "RATE_LIMITED", cooldown_until=future, last_error="429 live", lease_token=tok)

    ro = ReadOnlyDatabase(db_path)
    # Expired RATE_LIMITED + ERROR are dirty; active unexpired 429 is excluded by default
    assert ro.list_dirty_agent_names(now_utc=now) == {"agy", "codex"}
    assert ro.list_dirty_agent_names(["codex", "claude"], now_utc=now) == {"codex"}
    assert ro.list_dirty_agent_names(include_active_cooldown=True, now_utc=now) == {"agy", "codex", "claude"}
    assert ReadOnlyDatabase(tmp_path / "missing.sqlite").list_dirty_agent_names() == set()


def test_swarm_attempt_error_detail_migration_pre_attempt_ok_clear_and_recovery(
    tmp_path: Path,
) -> None:
    import contextlib
    from rika.blackboard import init_blackboard
    from rika.proc import get_process_create_time

    # 1) Fresh schema has error_detail on swarm_task_attempts
    fresh_dir = init_blackboard(tmp_path / "fresh")
    fresh_db = Database(fresh_dir / "state.sqlite")
    with fresh_db.connect() as conn:
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(swarm_task_attempts)").fetchall()
        }
    assert "error_detail" in cols

    # 2) Legacy DB missing error_detail: ?mode=ro reads error_detail=None, rollback preserves unmigrated state,
    #    and first valid _write_tx upgrades cleanly.
    legacy_path = tmp_path / "legacy.sqlite"
    with contextlib.closing(sqlite3.connect(legacy_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);
            CREATE TABLE active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL, task_id INTEGER, role TEXT);
            CREATE TABLE agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, reported_model TEXT, reported_for_model TEXT, reported_for_effort TEXT, PRIMARY KEY (room_id, agent_name));
            CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT, model TEXT, effort TEXT);
            CREATE TABLE swarm_runs (id TEXT PRIMARY KEY, room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id), goal_md TEXT NOT NULL DEFAULT '', base_branch TEXT NOT NULL DEFAULT '', base_commit TEXT NOT NULL DEFAULT '', integration_branch TEXT NOT NULL DEFAULT '', integration_worktree TEXT NOT NULL DEFAULT '', orchestrator_agent TEXT NOT NULL DEFAULT 'agy', verifier_agent TEXT NOT NULL DEFAULT 'codex', orchestrator_session_id TEXT, orchestrator_decisions_rev INTEGER NOT NULL DEFAULT 0, orchestrator_model TEXT NOT NULL DEFAULT '', orchestrator_effort TEXT NOT NULL DEFAULT '', max_total_workers INTEGER NOT NULL DEFAULT 3, review_plan INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, cycle_count INTEGER NOT NULL DEFAULT 0, no_progress_count INTEGER NOT NULL DEFAULT 0, scope_grace_used INTEGER NOT NULL DEFAULT 0, total_tasks INTEGER NOT NULL DEFAULT 0, total_llm_turns INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', finished_at TEXT, stop_reason TEXT, promoted_at TEXT, cleaned_at TEXT);
            CREATE TABLE swarm_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES swarm_runs(id), task_key TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, acceptance_criteria_json TEXT NOT NULL DEFAULT '[]', allowed_paths_json TEXT NOT NULL DEFAULT '["*"]', depends_on_json TEXT NOT NULL DEFAULT '[]', preferred_agent TEXT, assigned_agent TEXT, verifier_agent TEXT, cross_cli_verified INTEGER, priority INTEGER NOT NULL DEFAULT 100, status TEXT NOT NULL, retry_count INTEGER NOT NULL DEFAULT 0, remediated_after_attempt_no INTEGER NOT NULL DEFAULT 0, rate_limit_count INTEGER NOT NULL DEFAULT 0, last_feedback TEXT, last_diff_path TEXT, merged_base_commit TEXT, merged_commit TEXT, handoff_md TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (run_id, task_key));
            CREATE TABLE swarm_task_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES swarm_tasks(id), run_id TEXT NOT NULL REFERENCES swarm_runs(id), attempt_no INTEGER NOT NULL, worker_agent TEXT NOT NULL, verifier_agent TEXT, worktree_path TEXT, start_commit TEXT NOT NULL, tier1_checks_configured INTEGER NOT NULL DEFAULT 0, tier1_status TEXT, tier1_summary TEXT, tier1_failures_json TEXT, tier2_verdict TEXT, tier2_summary TEXT, verdict_json TEXT, diff_path TEXT, outcome TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT);
            INSERT INTO rooms VALUES ('default', 'default', 'INIT', 'IDLE', 0, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO swarm_runs (id, room_id, goal_md, base_branch, base_commit, integration_branch, integration_worktree, orchestrator_agent, verifier_agent, max_total_workers, status, started_at, updated_at)
            VALUES ('r0', 'default', 'g', 'main', 'c0', 'b', '/tmp', 'agy', 'codex', 1, 'COMPLETED', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO swarm_tasks (id, run_id, task_key, title, description, status, created_at, updated_at)
            VALUES (1, 'r0', 't0', 'T0', '', 'FINISHED', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO swarm_task_attempts (id, task_id, run_id, attempt_no, worker_agent, start_commit, outcome, started_at, finished_at)
            VALUES (1, 1, 'r0', 1, 'agy', 'c0', 'OK', '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z');
            """
        )
        conn.commit()

    mtime_before = legacy_path.stat().st_mtime_ns
    ro_legacy = ReadOnlyDatabase(legacy_path)
    legacy_attempts = ro_legacy.list_swarm_task_attempts("r0", 1)
    assert len(legacy_attempts) == 1
    assert legacy_attempts[0]["error_detail"] is None
    assert legacy_path.stat().st_mtime_ns == mtime_before

    legacy_db = Database(legacy_path)
    with pytest.raises(RuntimeError, match="abort migration"):
        with legacy_db._write_tx():
            raise RuntimeError("abort migration")
    assert legacy_db._schema_migrated is False
    with legacy_db.connect() as conn:
        cols_after_abort = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(swarm_task_attempts)").fetchall()
        }
    assert "error_detail" not in cols_after_abort

    with legacy_db._write_tx():
        pass
    assert legacy_db._schema_migrated is True
    with legacy_db.connect() as conn:
        cols_after_upgrade = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(swarm_task_attempts)").fetchall()
        }
    assert "error_detail" in cols_after_upgrade

    # 3) Pre-attempt failed record, normalization/redaction, OK clearing, merge clearing, and crash recovery
    rika_dir = init_blackboard(tmp_path / "run")
    db = Database(rika_dir / "state.sqlite")
    ro = ReadOnlyDatabase(rika_dir / "state.sqlite")
    tok = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        db.create_swarm_run(
            run_id="r1",
            goal_md="g",
            base_branch="main",
            base_commit="c0",
            integration_branch="rika/swarm/r1/integration",
            integration_worktree=str(tmp_path / "run"),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=2,
            review_plan=False,
            lease_token=tok,
        )
        t1 = db.upsert_swarm_tasks(
            "r1",
            new_tasks=[
                {
                    "task_key": "t1",
                    "title": "T1",
                    "description": "",
                    "acceptance_criteria": [],
                    "allowed_paths": ["*"],
                    "depends_on": [],
                    "preferred_agent": None,
                    "priority": 100,
                }
            ],
            updates=[],
            lease_token=tok,
        )[0]
        tid = int(t1["id"])

        pre_id = db.create_failed_swarm_attempt(
            task_id=tid,
            run_id="r1",
            worker_agent="agy",
            start_commit="",
            error_detail="Pre-attempt setup failed sk-secret1234",
            lease_token=tok,
        )
        pre_row = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == pre_id)
        assert pre_row["attempt_no"] == 1
        assert pre_row["worktree_path"] is None
        assert pre_row["finished_at"] == pre_row["started_at"]
        assert pre_row["outcome"] == "ERROR"
        assert pre_row["tier1_status"] == "SKIPPED"
        assert pre_row["error_detail"] == "Pre-attempt setup failed [REDACTED]"

        att2 = db.create_swarm_attempt(tid, "r1", 2, "codex", start_commit="c0", lease_token=tok)
        db.finish_swarm_attempt(
            att2,
            lease_token=tok,
            outcome="ERROR",
            error_detail="  worker err sk-abc1234  ",
        )
        row2 = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == att2)
        assert row2["error_detail"] == "worker err [REDACTED]"

        att3 = db.create_swarm_attempt(tid, "r1", 3, "codex", start_commit="c0", lease_token=tok)
        db.finish_swarm_attempt(
            att3,
            lease_token=tok,
            outcome="ERROR",
            error_detail="   ",
        )
        row3 = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == att3)
        assert row3["error_detail"] is None

        att4 = db.create_swarm_attempt(tid, "r1", 4, "codex", start_commit="c0", lease_token=tok)
        db.finish_swarm_attempt(
            att4,
            lease_token=tok,
            outcome="OK",
            error_detail="should be cleared",
        )
        row4 = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == att4)
        assert row4["error_detail"] is None

        att5 = db.create_swarm_attempt(tid, "r1", 5, "codex", start_commit="c0", lease_token=tok)
        with db._write_tx(lease_token=tok) as conn:
            conn.execute(
                "UPDATE swarm_task_attempts SET error_detail = ? WHERE id = ?",
                ("stale error on running row", att5),
            )
        db.update_swarm_task(tid, status="VERIFYING", lease_token=tok)
        assert db.finalize_swarm_task_merge(
            run_id="r1",
            task_id=tid,
            attempt_id=att5,
            merged_base_commit="c0",
            merged_commit="c1",
            handoff_md="done",
            tier1_status="PASSED",
            tier1_summary="ok",
            verifier_agent="agy",
            cross_cli_verified=True,
            tier2_summary="ok",
            diff_path=None,
            lease_token=tok,
        ) is True
        row5 = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == att5)
        assert row5["outcome"] == "OK"
        assert row5["error_detail"] is None

        # recover_aborted_swarm_run populates error_detail on RUNNING attempts with secret redaction
        att6 = db.create_swarm_attempt(tid, "r1", 6, "agy", start_commit="c1", lease_token=tok)
        assert db.recover_aborted_swarm_run(
            "r1",
            status="INTERRUPTED",
            stop_reason="Aborted sk-xyz999",
            lease_token=tok,
        ) is True
        row6 = next(a for a in ro.list_swarm_task_attempts("r1", tid) if a["id"] == att6)
        assert row6["outcome"] == "INTERRUPTED"
        assert row6["error_detail"] == "Aborted [REDACTED]"

        # reconcile_startup_recovery populates error_detail via COALESCE(error_detail, ?)
        db.create_swarm_run(
            run_id="r2",
            goal_md="g2",
            base_branch="main",
            base_commit="c0",
            integration_branch="rika/swarm/r2/integration",
            integration_worktree=str(tmp_path / "run"),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=1,
            review_plan=False,
            lease_token=tok,
        )
        t2 = db.upsert_swarm_tasks(
            "r2",
            new_tasks=[
                {
                    "task_key": "t2",
                    "title": "T2",
                    "description": "",
                    "acceptance_criteria": [],
                    "allowed_paths": ["*"],
                    "depends_on": [],
                    "preferred_agent": None,
                    "priority": 100,
                }
            ],
            updates=[],
            lease_token=tok,
        )[0]
        t2_id = int(t2["id"])
        att_rec_blank = db.create_swarm_attempt(
            t2_id, "r2", 1, "agy", start_commit="c0", lease_token=tok
        )
        att_rec_preset = db.create_swarm_attempt(
            t2_id, "r2", 2, "codex", start_commit="c0", lease_token=tok
        )
        with db._write_tx(lease_token=tok) as conn:
            conn.execute(
                "UPDATE swarm_task_attempts SET error_detail = ? WHERE id = ?",
                ("already recorded", att_rec_preset),
            )
    finally:
        db.release_lease(tok)

    db.reconcile_startup_recovery(lambda _pid, _pgid, _ct: True)
    rec_attempts = ro.list_swarm_task_attempts("r2", t2_id)
    rec_blank_row = next(a for a in rec_attempts if a["id"] == att_rec_blank)
    rec_preset_row = next(a for a in rec_attempts if a["id"] == att_rec_preset)
    assert rec_blank_row["outcome"] == "INTERRUPTED"
    assert rec_blank_row["error_detail"] == "Interrupted by process exit / crash recovery"
    assert rec_preset_row["outcome"] == "INTERRUPTED"
    assert rec_preset_row["error_detail"] == "already recorded"


def test_list_dirty_agent_names_expired_last_error_only_and_missing_table(
    tmp_path: Path,
) -> None:
    import contextlib
    from datetime import datetime, timedelta, timezone

    db_path = tmp_path / "state.sqlite"
    db = Database(db_path)
    db.init_schema()
    db.ensure_default_room()
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, lease_token=tok)
        db.set_agent_health("agy", "READY", last_error="stale err", lease_token=tok)
        db.set_agent_health("claude", "READY", lease_token=tok)

    ro = ReadOnlyDatabase(db_path)
    assert ro.list_dirty_agent_names(now_utc=now) == {"codex", "agy"}

    no_health_path = tmp_path / "no_health.sqlite"
    with contextlib.closing(sqlite3.connect(no_health_path)) as conn:
        conn.execute("CREATE TABLE rooms (id TEXT PRIMARY KEY)")
        conn.commit()
    assert ReadOnlyDatabase(no_health_path).list_dirty_agent_names(now_utc=now) == set()







