"""Tests for Rika parallel Blind Council, critique, and isolated retry orchestrator."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import rika.config as rika_config
from rika.adapters import StreamEvent
from rika.blackboard import init_blackboard
from rika.config import AgentProfileConfig
from rika.db import Database
from rika.orchestrator import (
    OrchestrationError,
    RoundRunSummary,
    run_council,
    run_critique,
    run_retry,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return proc.stdout


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Rika Test")
    _git(repo, "config", "user.email", "rika-test@example.com")


def _setup_cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    return cache_dir


def _write_fake_cli(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / f"fake_{name}.py"
    script.write_text(body, encoding="utf-8", newline="\n")
    return script


def _patch_fake_binaries(
    monkeypatch: pytest.MonkeyPatch,
    mapping: dict[str, Path],
) -> None:
    def _fake_resolve(profile: AgentProfileConfig) -> list[str] | None:
        script = mapping.get(profile.adapter)
        if script is None:
            return None
        return [sys.executable, str(script)]

    monkeypatch.setattr(rika_config, "resolve_binary", _fake_resolve)


def _update_room_config(repo_root: Path, replacements: dict[str, str]) -> None:
    cfg_path = repo_root / ".rika" / "config.toml"
    text = cfg_path.read_text(encoding="utf-8")
    for old, new in replacements.items():
        assert old in text, f"Expected {old!r} in config.toml"
        text = text.replace(old, new)
    cfg_path.write_text(text, encoding="utf-8", newline="\n")


def _make_agy_script(tmp_path: Path, behavior_code: str, name: str = "agy") -> Path:
    return _write_fake_cli(
        tmp_path,
        name,
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
prompt = payload["message"]["content"]
is_resume = "-r" in args
session_id = "agy-sess-1"
{behavior_code}
""",
    )


def _make_codex_script(tmp_path: Path, behavior_code: str, name: str = "codex") -> Path:
    return _write_fake_cli(
        tmp_path,
        name,
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
is_resume = "resume" in args
out_path = Path(args[args.index("-o") + 1])
session_id = "codex-sess-1"
{behavior_code}
""",
    )


def _make_claude_script(tmp_path: Path, behavior_code: str, name: str = "claude") -> Path:
    return _write_fake_cli(
        tmp_path,
        name,
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
is_resume = "-r" in args
session_id = "claude-sess-1"
{behavior_code}
""",
    )


def _brief_reply(position: str, choice: str, risk: str = "None", files: list[str] | None = None) -> str:
    payload = {
        "position": position,
        "key_choices": [choice],
        "risks_or_conflicts": [risk],
        "files_referenced": files or ["src/app.py"],
    }
    return (
        "```rika-brief\n"
        + json.dumps(payload)
        + "\n```\n\n## Full Proposal & Tradeoffs\n\n"
        + position
    )


