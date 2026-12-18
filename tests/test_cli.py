"""Tests for the Rika CLI entrypoint (`init`, `doctor`, `status`)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import rika.config as rika_config
from rika.adapters.base import AdapterHealth
from rika.cli import app
from rika.config import AgentProfileConfig
from rika.db import Database
from rika.proc import get_process_create_time

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def _patch_fake_health(
    monkeypatch: pytest.MonkeyPatch,
    outcomes: dict[str, AdapterHealth | Exception],
    recorded_calls: list[tuple[str, bool, int]] | None = None,
) -> list[str]:
    """Patch `rika.cli.get_adapter` to return deterministic health probes."""
    called: list[str] = []

    class _FakeAdapter:
        def __init__(self, name: str) -> None:
            self._name = name

        async def check_health(
            self, smoke: bool = False, smoke_timeout_sec: int = 90
        ) -> AdapterHealth:
            called.append(self._name)
            if recorded_calls is not None:
                recorded_calls.append((self._name, smoke, smoke_timeout_sec))
            outcome = outcomes[self._name]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    def _fake_get_adapter(
        name: str,
        profile: AgentProfileConfig,
        default_cooldown_sec: int = 300,
    ) -> _FakeAdapter:
        del profile, default_cooldown_sec
        return _FakeAdapter(name)

    import rika.cli as rika_cli

    monkeypatch.setattr(rika_cli, "get_adapter", _fake_get_adapter)
    return called


def test_doctor_works_before_init_without_creating_rika_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rika_config, "resolve_binary", lambda _profile: None)

    res = CliRunner().invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert not (tmp_path / ".rika").exists()


def test_doctor_handles_git_and_adapter_oserror_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    def _raise_perm(*args, **kwargs):
        raise PermissionError("sandbox denied")

    monkeypatch.setattr(subprocess, "run", _raise_perm)
    _patch_fake_health(
        monkeypatch,
        {
            "agy": PermissionError("cannot spawn agy"),
            "codex": AdapterHealth(
                agent_name="codex",
                found=True,
                binary_path="/usr/bin/codex",
                version="codex 1.0",
                authenticated=False,
                detail="not logged in",
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="Executable not found for adapter 'claude'",
            ),
        },
    )

    res = CliRunner().invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert not (tmp_path / ".rika").exists()
    assert "git" in res.output.lower()
    assert "codex" in res.output.lower()


def test_doctor_smoke_fails_when_found_enabled_adapter_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _patch_fake_health(
        monkeypatch,
        {
            "agy": AdapterHealth(
                agent_name="agy",
                found=True,
                binary_path="/usr/bin/agy",
                version="agy 1.5",
                authenticated=True,
                detail="smoke=OK",
            ),
            "codex": AdapterHealth(
                agent_name="codex",
                found=True,
                binary_path="/usr/bin/codex",
                version="codex 1.0",
                authenticated=True,
                detail="logged in; smoke=ERROR: timed out",
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="Executable not found for adapter 'claude'",
            ),
        },
    )

    res = CliRunner().invoke(app, ["doctor", "--smoke"])
    assert res.exit_code == 1
    assert not (tmp_path / ".rika").exists()


def test_doctor_smoke_fails_when_found_adapter_unauthenticated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _patch_fake_health(
        monkeypatch,
        {
            "agy": AdapterHealth(
                agent_name="agy",
                found=True,
                binary_path="/usr/bin/agy",
                version="agy 1.5",
                authenticated=False,
                detail="not logged in",
            ),
            "codex": AdapterHealth(
                agent_name="codex",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
        },
    )

    res = CliRunner().invoke(app, ["doctor", "--smoke"])
    assert res.exit_code == 1


def test_doctor_smoke_passes_and_skips_disabled_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0

    config_path = tmp_path / ".rika" / "config.toml"
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        '[agents.claude]\nadapter = "claude"\nenabled = true',
        '[agents.claude]\nadapter = "claude"\nenabled = false',
    )
    config_path.write_text(config_text, encoding="utf-8")

    called = _patch_fake_health(
        monkeypatch,
        {
            "agy": AdapterHealth(
                agent_name="agy",
                found=True,
                binary_path="/usr/bin/agy",
                version="agy 1.5",
                authenticated=True,
                detail="smoke=OK",
            ),
            "codex": AdapterHealth(
                agent_name="codex",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=True,
                binary_path="/usr/bin/claude",
                version="claude 1.0",
                authenticated=False,
                detail="should be skipped",
            ),
        },
    )

    res = runner.invoke(app, ["doctor", "--smoke"])
    assert res.exit_code == 0
    assert "claude" not in called
    assert "DISABLED" in res.output


def test_doctor_smoke_ignores_error_word_in_auth_detail_and_uses_smoke_ok(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _patch_fake_health(
        monkeypatch,
        {
            "agy": AdapterHealth(
                agent_name="agy",
                found=True,
                binary_path="/usr/bin/agy",
                version="agy 1.5",
                authenticated=True,
                detail="0 errors; smoke=OK",
                smoke_ok=True,
            ),
            "codex": AdapterHealth(
                agent_name="codex",
                found=True,
                binary_path="/usr/bin/codex",
                version="codex 1.0",
                authenticated=True,
                detail="no error reported; smoke=OK",
                smoke_ok=None,
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
        },
    )

    res = CliRunner().invoke(app, ["doctor", "--smoke"])
    assert res.exit_code == 0

    _patch_fake_health(
        monkeypatch,
        {
            "agy": AdapterHealth(
                agent_name="agy",
                found=True,
                binary_path="/usr/bin/agy",
                version="agy 1.5",
                authenticated=True,
                detail="auth=OK",
                smoke_ok=False,
            ),
            "codex": AdapterHealth(
                agent_name="codex",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
            "claude": AdapterHealth(
                agent_name="claude",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="not found",
            ),
        },
    )
    res_fail = CliRunner().invoke(app, ["doctor", "--smoke"])
    assert res_fail.exit_code == 1


def test_status_before_init_exits_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    res = runner.invoke(app, ["status"])
    assert res.exit_code != 0

    res_clear = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_clear.exit_code == 1
    assert "not initialized" in res_clear.output.lower()

    (tmp_path / ".rika").write_text("not a dir", encoding="utf-8")
    res_bad_rika = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_bad_rika.exit_code == 1
    assert "domain state error" in res_bad_rika.output.lower()


def test_init_idempotent_and_status_and_clear_cooldown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert (tmp_path / ".rika" / "state.sqlite").exists()

    # Second init is idempotent and preserves DB state.
    db = Database(tmp_path / ".rika" / "state.sqlite")
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429 too many requests",
    )
    db.set_agent_health(
        "claude",
        "ERROR",
        cooldown_until=None,
        last_error="auth failed",
    )
    db.upsert_session(
        agent_name="codex",
        cli_session_id="codex-sess-1",
        last_seen_seq=3,
        turn_count=3,
        decisions_rev=0,
        cwd=str(tmp_path),
        last_turn_status="RATE_LIMITED",
        last_turn_at="2026-01-01T00:00:00Z",
    )
    assert runner.invoke(app, ["init"]).exit_code == 0

    with db._write_tx() as conn:
        conn.execute(
            """
            INSERT INTO rounds (
                room_id, round_no, attempt_no, mode, status,
                quorum_required, succeeded_count, started_at, finished_at
            ) VALUES ('default', 1, 1, 'COUNCIL', 'COMPLETED', 2, 3, '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO worktrees (
                room_id, run_id, agent_name, branch_name, path, base_commit, status, created_at
            ) VALUES ('default', 'run-1', 'agy', 'rika/run-1/agy', '/tmp/wt/agy', 'abc123', 'PASSED', '2026-01-01T00:02:00Z')
            """
        )

    res = runner.invoke(app, ["status"])
    assert res.exit_code == 0
    assert "INIT" in res.output
    assert "RATE_LIMITED" in res.output
    assert "2099-01-01T00:00:00Z" in res.output
    assert "429 too many requests" in res.output
    assert "COUNCIL" in res.output
    assert "rika/run-1/agy" in res.output
    assert "turns=3" in res.output
    assert "turns=0" in res.output
    agent_lines = [line.strip() for line in res.output.splitlines() if line.startswith("  ")]
    assert any(line.startswith("codex:") and "turns=3" in line for line in agent_lines)
    assert any(line.startswith("agy:") and "turns=0" in line for line in agent_lines)
    assert any(line.startswith("claude:") and "turns=0" in line for line in agent_lines)

    res_clear_one = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_clear_one.exit_code == 0
    assert db.get_agent_health("codex")["status"] == "READY"
    assert db.get_agent_health("claude")["status"] == "ERROR"

    res_clear_all = runner.invoke(app, ["status", "--clear-cooldown", "all"])
    assert res_clear_all.exit_code == 0
    assert db.get_agent_health("claude")["status"] == "READY"

    res_unknown = runner.invoke(app, ["status", "--clear-cooldown", "nonexistent"])
    assert res_unknown.exit_code == 1

    # Agents present in agent_health (even if not in config.toml) are valid clear-cooldown targets.
    db.set_agent_health(
        "legacy_agent",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429",
    )
    res_legacy = runner.invoke(app, ["status", "--clear-cooldown", "legacy_agent"])
    assert res_legacy.exit_code == 0
    assert db.get_agent_health("legacy_agent")["status"] == "READY"


def _seed_stale_recovery_room(tmp_path: Path) -> Path:
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0

    db_path = tmp_path / ".rika" / "state.sqlite"
    db = Database(db_path)
    with db._write_tx() as conn:
        conn.execute(
            "UPDATE rooms SET phase = 'COUNCIL', status = 'RUNNING', current_round = 1 WHERE id = 'default'"
        )
        conn.execute(
            """
            INSERT INTO leases (
                room_id, lease_token, owner_pid, owner_create_time,
                command, acquired_at, heartbeat_at, expires_at
            ) VALUES ('default', 'stale-tok', 999999, 1.0, 'council', '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z', '2020-01-01T00:01:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO rounds (
                room_id, round_no, attempt_no, mode, status,
                quorum_required, succeeded_count, started_at
            ) VALUES ('default', 1, 1, 'COUNCIL', 'RUNNING', 2, 0, '2026-01-01T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO worktrees (
                room_id, run_id, agent_name, branch_name, path, base_commit, status, created_at
            ) VALUES ('default', 'run-crash', 'codex', 'rika/run-crash/codex', '/tmp/wt/codex', 'abc123', 'ACTIVE', '2026-01-01T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO agent_health (
                room_id, agent_name, status, cooldown_until, last_error, updated_at
            ) VALUES ('default', 'codex', 'RATE_LIMITED', '2020-01-01T00:00:00Z', '429 expired', '2020-01-01T00:00:00Z')
            """
        )
    return db_path


def test_status_is_read_only_and_does_not_run_startup_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    db_path = _seed_stale_recovery_room(tmp_path)

    res = CliRunner().invoke(app, ["status"])
    assert res.exit_code == 0
    assert "codex: READY" in res.output
    assert "cooldown_until=2020-01-01T00:00:00Z" not in res.output
    assert "429 expired" not in res.output

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        room = conn.execute("SELECT status FROM rooms WHERE id = 'default'").fetchone()
        assert room is not None and room["status"] == "RUNNING"
        lease = conn.execute("SELECT lease_token FROM leases WHERE room_id = 'default'").fetchone()
        assert lease is not None and lease["lease_token"] == "stale-tok"
        latest_round = conn.execute(
            "SELECT status FROM rounds WHERE room_id = 'default' AND round_no = 1"
        ).fetchone()
        assert latest_round is not None and latest_round["status"] == "RUNNING"
        wt = conn.execute("SELECT status FROM worktrees WHERE room_id = 'default'").fetchone()
        assert wt is not None and wt["status"] == "ACTIVE"
        health = conn.execute(
            "SELECT status, cooldown_until, last_error FROM agent_health WHERE room_id = 'default' AND agent_name = 'codex'"
        ).fetchone()
        assert health is not None
        assert health["status"] == "RATE_LIMITED"
        assert health["cooldown_until"] == "2020-01-01T00:00:00Z"
        assert health["last_error"] == "429 expired"
    finally:
        conn.close()


def test_status_clear_cooldown_runs_reconcile_startup_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    db_path = _seed_stale_recovery_room(tmp_path)

    res = CliRunner().invoke(app, ["status", "--clear-cooldown", "all"])
    assert res.exit_code == 0

    db = Database(db_path)
    room = db.get_room()
    assert room["status"] == "IDLE"
    latest_round = db.get_latest_round()
    assert latest_round is not None
    assert latest_round["status"] == "FAILED"
    worktrees = db.list_worktrees()
    assert worktrees[0]["status"] == "ERROR"
    with db.connect() as conn:
        lease = conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone()
        assert lease is None
        health = conn.execute(
            "SELECT status, cooldown_until, last_error FROM agent_health WHERE room_id = 'default' AND agent_name = 'codex'"
        ).fetchone()
        assert health is not None
        assert health["status"] == "READY"
        assert health["cooldown_until"] is None
        assert health["last_error"] is None


def test_status_clear_cooldown_respects_live_lease_and_releases_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0

    db = Database(tmp_path / ".rika" / "state.sqlite")
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2099-01-01T00:00:00Z",
        last_error="429 too many requests",
    )

    live_token = db.acquire_lease(
        "council",
        os.getpid(),
        get_process_create_time(os.getpid()),
        ttl_sec=60,
    )
    res_blocked = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_blocked.exit_code == 1
    assert "domain lease" in res_blocked.output.lower()
    assert db.get_agent_health("codex")["status"] == "RATE_LIMITED"

    db.release_lease(live_token)
    res_ok = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_ok.exit_code == 0
    assert db.get_agent_health("codex")["status"] == "READY"
    with db.connect() as conn:
        assert conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone() is None


def test_status_clear_cooldown_live_lease_leaves_expired_cooldown_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0

    db_path = tmp_path / ".rika" / "state.sqlite"
    db = Database(db_path)
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="2020-01-01T00:00:00Z",
        last_error="429 expired",
    )

    holder = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    live_token: str | None = None
    try:
        live_token = db.acquire_lease(
            "council",
            holder.pid,
            get_process_create_time(holder.pid),
            ttl_sec=60,
        )
        res = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
        assert res.exit_code == 1
        assert "lease" in res.output.lower()

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT status, cooldown_until, last_error FROM agent_health "
                "WHERE room_id = 'default' AND agent_name = 'codex'"
            ).fetchone()
            assert row is not None
            assert row["status"] == "RATE_LIMITED"
            assert row["cooldown_until"] == "2020-01-01T00:00:00Z"
            assert row["last_error"] == "429 expired"
        finally:
            conn.close()
    finally:
        if live_token is not None:
            db.release_lease(live_token)
        holder.terminate()
        holder.wait(timeout=5)


def test_status_omits_blank_branch_and_path_for_cooldown_skipped_worktrees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0

    db = Database(tmp_path / ".rika" / "state.sqlite")
    with db._write_tx() as conn:
        conn.execute(
            """
            INSERT INTO worktrees (
                room_id, run_id, agent_name, branch_name, path, base_commit, status, check_summary, created_at
            ) VALUES (
                'default', 'run-1', 'agy', 'rika/run-1/agy', '/tmp/wt/agy', 'abc123', 'PASSED', 'OK', '2026-01-01T00:02:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO worktrees (
                room_id, run_id, agent_name, branch_name, path, base_commit, status, check_summary, created_at
            ) VALUES (
                'default', 'run-1', 'claude', '', '', 'abc123', 'ERROR', 'COOLDOWN_SKIPPED', '2026-01-01T00:02:00Z'
            )
            """
        )

    res = runner.invoke(app, ["status"])
    assert res.exit_code == 0
    assert "agy: status=PASSED branch=rika/run-1/agy path=/tmp/wt/agy" in res.output
    assert "claude: status=ERROR detail=COOLDOWN_SKIPPED" in res.output
    assert "branch= " not in res.output
    assert not any(line.rstrip().endswith("path=") for line in res.output.splitlines())


def test_rika_nested_blocks_guarded_commands_with_exit_2_and_exempts_help_print_config_skill_stdout_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RIKA_NESTED", "1")
    runner = CliRunner()
    for args in (
        ["init"],
        ["doctor"],
        ["status"],
        ["council", "x"],
        ["critique"],
        ["retry"],
        ["lock", "--title", "t", "--body", "b"],
        ["bakeoff"],
        ["clean"],
        ["ui"],
        ["skill", "--install", "project"],
        ["skill", "--output", "x.md"],
        ["skill", "--target", "claude"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 2, f"Expected exit 2 for {args}, got {res.exit_code}: {res.output}"
        assert "RIKA_NESTED" in res.output

    assert runner.invoke(app, ["--help"]).exit_code == 0
    assert runner.invoke(app, ["council", "--help"]).exit_code == 0
    assert runner.invoke(app, ["mcp", "--print-config"]).exit_code == 0
    assert runner.invoke(app, ["skill"]).exit_code == 0

    proc = subprocess.run(
        [sys.executable, "-m", "rika.cli", "mcp"],
        input=(
            b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
            b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"rika_status"}}\n'
        ),
        capture_output=True,
        env={**os.environ, "RIKA_NESTED": "1"},
    )
    assert proc.returncode == 0
    out_lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines()]
    assert out_lines[1]["result"] == {"tools": []}
    assert out_lines[2]["result"]["isError"] is True


def test_python_m_rika_and_cli_lazy_imports() -> None:
    help_proc = subprocess.run(
        [sys.executable, "-m", "rika", "--help"],
        capture_output=True,
        text=True,
    )
    assert help_proc.returncode == 0 and "council" in _strip_ansi(help_proc.stdout)

    lazy_proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import rika.cli, sys; "
                "eager = {"
                "'starlette','uvicorn','anyio',"
                "'rika.adapters','rika.bakeoff','rika.blackboard',"
                "'rika.cleanliness','rika.lock','rika.orchestrator',"
                "'rika.proc','rika.ui_server','rika.queries','rika.mcp_server',"
                "'rika.swarm','rika.worktrees','rika.swarm_schemas','rika.memory'"
                "} & set(sys.modules); "
                "print(','.join(sorted(eager)))"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert lazy_proc.stdout.strip() == ""


def test_doctor_forwards_smoke_timeout_and_formats_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    root_help = _strip_ansi(runner.invoke(app, ["--help"]).output)
    assert "Rika — Deterministic multi-agent orchestration domain." in root_help
    doctor_help = _strip_ansi(runner.invoke(app, ["doctor", "--help"]).output)
    assert "--smoke-timeout" in doctor_help

    assert runner.invoke(app, ["init"]).exit_code == 0

    outcomes: dict[str, AdapterHealth | Exception] = {
        "agy": AdapterHealth(
            agent_name="agy",
            found=True,
            binary_path="/usr/bin/agy",
            version="agy 1.5",
            authenticated=True,
            detail="smoke=OK",
            smoke_ok=True,
            configured_model="gemini-4-carbon-low",
            configured_effort="low",
            detected_default_model="gemini-fallback-default",
        ),
        "codex": AdapterHealth(
            agent_name="codex",
            found=True,
            binary_path="/usr/bin/codex",
            version="codex 1.0",
            authenticated=True,
            detail="",
            detected_default_model="gpt-6.3-astra",
            configured_effort="high",
        ),
        "claude": AdapterHealth(
            agent_name="claude",
            found=False,
            binary_path=None,
            version=None,
            authenticated=None,
            detail="not found",
        ),
    }

    calls_default: list[tuple[str, bool, int]] = []
    _patch_fake_health(monkeypatch, outcomes, recorded_calls=calls_default)
    res_default = runner.invoke(app, ["doctor", "--smoke"])
    assert res_default.exit_code == 0, res_default.output
    assert all(timeout == 90 and smoke is True for _, smoke, timeout in calls_default)
    assert (
        "  agy: FOUND path=/usr/bin/agy version=agy 1.5 auth=OK "
        "model=gemini-4-carbon-low effort=low (smoke=OK)"
    ) in res_default.output
    assert "gemini-fallback-default" not in res_default.output
    assert (
        "  codex: FOUND path=/usr/bin/codex version=codex 1.0 auth=OK "
        "model=gpt-6.3-astra(default) effort=high"
    ) in res_default.output

    # Config smoke_timeout_sec is used when --smoke-timeout is omitted; CLI flag overrides it.
    rika_dir = tmp_path / ".rika"
    cfg = rika_config.load_config(rika_dir)
    cfg = cfg.model_copy(
        update={
            "room": cfg.room.model_copy(update={"smoke_timeout_sec": 120}),
            "agents": {
                **cfg.agents,
                "agy": cfg.agents["agy"].model_copy(
                    update={"model": "gemini-4-carbon-low", "effort": "low"}
                ),
                "codex": cfg.agents["codex"].model_copy(
                    update={"model": "gpt-6.3-astra", "effort": "medium"}
                ),
                "claude": cfg.agents["claude"].model_copy(
                    update={"enabled": False, "model": "opus", "effort": "high"}
                ),
            },
        }
    )
    rika_config.save_config(rika_dir, cfg)

    calls_cfg: list[tuple[str, bool, int]] = []
    _patch_fake_health(monkeypatch, outcomes, recorded_calls=calls_cfg)
    res_cfg = runner.invoke(app, ["doctor"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert all(timeout == 120 and smoke is False for _, smoke, timeout in calls_cfg)

    calls_override: list[tuple[str, bool, int]] = []
    _patch_fake_health(
        monkeypatch,
        {
            "agy": PermissionError("cannot spawn agy"),
            "codex": AdapterHealth(
                agent_name="codex",
                found=False,
                binary_path=None,
                version=None,
                authenticated=None,
                detail="Executable not found",
            ),
        },
        recorded_calls=calls_override,
    )
    res_override = runner.invoke(app, ["doctor", "--smoke-timeout", "150"])
    assert res_override.exit_code == 0, res_override.output
    assert all(timeout == 150 for _, _, timeout in calls_override)
    assert "  agy: ERROR - cannot spawn agy model=gemini-4-carbon-low effort=low" in res_override.output
    assert "  codex: MISSING - Executable not found model=gpt-6.3-astra effort=medium" in res_override.output
    assert "  claude: DISABLED (adapter=claude) model=opus effort=high" in res_override.output

    res_bad_timeout = runner.invoke(app, ["doctor", "--smoke-timeout", "0"])
    assert res_bad_timeout.exit_code != 0


def test_status_renders_domain_heading_model_and_effort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    init_res = runner.invoke(app, ["init"])
    assert init_res.exit_code == 0
    assert "Initialized Rika domain at" in init_res.output

    rika_dir = tmp_path / ".rika"
    cfg = rika_config.load_config(rika_dir)
    cfg = cfg.model_copy(
        update={
            "agents": {
                **cfg.agents,
                "agy": cfg.agents["agy"].model_copy(
                    update={"model": "gemini-4-carbon-low", "effort": "low"}
                ),
                "claude": cfg.agents["claude"].model_copy(
                    update={"enabled": False, "model": "opus"}
                ),
            }
        }
    )
    rika_config.save_config(rika_dir, cfg)

    db = Database(tmp_path / ".rika" / "state.sqlite")
    db.set_agent_health(
        "agy",
        "READY",
        reported_model="gemini-4-carbon-high",
        configured_model="gemini-4-carbon-low",
        configured_effort="low",
    )
    db.set_agent_health(
        "codex",
        "READY",
        reported_model="gpt-6.3-astra",
        configured_model="",
        configured_effort="",
    )
    db.set_agent_health("other", "READY")

    res = runner.invoke(app, ["status"])
    assert res.exit_code == 0, res.output
    assert "Domain: phase=INIT status=IDLE current_round=0 decisions_rev=0" in res.output
    assert "Room:" not in res.output
    assert (
        "  agy: READY turns=0 model=gemini-4-carbon-low "
        "(reported=gemini-4-carbon-high) effort=low"
    ) in res.output
    assert "  codex: READY turns=0 model=gpt-6.3-astra (reported)" in res.output
    assert "  claude: READY turns=0 model=opus (disabled)" in res.output
    assert "  other: READY turns=0 model=default (disabled)" in res.output

    # When configured_model == reported_model, status omits redundant "(reported=...)".
    db.set_agent_health(
        "agy",
        "READY",
        reported_model="gemini-4-carbon-low",
        configured_model="gemini-4-carbon-low",
        configured_effort="low",
    )
    res_match = runner.invoke(app, ["status"])
    assert res_match.exit_code == 0, res_match.output
    assert "  agy: READY turns=0 model=gemini-4-carbon-low effort=low\n" in res_match.output


def test_swarm_cli_subcommands_help_nested_guard_and_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rika.cli as rika_cli
    from rika.swarm import SwarmCleanSummary, SwarmError, SwarmPromoteResult, SwarmRunSummary

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    root_help = _strip_ansi(runner.invoke(app, ["--help"]).output)
    assert "swarm" in root_help

    swarm_help_res = runner.invoke(app, ["swarm", "--help"])
    assert swarm_help_res.exit_code == 0, swarm_help_res.output
    swarm_help = _strip_ansi(swarm_help_res.output)
    for subcmd in (
        "start",
        "status",
        "pause",
        "resume",
        "cancel",
        "inject",
        "override",
        "promote",
        "clean",
    ):
        assert subcmd in swarm_help

    start_help = _strip_ansi(runner.invoke(app, ["swarm", "start", "--help"]).output)
    for flag in (
        "--from-brief",
        "--orchestrator",
        "--verifier",
        "--max-workers",
        "--review-plan",
        "--allow-dirty",
    ):
        assert flag in start_help
    assert "--no-review-plan" not in start_help
    assert "--no-allow-dirty" not in start_help
    assert "--no-from-brief" not in start_help

    inject_help = _strip_ansi(runner.invoke(app, ["swarm", "inject", "--help"]).output)
    for flag in (
        "--title",
        "--description",
        "--task-key",
        "--allowed-paths",
        "--depends-on",
        "--acceptance",
        "--preferred-agent",
        "--priority",
    ):
        assert flag in inject_help

    # RIKA_NESTED=1 must exit with code 2 on ALL 9 swarm subcommands (including status)
    with monkeypatch.context() as mp:
        mp.setenv("RIKA_NESTED", "1")
        for args in (
            ["swarm", "start", "goal"],
            ["swarm", "status"],
            ["swarm", "pause"],
            ["swarm", "resume"],
            ["swarm", "cancel"],
            ["swarm", "inject", "--title", "t"],
            ["swarm", "override", "1", "--to", "QUEUED"],
            ["swarm", "promote"],
            ["swarm", "clean"],
        ):
            nested_res = runner.invoke(app, args)
            assert nested_res.exit_code == 2, (
                f"Expected exit 2 for {args}, got {nested_res.exit_code}: {nested_res.output}"
            )
            assert "RIKA_NESTED" in nested_res.output

    # Mutually exclusive goal and --from-brief rejected cleanly
    assert runner.invoke(app, ["init"]).exit_code == 0
    mutex_res = runner.invoke(app, ["swarm", "start", "Some goal", "--from-brief"])
    assert mutex_res.exit_code != 0
    assert "from-brief" in mutex_res.output.lower()

    # Empty swarm status before any run + no Swarm: line in rika status
    base_status = runner.invoke(app, ["status"])
    assert base_status.exit_code == 0, base_status.output
    assert "Swarm:" not in base_status.output

    empty_swarm_status = runner.invoke(app, ["swarm", "status", "--json"])
    assert empty_swarm_status.exit_code == 0, empty_swarm_status.output
    assert json.loads(empty_swarm_status.output)["run"] is None

    # Populate a swarm run to verify `rika status` Swarm: summary line + `rika swarm status --json`
    db = Database(tmp_path / ".rika" / "state.sqlite")
    run_id = "20261216T000000Z-cli1"
    with db.lease_session("swarm", os.getpid(), None) as tok:
        db.create_swarm_run(
            run_id=run_id,
            goal_md="Swarm CLI status test",
            base_branch="main",
            base_commit="abc123",
            integration_branch=f"rika/swarm/{run_id}/integration",
            integration_worktree="/tmp/wt/int",
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=3,
            review_plan=False,
            lease_token=tok,
        )
        tasks = db.upsert_swarm_tasks(
            run_id,
            new_tasks=[
                {
                    "task_key": "t1",
                    "title": "First task",
                    "acceptance_criteria": ["unit tests pass"],
                    "allowed_paths": ["src/a.py"],
                    "depends_on": [],
                }
            ],
            updates=[],
            lease_token=tok,
        )
        db.update_swarm_task(int(tasks[0]["id"]), status="FINISHED", lease_token=tok)
        db.update_swarm_run(run_id, status="COMPLETED", cycle_count=1, lease_token=tok)

    status_with_swarm = runner.invoke(app, ["status"])
    assert status_with_swarm.exit_code == 0, status_with_swarm.output
    assert f"Swarm: run_id={run_id} status=COMPLETED" in status_with_swarm.output

    swarm_status_json = runner.invoke(app, ["swarm", "status", "--json"])
    assert swarm_status_json.exit_code == 0, swarm_status_json.output
    parsed_state = json.loads(swarm_status_json.output)
    assert parsed_state["run"]["id"] == run_id
    assert parsed_state["tasks"][0]["allowed_paths"] == ["src/a.py"]
    assert parsed_state["tasks"][0]["acceptance_criteria"] == ["unit tests pass"]

    swarm_status_human = runner.invoke(app, ["swarm", "status"])
    assert swarm_status_human.exit_code == 0, swarm_status_human.output
    assert run_id in swarm_status_human.output
    assert "t1" in swarm_status_human.output

    # Mocked dispatch verification for mutating swarm subcommands
    recorded: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _mock_start(repo_root: Path, goal: str | None = None, **kwargs: Any) -> SwarmRunSummary:
        recorded.append(("start", (repo_root, goal), kwargs))
        return SwarmRunSummary(
            run_id="r-mock",
            status="COMPLETED",
            base_branch="main",
            integration_branch="rika/swarm/r-mock/integration",
            cycle_count=1,
            total_tasks=2,
            finished_tasks=2,
            unfinished_tasks=0,
            stop_reason=None,
        )

    def _mock_pause(repo_root: Path, *, immediate: bool = False) -> dict[str, Any]:
        recorded.append(("pause", (repo_root,), {"immediate": immediate}))
        return {"run_id": "r-mock", "status": "PAUSING", "queued": True, "control_id": 7}

    def _mock_resume(repo_root: Path) -> SwarmRunSummary:
        recorded.append(("resume", (repo_root,), {}))
        return SwarmRunSummary(
            run_id="r-mock",
            status="COMPLETED",
            base_branch="main",
            integration_branch="rika/swarm/r-mock/integration",
            cycle_count=2,
            total_tasks=2,
            finished_tasks=2,
            unfinished_tasks=0,
            stop_reason=None,
        )

    def _mock_cancel(repo_root: Path) -> dict[str, Any]:
        recorded.append(("cancel", (repo_root,), {}))
        return {"run_id": "r-mock", "status": "CANCELLED", "queued": False, "control_id": 8}

    def _mock_inject(repo_root: Path, **kwargs: Any) -> dict[str, Any]:
        recorded.append(("inject", (repo_root,), kwargs))
        return {
            "run_id": "r-mock",
            "status": "APPLIED",
            "queued": False,
            "control_id": 9,
            "task": {"id": 42, "task_key": kwargs.get("task_key") or "inj-1"},
        }

    def _mock_override(repo_root: Path, task_id: int, **kwargs: Any) -> dict[str, Any]:
        recorded.append(("override", (repo_root, task_id), kwargs))
        return {
            "run_id": "r-mock",
            "status": "APPLIED",
            "queued": False,
            "control_id": 10,
            "task": {"id": task_id, "status": kwargs["to_status"]},
        }

    def _mock_promote(repo_root: Path, **kwargs: Any) -> SwarmPromoteResult:
        recorded.append(("promote", (repo_root,), kwargs))
        return SwarmPromoteResult(
            run_id="r-mock",
            target_branch=kwargs.get("target_branch") or "main",
            merged_commit="deadbeef1234",
            strategy="merge" if kwargs.get("merge") else "ff-only",
        )

    def _mock_clean(repo_root: Path) -> SwarmCleanSummary:
        recorded.append(("clean", (repo_root,), {}))
        return SwarmCleanSummary(
            removed_worktrees=2,
            removed_branches=3,
            pruned_logs=4,
            cleaned_runs=1,
            warnings=[],
        )

    monkeypatch.setattr(rika_cli, "start_swarm", _mock_start, raising=False)
    monkeypatch.setattr(rika_cli, "pause_swarm", _mock_pause, raising=False)
    monkeypatch.setattr(rika_cli, "resume_swarm", _mock_resume, raising=False)
    monkeypatch.setattr(rika_cli, "cancel_swarm", _mock_cancel, raising=False)
    monkeypatch.setattr(rika_cli, "inject_swarm_task", _mock_inject, raising=False)
    monkeypatch.setattr(rika_cli, "override_swarm_task", _mock_override, raising=False)
    monkeypatch.setattr(rika_cli, "promote_swarm", _mock_promote, raising=False)
    monkeypatch.setattr(rika_cli, "clean_swarm", _mock_clean, raising=False)

    assert runner.invoke(app, ["swarm", "start", "Build API"]).exit_code == 0
    assert (
        runner.invoke(
            app,
            [
                "swarm",
                "start",
                "--from-brief",
                "--orchestrator",
                "codex",
                "--verifier",
                "claude",
                "--max-workers",
                "4",
                "--review-plan",
                "--allow-dirty",
            ],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["swarm", "pause", "--immediate"]).exit_code == 0
    assert runner.invoke(app, ["swarm", "resume"]).exit_code == 0
    assert runner.invoke(app, ["swarm", "cancel"]).exit_code == 0
    assert (
        runner.invoke(
            app,
            [
                "swarm",
                "inject",
                "--title",
                "Add auth",
                "--description",
                "JWT flow",
                "--task-key",
                "auth-1",
                "--allowed-paths",
                "src/auth.py",
                "--allowed-paths",
                "tests/test_auth.py",
                "--depends-on",
                "init-1",
                "--acceptance",
                "pytest passes",
                "--acceptance",
                "lint clean",
                "--preferred-agent",
                "codex",
                "--priority",
                "10",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "swarm",
                "override",
                "2",
                "--to",
                "FINISHED",
                "--reason",
                "externally merged",
                "--approve-external",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["swarm", "promote", "--branch", "main", "--merge", "--allow-partial"],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["swarm", "clean"]).exit_code == 0

    assert recorded[0] == (
        "start",
        (tmp_path, "Build API"),
        {
            "from_brief": False,
            "orchestrator_agent": None,
            "verifier_agent": None,
            "max_workers": None,
            "review_plan": False,
            "allow_dirty": False,
        },
    )
    assert recorded[1] == (
        "start",
        (tmp_path, None),
        {
            "from_brief": True,
            "orchestrator_agent": "codex",
            "verifier_agent": "claude",
            "max_workers": 4,
            "review_plan": True,
            "allow_dirty": True,
        },
    )
    assert recorded[2] == ("pause", (tmp_path,), {"immediate": True})
    assert recorded[3] == ("resume", (tmp_path,), {})
    assert recorded[4] == ("cancel", (tmp_path,), {})
    assert recorded[5] == (
        "inject",
        (tmp_path,),
        {
            "title": "Add auth",
            "description": "JWT flow",
            "task_key": "auth-1",
            "allowed_paths": ["src/auth.py", "tests/test_auth.py"],
            "depends_on": ["init-1"],
            "acceptance_criteria": ["pytest passes", "lint clean"],
            "preferred_agent": "codex",
            "priority": 10,
        },
    )
    assert recorded[6] == (
        "override",
        (tmp_path, 2),
        {
            "to_status": "FINISHED",
            "reason": "externally merged",
            "approve_external": True,
        },
    )
    assert recorded[7] == (
        "promote",
        (tmp_path,),
        {"target_branch": "main", "merge": True, "allow_partial": True},
    )
    assert recorded[8] == ("clean", (tmp_path,), {})

    # SwarmError is handled cleanly via _HANDLED_ERROR_SPECS without traceback
    def _fail_start(*args: Any, **kwargs: Any) -> SwarmRunSummary:
        raise SwarmError("Swarm boom", exit_code=3)

    monkeypatch.setattr(rika_cli, "start_swarm", _fail_start, raising=False)
    err_res = runner.invoke(app, ["swarm", "start", "Fail"])
    assert err_res.exit_code == 3
    assert "Swarm boom" in err_res.output


def test_cli_init_handles_lease_error_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner
    from rika.blackboard import init_blackboard
    from rika.cli import app
    from rika.db import Database
    from rika.proc import get_process_create_time

    init_blackboard(tmp_path)
    db = Database(tmp_path / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        monkeypatch.chdir(tmp_path)
        result = CliRunner().invoke(app, ["init"])
        assert result.exit_code != 0
        assert "Traceback" not in result.output
    finally:
        db.release_lease(token)


def test_cli_memory_list_and_clear_lazy_and_nested_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner
    from rika.blackboard import init_blackboard
    from rika.cli import app
    from rika.db import Database
    from rika.memory import sync_memory_md
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    mid = db.upsert_domain_memory(kind="convention", title="Conv A", body="Body A", path_prefixes=["*"], lease_token=token)
    sync_memory_md(tmp_path, db, lease_token=token)
    db.release_lease(token)

    monkeypatch.chdir(tmp_path)
    res_list = CliRunner().invoke(app, ["memory", "list", "--json"])
    assert res_list.exit_code == 0 and "Conv A" in res_list.output
    res_filtered = CliRunner().invoke(app, ["memory", "list", "--kind", "invariant", "--json"])
    assert res_filtered.exit_code == 0 and json.loads(res_filtered.output)["count"] == 0
    assert CliRunner().invoke(app, ["memory", "list", "--kind", "bogus"]).exit_code == 2

    res_clear = CliRunner().invoke(app, ["memory", "clear", str(mid)])
    assert res_clear.exit_code == 0
    assert (rika_dir / "MEMORY.md").read_text(encoding="utf-8") == "# Domain Memory\n\n(none)\n"

    # Clear all when empty also succeeds cleanly
    res_clear_all = CliRunner().invoke(app, ["memory", "clear"])
    assert res_clear_all.exit_code == 0

    monkeypatch.setenv("RIKA_NESTED", "1")
    assert CliRunner().invoke(app, ["memory", "clear"]).exit_code == 2
    assert CliRunner().invoke(app, ["memory", "list"]).exit_code == 2


def test_cli_handled_error_specs_cover_query_error_and_sqlite_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner
    from rika.blackboard import init_blackboard
    from rika.cli import app

    runner = CliRunner()

    # 1) QueryError (RoomNotInitializedError) via `rika memory list` in uninitialized dir
    uninit_dir = tmp_path / "uninit"
    uninit_dir.mkdir()
    monkeypatch.chdir(uninit_dir)
    q_res = runner.invoke(app, ["memory", "list"])
    assert q_res.exit_code == 1
    assert "Error:" in q_res.output
    assert "Traceback" not in q_res.output

    # 2) sqlite3.Error via `rika memory list` against corrupted state.sqlite
    corrupt_dir = tmp_path / "corrupt"
    rika_dir = init_blackboard(corrupt_dir)
    (rika_dir / "state.sqlite").write_bytes(b"not a valid sqlite database")
    monkeypatch.chdir(corrupt_dir)
    s_res = runner.invoke(app, ["memory", "list"])
    assert s_res.exit_code == 1
    assert "Error:" in s_res.output
    assert "Traceback" not in s_res.output


def test_cli_swarm_config_and_doctor_reset_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json as _json
    import os
    from typer.testing import CliRunner
    from rika.adapters import AdapterHealth
    from rika.blackboard import init_blackboard
    from rika.cli import app as cli_app
    from rika.db import Database
    from rika.proc import get_process_create_time

    init_blackboard(tmp_path)
    sub = tmp_path / "pkg"
    sub.mkdir()
    runner = CliRunner()

    # CWD == repo_root required for mutating/reset CLI commands (consistent with status --clear-cooldown)
    monkeypatch.chdir(sub)
    r_sub = runner.invoke(cli_app, ["doctor", "--reset-health"])
    assert r_sub.exit_code == 1

    monkeypatch.chdir(tmp_path)
    r1 = runner.invoke(cli_app, ["swarm", "config", "--max-workers", "4", "--max-concurrent-per-cli", "2", "--test-parallel", "--json"])
    assert r1.exit_code == 0, r1.output
    data = _json.loads(r1.output)
    assert data["max_total_workers"] == 4 and data["max_concurrent_per_cli"] == 2 and data["test_parallel"] is True

    r_bad_workers = runner.invoke(cli_app, ["swarm", "start", "Goal", "--max-workers", "7"])
    assert r_bad_workers.exit_code != 0

    db = Database(tmp_path / ".rika" / "state.sqlite")
    with db.lease_session("t", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("claude", "ERROR", last_error="timeout", lease_token=tok)
        db.set_agent_health("codex", "ERROR", last_error="auth err", lease_token=tok)

    async def _fake_probes(cfg: Any, smoke: bool, smoke_timeout_sec: int = 90) -> dict[str, tuple[AdapterHealth | None, str | None]]:
        return {
            "agy": (AdapterHealth(agent_name="agy", found=True, binary_path="/bin/agy", version="1", authenticated=True, detail="ok"), None),
            "claude": (AdapterHealth(agent_name="claude", found=True, binary_path="/bin/claude", version="1", authenticated=True, detail="ok"), None),
            "codex": (AdapterHealth(agent_name="codex", found=True, binary_path="/bin/codex", version="1", authenticated=False, detail="unauth"), None),
        }

    monkeypatch.setattr("rika.cli._probe_enabled_adapters", _fake_probes)
    r2 = runner.invoke(cli_app, ["doctor", "--reset-health"])
    assert r2.exit_code == 0, r2.output
    assert "Reset health to READY" in r2.output
    assert db.get_agent_health("claude")["status"] == "READY"
    assert db.get_agent_health("codex")["status"] == "ERROR"  # auth=False not cleared


def test_cli_swarm_config_readonly_and_no_test_parallel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib
    from rika.blackboard import init_blackboard

    init_blackboard(tmp_path)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    db_path = tmp_path / ".rika" / "state.sqlite"

    def _snapshot_counts() -> dict[str, int]:
        conn = sqlite3.connect(db_path)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            return {
                tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                for tbl in tables
            }
        finally:
            conn.close()

    before_counts = _snapshot_counts()
    assert before_counts["leases"] == 0

    res_human = runner.invoke(app, ["swarm", "config"])
    assert res_human.exit_code == 0, res_human.output
    assert "test_parallel=False" in _strip_ansi(res_human.output)

    res_json = runner.invoke(app, ["swarm", "config", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.output)["test_parallel"] is False

    after_counts = _snapshot_counts()
    assert after_counts == before_counts
    assert after_counts["leases"] == 0

    res_enable = runner.invoke(app, ["swarm", "config", "--test-parallel", "--json"])
    assert res_enable.exit_code == 0, res_enable.output
    assert json.loads(res_enable.output)["test_parallel"] is True

    res_disable = runner.invoke(app, ["swarm", "config", "--no-test-parallel", "--json"])
    assert res_disable.exit_code == 0, res_disable.output
    assert json.loads(res_disable.output)["test_parallel"] is False

    res_verify = runner.invoke(app, ["swarm", "config", "--json"])
    assert res_verify.exit_code == 0, res_verify.output
    assert json.loads(res_verify.output)["test_parallel"] is False
    parsed_toml = tomllib.loads((tmp_path / ".rika" / "config.toml").read_text(encoding="utf-8"))
    assert parsed_toml["bakeoff"]["test_parallel"] is False


def test_cli_swarm_status_attempt_trail_and_json_error_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.blackboard import init_blackboard

    init_blackboard(tmp_path)
    monkeypatch.chdir(tmp_path)
    db = Database(tmp_path / ".rika" / "state.sqlite")
    with db.lease_session("swarm", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.create_swarm_run(
            run_id="r-cli-att",
            goal_md="Verify attempt diagnostics",
            base_branch="main",
            base_commit="abc123",
            integration_branch="rika/swarm/r-cli-att/integration",
            integration_worktree=str(tmp_path / "wt"),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=2,
            review_plan=False,
            lease_token=tok,
        )
        tasks = db.upsert_swarm_tasks(
            "r-cli-att",
            [
                {"task_key": "t1", "title": "Task One", "status": "FINISHED", "priority": 10},
                {"task_key": "t2", "title": "Task Two", "status": "REDO", "priority": 20},
                {"task_key": "t3", "title": "Task Three", "status": "FINISHED", "priority": 30},
            ],
            [],
            lease_token=tok,
        )
        t1_id, t2_id, t3_id = tasks[0]["id"], tasks[1]["id"], tasks[2]["id"]

        db.create_failed_swarm_attempt(
            task_id=t1_id,
            run_id="r-cli-att",
            worker_agent="agy",
            error_detail="Worker 'agy' failed sk-cli123",
            outcome="ERROR",
            lease_token=tok,
        )
        a1_2 = db.create_swarm_attempt(
            task_id=t1_id,
            run_id="r-cli-att",
            attempt_no=2,
            worker_agent="codex",
            start_commit="abc123",
            lease_token=tok,
        )
        db.finish_swarm_attempt(a1_2, lease_token=tok, outcome="OK")

        db.create_failed_swarm_attempt(
            task_id=t2_id,
            run_id="r-cli-att",
            worker_agent="agy",
            error_detail="first failure hidden",
            outcome="ERROR",
            lease_token=tok,
        )
        db.create_failed_swarm_attempt(
            task_id=t2_id,
            run_id="r-cli-att",
            worker_agent="codex",
            error_detail="second failure kept",
            outcome="TIMEOUT",
            lease_token=tok,
        )
        db.create_failed_swarm_attempt(
            task_id=t2_id,
            run_id="r-cli-att",
            worker_agent="claude",
            error_detail="third failure kept",
            outcome="REDO",
            lease_token=tok,
        )
        db.create_failed_swarm_attempt(
            task_id=t2_id,
            run_id="r-cli-att",
            worker_agent="agy",
            error_detail="fourth failure kept",
            outcome="CONFLICT",
            lease_token=tok,
        )

        a3_1 = db.create_swarm_attempt(
            task_id=t3_id,
            run_id="r-cli-att",
            attempt_no=1,
            worker_agent="claude",
            start_commit="abc123",
            lease_token=tok,
        )
        db.finish_swarm_attempt(a3_1, lease_token=tok, outcome="OK")

    runner = CliRunner()
    res = runner.invoke(app, ["swarm", "status"])
    assert res.exit_code == 0, res.output
    out = _strip_ansi(res.output)
    assert "sk-cli123" not in out
    assert "    attempts: #1 agy=ERROR -> #2 codex=OK" in out
    assert "    error #1 (agy, ERROR): Worker 'agy' failed [REDACTED]" in out
    assert "    attempts: #1 agy=ERROR -> #2 codex=TIMEOUT -> #3 claude=REDO -> #4 agy=CONFLICT" in out
    assert "first failure hidden" not in out
    assert "    error #2 (codex, TIMEOUT): second failure kept" in out
    assert "    error #3 (claude, REDO): third failure kept" in out
    assert "    error #4 (agy, CONFLICT): fourth failure kept" in out

    non_empty_lines = [line for line in out.splitlines() if line.strip()]
    assert "t3 [FINISHED]" in non_empty_lines[-1]

    res_json = runner.invoke(app, ["swarm", "status", "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert "sk-cli123" not in res_json.output
    payload = json.loads(res_json.output)
    attempts = payload["attempts"]
    assert len(attempts) == 7
    assert all("error_detail" in att for att in attempts)
    t1_atts = [att for att in attempts if att["task_id"] == t1_id]
    assert t1_atts[0]["error_detail"] == "Worker 'agy' failed [REDACTED]"
    assert t1_atts[1]["error_detail"] is None
    t3_atts = [att for att in attempts if att["task_id"] == t3_id]
    assert t3_atts[0]["error_detail"] is None





