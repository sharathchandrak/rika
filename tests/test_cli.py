"""Tests for the Rika CLI entrypoint (`init`, `doctor`, `status`)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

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
                "'rika.proc','rika.ui_server','rika.queries','rika.mcp_server'"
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