def test_council_quorum_straggler_grace_and_atomic_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    _update_room_config(repo, {"straggler_grace_sec = 45": "straggler_grace_sec = 1"})

    agy_reply = _brief_reply("Use JWT with short TTL", "Stateless access tokens")
    codex_reply = _brief_reply("Use cookie sessions", "HttpOnly SameSite cookies")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        """
time.sleep(30)
print(json.dumps({"type": "result", "is_error": False, "result": "too late", "session_id": session_id}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    stream_events: list[StreamEvent] = []
    summary = run_council(repo, task="Design auth architecture", on_event=stream_events.append)

    assert isinstance(summary, RoundRunSummary)
    assert summary.round_no == 1
    assert summary.attempt_no == 1
    assert summary.mode == "COUNCIL"
    assert summary.status == "PARTIAL_OK"
    assert summary.succeeded_agents == ["agy", "codex"]
    assert summary.failed_agents == ["claude"]
    assert summary.skipped_agents == []
    assert summary.delta_path == repo / ".rika" / "deltas" / "r1_delta.md"

    assert (repo / ".rika" / "BRIEF.md").read_text(encoding="utf-8") == "Design auth architecture"
    assert (repo / ".rika" / "artifacts" / "r1_agy.md").is_file()
    assert (repo / ".rika" / "artifacts" / "r1_codex.md").is_file()
    assert not (repo / ".rika" / "artifacts" / "r1_claude.md").exists()
    assert (repo / ".rika" / "deltas" / "r1_delta.md").is_file()
    delta_text = (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8")
    assert 'agent="agy"' in delta_text
    assert 'agent="codex"' in delta_text
    assert 'agent="claude"' not in delta_text

    manifest_text = (repo / ".rika" / "MANIFEST.md").read_text(encoding="utf-8")
    assert ".rika/artifacts/r1_agy.md" in manifest_text
    assert ".rika/artifacts/r1_codex.md" in manifest_text

    db = Database(repo / ".rika" / "state.sqlite")
    room = db.get_room()
    assert room["phase"] == "COUNCIL"
    assert room["status"] == "IDLE"
    assert room["current_round"] == 1

    claude_health = db.get_agent_health("claude")
    assert claude_health["status"] == "ERROR"
    assert claude_health["last_error"] == "TIMEOUT"
    assert db.get_active_session("claude") is None

    agy_sess = db.get_active_session("agy")
    codex_sess = db.get_active_session("codex")
    assert agy_sess is not None and agy_sess["last_seen_seq"] == 0 and agy_sess["turn_count"] == 1
    assert codex_sess is not None and codex_sess["last_seen_seq"] == 0 and codex_sess["turn_count"] == 1

    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        assert conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone() is None
        events = conn.execute("SELECT author, type FROM events ORDER BY seq ASC").fetchall()
        event_pairs = [(r["author"], r["type"]) for r in events]
        assert ("agy", "TURN_OK") in event_pairs
        assert ("codex", "TURN_OK") in event_pairs
        assert ("claude", "TURN_TIMEOUT") in event_pairs
        assert ("rika", "ROUND_COMPILED") in event_pairs
    assert len(stream_events) > 0


def test_council_cleanliness_taint_marks_failed_and_refuses_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    tracked = repo / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "tracked.py")
    _git(repo, "commit", "-m", "initial commit")

    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "add gitignore")

    ok_reply = _brief_reply("Keep clean", "Read only")
    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {ok_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
Path("tracked.py").write_text("value = 999\\n", encoding="utf-8")
out_path.write_text({ok_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {ok_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
print(json.dumps({{"type": "result", "is_error": False, "result": {ok_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    with pytest.raises(OrchestrationError, match="cleanliness"):
        run_council(repo, task="Audit system")

    assert not (repo / ".rika" / "deltas" / "r1_delta.md").exists()
    assert list((repo / ".rika" / "artifacts").glob("r1_*.md")) == []

    db = Database(repo / ".rika" / "state.sqlite")
    room = db.get_room()
    assert room["status"] == "ERROR"
    assert room["phase"] == "INIT"
    assert room["current_round"] == 0

    latest_round = db.get_latest_round()
    assert latest_round is not None
    assert latest_round["status"] == "FAILED"
    assert db.get_round_delta(1) is None
    with db.connect() as conn:
        err_events = conn.execute(
            "SELECT * FROM events WHERE author = 'rika' AND type = 'TURN_ERROR'"
        ).fetchall()
        assert len(err_events) == 1


def test_retry_partial_ok_uses_isolated_head_worktree_and_recompiles_delta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "src.py")
    _git(repo, "commit", "-m", "initial commit")

    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "gitignore")

    capture_file = tmp_path / "claude_retry_cwd.json"
    mode_flag = tmp_path / "claude_mode.txt"
    mode_flag.write_text("FAIL", encoding="utf-8")

    agy_reply = _brief_reply("Agy design", "Use WAL")
    codex_reply = _brief_reply("Codex design", "Use staging")
    claude_reply = _brief_reply("Claude design", "Use worktree")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
mode = Path({repr(str(mode_flag))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    print(json.dumps({{"type": "result", "is_error": True, "result": "transient failure", "session_id": session_id}}), flush=True)
    sys.exit(1)

cwd_path = Path(os.getcwd())
has_r1_artifacts = list((cwd_path / ".rika" / "artifacts").glob("r1_*.md")) if (cwd_path / ".rika" / "artifacts").is_dir() else []
Path({repr(str(capture_file))}).write_text(
    json.dumps({{"cwd": str(cwd_path), "has_r1_artifacts": bool(has_r1_artifacts), "has_src": (cwd_path / "src.py").is_file()}}),
    encoding="utf-8",
)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    s1 = run_council(repo, task="Design Rika")
    assert s1.status == "PARTIAL_OK"
    assert s1.succeeded_agents == ["agy", "codex"]

    # 0-new-success retry on PARTIAL_OK preserves existing artifacts and raises OrchestrationError
    delta_before = (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8")
    with pytest.raises(OrchestrationError):
        run_retry(repo)
    assert (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8") == delta_before
    db = Database(repo / ".rika" / "state.sqlite")
    assert db.get_latest_round()["status"] == "PARTIAL_OK"
    assert db.get_room()["status"] == "IDLE"

    # Now let claude succeed on retry (attempt_no=3 after failed attempt_no=2)
    mode_flag.write_text("OK", encoding="utf-8")
    s2 = run_retry(repo)
    assert s2.status == "COMPLETED"
    assert s2.attempt_no == 3
    assert s2.succeeded_agents == ["agy", "codex", "claude"]

    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    wt_cwd = Path(captured["cwd"])
    assert wt_cwd.resolve() != repo.resolve()
    assert captured["has_r1_artifacts"] is False
    assert captured["has_src"] is True
    assert not wt_cwd.exists()

    wt_list = _git(repo, "worktree", "list", "--porcelain")
    assert wt_list.count("worktree ") == 1

    # Claude's session must be archived so no active session points to deleted temp worktree
    assert db.get_active_session("claude") is None
    assert (repo / ".rika" / "artifacts" / "r1_claude.md").is_file()

    latest_delta = db.get_round_delta(1)
    assert latest_delta is not None
    assert latest_delta["attempt_no"] == 3
    assert 'agent="agy"' in latest_delta["content_md"]
    assert 'agent="codex"' in latest_delta["content_md"]
    assert 'agent="claude"' in latest_delta["content_md"]
    assert (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8") == latest_delta["content_md"]


def test_retry_quorum_not_met_merges_staged_turn_ok_and_promotes_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    codex_mode = tmp_path / "codex_mode.txt"
    codex_mode.write_text("FAIL", encoding="utf-8")

    agy_reply = _brief_reply("Agy stance", "Fast path")
    codex_reply = _brief_reply("Codex stance", "Safe path")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
mode = Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    print("fatal codex error", file=sys.stderr)
    sys.exit(1)
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        """
print(json.dumps({"type": "result", "is_error": True, "result": "claude error", "session_id": session_id}), flush=True)
sys.exit(1)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    with pytest.raises(OrchestrationError, match="QUORUM_NOT_MET"):
        run_council(repo, task="Design storage")

    db = Database(repo / ".rika" / "state.sqlite")
    room = db.get_room()
    assert room["current_round"] == 0
    assert room["phase"] == "INIT"
    assert room["status"] == "IDLE"
    latest = db.get_latest_round()
    assert latest is not None and latest["status"] == "QUORUM_NOT_MET"
    assert not (repo / ".rika" / "deltas" / "r1_delta.md").exists()
    assert list((repo / ".rika" / "artifacts").glob("r1_*.md")) == []

    outcomes = db.list_round_agent_outcomes(1)
    assert outcomes["agy"]["type"] == "TURN_OK"
    assert outcomes["agy"]["artifact_path"] is not None
    assert Path(outcomes["agy"]["artifact_path"]).is_file()

    # Recover codex and retry -> merges agy staged TURN_OK + codex new TURN_OK
    codex_mode.write_text("OK", encoding="utf-8")
    summary = run_retry(repo)
    assert summary.round_no == 1
    assert summary.attempt_no == 2
    assert summary.status == "PARTIAL_OK"
    assert summary.succeeded_agents == ["agy", "codex"]

    assert (repo / ".rika" / "artifacts" / "r1_agy.md").is_file()
    assert (repo / ".rika" / "artifacts" / "r1_codex.md").is_file()
    assert (repo / ".rika" / "deltas" / "r1_delta.md").is_file()
    room_after = db.get_room()
    assert room_after["current_round"] == 1
    assert room_after["phase"] == "COUNCIL"
    assert room_after["status"] == "IDLE"


def test_critique_cold_critic_phase_guards_and_zero_success_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    # Critique in INIT raises OrchestrationError
    with pytest.raises(OrchestrationError):
        run_critique(repo)

    mode_flag = tmp_path / "mode.txt"
    mode_flag.write_text("ALL_FAIL", encoding="utf-8")
    captures = tmp_path / "captures"
    captures.mkdir()

    agy_r1 = _brief_reply("Agy R1", "Option A")
    agy_r2 = _brief_reply("Agy R2", "Refined A")
    codex_r1 = _brief_reply("Codex R1", "Option B")
    codex_r2 = _brief_reply("Codex R2", "Refined B")
    claude_r2 = _brief_reply("Claude Cold Critique", "Found blind spot")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
mode = Path({repr(str(mode_flag))}).read_text(encoding="utf-8").strip()
if mode == "ALL_FAIL":
    sys.exit(1)
Path({repr(str(captures))}).joinpath(f"agy_{{'r2' if is_resume else 'fresh'}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt}}), encoding="utf-8"
)
resp = {agy_r2!r} if is_resume else {agy_r1!r}
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
mode = Path({repr(str(mode_flag))}).read_text(encoding="utf-8").strip()
if mode == "ALL_FAIL":
    sys.exit(1)
Path({repr(str(captures))}).joinpath(f"codex_{{'r2' if is_resume else 'fresh'}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt}}), encoding="utf-8"
)
resp = {codex_r2!r} if is_resume else {codex_r1!r}
out_path.write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": resp}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
mode = Path({repr(str(mode_flag))}).read_text(encoding="utf-8").strip()
if mode in ("ALL_FAIL", "CLAUDE_FAIL"):
    print(json.dumps({{"type": "result", "is_error": True, "result": "claude down", "session_id": session_id}}), flush=True)
    sys.exit(1)
Path({repr(str(captures))}).joinpath("claude_r2.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt}}), encoding="utf-8"
)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_r2!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    # 0-success council rolls back cleanly
    with pytest.raises(OrchestrationError):
        run_council(repo, task="Initial brief")

    db = Database(repo / ".rika" / "state.sqlite")
    assert db.get_room()["current_round"] == 0
    assert db.get_room()["phase"] == "INIT"
    assert db.get_latest_round()["status"] == "FAILED"
    assert not (repo / ".rika" / "deltas" / "r1_delta.md").exists()

    # Run Round 1 council where agy & codex succeed, claude fails -> PARTIAL_OK (attempt_no=2)
    mode_flag.write_text("CLAUDE_FAIL", encoding="utf-8")
    r1 = run_council(repo, task="Initial brief")
    assert r1.status == "PARTIAL_OK"
    assert r1.attempt_no == 2

    # Calling council with task after Round 1 raises OrchestrationError and preserves BRIEF.md
    with pytest.raises(OrchestrationError):
        run_council(repo, task="Overwrite brief")
    assert (repo / ".rika" / "BRIEF.md").read_text(encoding="utf-8") == "Initial brief"

    # Claude recovers for Round 2 critique -> Cold Critic
    mode_flag.write_text("ALL_OK", encoding="utf-8")
    r2 = run_critique(repo)
    assert r2.round_no == 2
    assert r2.mode == "CRITIQUE"
    assert r2.status == "COMPLETED"
    assert r2.succeeded_agents == ["agy", "codex", "claude"]

    claude_r2_cap = json.loads((captures / "claude_r2.json").read_text(encoding="utf-8"))
    assert claude_r2_cap["is_resume"] is False
    assert "Independent Cold Critic" in claude_r2_cap["prompt"]

    agy_r2_cap = json.loads((captures / "agy_r2.json").read_text(encoding="utf-8"))
    assert agy_r2_cap["is_resume"] is True

    r1_seq = db.get_round_delta(1)["seq"]
    r2_seq = db.get_round_delta(2)["seq"]
    assert db.get_active_session("agy")["last_seen_seq"] == r1_seq
    assert db.get_active_session("codex")["last_seen_seq"] == r1_seq
    assert db.get_active_session("claude")["last_seen_seq"] == r1_seq

    # Round 3 critique with --fresh archives existing sessions and delivers r2_delta
    r3 = run_critique(repo, fresh=True)
    assert r3.round_no == 3
    assert r3.status == "COMPLETED"
    assert db.get_active_session("agy")["turn_count"] == 1
    assert db.get_active_session("agy")["last_seen_seq"] == r2_seq


def test_retry_preflight_cooldown_and_force_and_schema_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("RATE_LIMIT", encoding="utf-8")

    agy_reply = _brief_reply("Agy ok", "Choice 1")
    codex_reply = "Plain unstructured proposal without rika-brief block.\n- Bullet one"

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        """
mode = Path(%r).read_text(encoding="utf-8").strip()
if mode == "RATE_LIMIT":
    print("HTTP 429 rate limit exceeded, retry_after: 120", file=sys.stderr)
    sys.exit(1)
print(json.dumps({"type": "result", "is_error": False, "result": %r, "session_id": session_id}), flush=True)
"""
        % (str(claude_mode), _brief_reply("Claude recovered", "Forced retry")),
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    s1 = run_council(repo, task="Check cooldown and fallback")
    assert s1.status == "PARTIAL_OK"
    assert any("codex" in w and "SCHEMA_WARNING" in w for w in s1.warnings)
    delta_1 = (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8")
    assert "[UNVALIDATED FALLBACK]" in delta_1

    db = Database(repo / ".rika" / "state.sqlite")
    assert db.get_agent_health("claude")["status"] == "RATE_LIMITED"
    assert db.get_agent_health("claude")["cooldown_until"] is not None

    with db.connect() as conn:
        schema_warnings = conn.execute(
            "SELECT * FROM events WHERE author = 'codex' AND type = 'SCHEMA_WARNING'"
        ).fetchall()
        assert len(schema_warnings) == 1

    # Retry without --force skips cooled-down claude BEFORE create_round
    with pytest.raises(OrchestrationError, match="cooldown"):
        run_retry(repo)

    latest = db.get_latest_round()
    assert latest is not None
    assert latest["attempt_no"] == 1
    assert latest["status"] == "PARTIAL_OK"
    assert db.get_room()["status"] == "IDLE"
    with db.connect() as conn:
        skipped_events = conn.execute(
            "SELECT * FROM events WHERE author = 'claude' AND type = 'COOLDOWN_SKIPPED'"
        ).fetchall()
        assert len(skipped_events) == 1

    # Retry with force=True runs claude and completes round
    claude_mode.write_text("OK", encoding="utf-8")
    s2 = run_retry(repo, force=True)
    assert s2.status == "COMPLETED"
    assert s2.attempt_no == 2
    assert db.get_agent_health("claude")["status"] == "READY"


def test_retry_from_locked_allows_quorum_not_met_and_blocks_partial_ok(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    codex_mode = tmp_path / "codex_mode.txt"
    codex_mode.write_text("OK", encoding="utf-8")
    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")

    agy_reply = _brief_reply("Agy proposal", "Option 1")
    codex_reply = _brief_reply("Codex proposal", "Option 2")
    claude_reply = _brief_reply("Claude proposal", "Option 3")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
if Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
if Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    # Round 1 PARTIAL_OK -> then lock decision -> retry on PARTIAL_OK must be blocked
    claude_mode.write_text("FAIL", encoding="utf-8")
    r1 = run_council(repo, task="Architecture brief")
    assert r1.status == "PARTIAL_OK"

    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("lock", os.getpid(), None)
    db.lock_decision("Use SQLite", "Canonical store", None, tok)
    db.release_lease(tok)
    assert db.get_room()["phase"] == "LOCKED"

    with pytest.raises(OrchestrationError, match="LOCKED"):
        run_retry(repo)

    # Open Round 2 critique from LOCKED with 1 OK / 2 FAIL -> QUORUM_NOT_MET (stays LOCKED)
    codex_mode.write_text("FAIL", encoding="utf-8")
    with pytest.raises(OrchestrationError, match="QUORUM_NOT_MET"):
        run_critique(repo)
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_latest_round()["status"] == "QUORUM_NOT_MET"

    # Retry QUORUM_NOT_MET from LOCKED succeeds and transitions LOCKED -> CRITIQUE
    codex_mode.write_text("OK", encoding="utf-8")
    claude_mode.write_text("OK", encoding="utf-8")
    r2 = run_retry(repo)
    assert r2.round_no == 2
    assert r2.mode == "CRITIQUE"
    assert r2.status == "COMPLETED"
    assert db.get_room()["phase"] == "CRITIQUE"
    assert db.get_room()["current_round"] == 2


def test_allow_partial_retry_quorum_guard_and_heartbeat_loss_aborts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    _update_room_config(
        repo,
        {
            "min_quorum = 2": "min_quorum = 3",
            "straggler_grace_sec = 45": "straggler_grace_sec = 0",
        },
    )

    codex_mode = tmp_path / "codex_mode.txt"
    codex_mode.write_text("FAIL", encoding="utf-8")
    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("FAIL", encoding="utf-8")

    agy_reply = _brief_reply("Agy only", "Solo partial")
    codex_reply = _brief_reply("Codex fast", "Fast recovery")
    claude_reply = _brief_reply("Claude slightly slower", "Recovered before grace")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_reply!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
if Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
mode = Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    sys.exit(1)
if mode == "SLEEP":
    time.sleep(30)
if mode == "DELAY_OK":
    time.sleep(0.5)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    # 1/3 with --allow-partial succeeds -> PARTIAL_OK
    r1 = run_council(repo, task="Partial test", allow_partial=True)
    assert r1.status == "PARTIAL_OK"
    assert r1.succeeded_agents == ["agy"]

    # Retry with min_quorum=3 and straggler_grace_sec=0: codex finishes immediately (1+1=2 < 3),
    # so claude (0.5s) MUST NOT be killed prematurely!
    codex_mode.write_text("OK", encoding="utf-8")
    claude_mode.write_text("DELAY_OK", encoding="utf-8")
    r1_retry = run_retry(repo)
    assert r1_retry.status == "COMPLETED"
    assert r1_retry.succeeded_agents == ["agy", "codex", "claude"]

    # Test heartbeat LeaseError cancellation on slow turn
    import rika.orchestrator as orch

    monkeypatch.setattr(orch, "_HEARTBEAT_INTERVAL_SEC", 0.1)
    orig_renew = Database.renew_lease

    def _failing_renew(self: Database, lease_token: str, ttl_sec: int = 60, room_id: str = "default") -> None:
        del self, lease_token, ttl_sec, room_id
        from rika.db import LeaseError
        raise LeaseError("simulated lease loss")

    monkeypatch.setattr(Database, "renew_lease", _failing_renew)
    claude_mode.write_text("SLEEP", encoding="utf-8")
    try:
        with pytest.raises(OrchestrationError, match="lease lost"):
            run_critique(repo)
    finally:
        monkeypatch.setattr(Database, "renew_lease", orig_renew)

