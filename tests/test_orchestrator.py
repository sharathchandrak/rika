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


def test_post_round_cleanliness_error_marks_failed_and_error_for_repo_and_retry_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "src.py")
    _git(repo, "commit", "-m", "init")
    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "gitignore")

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")
    ok_reply = _brief_reply("Keep clean", "Safe")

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
out_path.write_text({ok_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {ok_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
if Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
print(json.dumps({{"type": "result", "is_error": False, "result": {ok_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    import rika.orchestrator as orch
    from rika.cleanliness import CleanlinessError

    # 1) CleanlinessError on repo_root post-round check
    def _boom_repo(*args, **kwargs):
        del args, kwargs
        raise CleanlinessError("simulated post-round git failure")

    monkeypatch.setattr(orch, "verify_cleanliness_unchanged", _boom_repo)
    with pytest.raises(OrchestrationError, match="Cleanliness verification failed"):
        run_council(repo, task="Check CleanlinessError")

    db = Database(repo / ".rika" / "state.sqlite")
    assert db.get_latest_round()["status"] == "FAILED"
    assert db.get_room()["status"] == "ERROR"
    assert db.get_active_session("agy") is None
    with db.connect() as conn:
        err_rows = conn.execute(
            "SELECT summary_md FROM events WHERE author = 'rika' AND type = 'TURN_ERROR'"
        ).fetchall()
        assert len(err_rows) == 1
        assert "Cleanliness verification failed" in err_rows[0]["summary_md"]

    # 2) CleanlinessError on isolated retry_workspace post-round check
    monkeypatch.undo()
    _setup_cache_env(tmp_path, monkeypatch)
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )
    claude_mode.write_text("FAIL", encoding="utf-8")
    r1 = run_council(repo, task="Check retry CleanlinessError")
    assert r1.status == "PARTIAL_OK"

    orig_verify = orch.verify_cleanliness_unchanged
    calls = 0

    def _boom_on_retry_ws(before, workspace_root, include_rika=True):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CleanlinessError("simulated retry workspace failure")
        return orig_verify(before, workspace_root, include_rika=include_rika)

    monkeypatch.setattr(orch, "verify_cleanliness_unchanged", _boom_on_retry_ws)
    claude_mode.write_text("OK", encoding="utf-8")
    with pytest.raises(OrchestrationError, match="Cleanliness verification failed"):
        run_retry(repo)

    assert db.get_latest_round()["status"] == "FAILED"
    assert db.get_room()["status"] == "ERROR"
    assert db.get_active_session("agy") is None
    assert db.get_active_session("codex") is None


def test_retry_missing_prior_turn_ok_artifact_fails_before_create_round_or_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    spawned_marker = tmp_path / "agent_spawned.txt"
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
if Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
Path({repr(str(spawned_marker))}).write_text("codex", encoding="utf-8")
out_path.write_text({codex_reply!r}, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {codex_reply!r}}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
if Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
Path({repr(str(spawned_marker))}).write_text("claude", encoding="utf-8")
sys.exit(1)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    with pytest.raises(OrchestrationError, match="QUORUM_NOT_MET"):
        run_council(repo, task="Missing artifact precheck")

    db = Database(repo / ".rika" / "state.sqlite")
    outcomes = db.list_round_agent_outcomes(1)
    staged_path = Path(outcomes["agy"]["artifact_path"])
    assert staged_path.is_file()
    staged_path.unlink()

    codex_mode.write_text("OK", encoding="utf-8")
    with pytest.raises(OrchestrationError, match="Missing prior TURN_OK artifact"):
        run_retry(repo)

    assert not spawned_marker.exists()
    latest = db.get_latest_round()
    assert latest is not None
    assert latest["attempt_no"] == 1
    assert latest["status"] == "QUORUM_NOT_MET"
    assert db.get_room()["status"] == "IDLE"


def test_resumed_turn_without_cli_session_id_preserves_prior_session_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    agy_r1 = _brief_reply("Agy R1", "Initial")
    agy_r2 = _brief_reply("Agy R2", "Resumed")
    codex_r1 = _brief_reply("Codex R1", "Initial")
    codex_r2 = _brief_reply("Codex R2", "Resumed")
    claude_r1 = _brief_reply("Claude R1", "Initial")
    claude_r2 = _brief_reply("Claude R2", "Resumed")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
if is_resume:
    print(json.dumps({{"event": "init"}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": {agy_r2!r}}}}}), flush=True)
else:
    print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_r1!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
resp = {codex_r2!r} if is_resume else {codex_r1!r}
out_path.write_text(resp, encoding="utf-8")
if not is_resume:
    print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": resp}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _make_claude_script(
        tmp_path,
        f"""
resp = {claude_r2!r} if is_resume else {claude_r1!r}
payload = {{"type": "result", "is_error": False, "result": resp}}
if not is_resume:
    payload["session_id"] = session_id
print(json.dumps(payload), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    r1 = run_council(repo, task="Session ID preservation")
    assert r1.status == "COMPLETED"

    r2 = run_critique(repo)
    assert r2.status == "COMPLETED"

    db = Database(repo / ".rika" / "state.sqlite")
    agy_sess = db.get_active_session("agy")
    codex_sess = db.get_active_session("codex")
    claude_sess = db.get_active_session("claude")
    assert agy_sess is not None
    assert agy_sess["cli_session_id"] == "agy-sess-1"
    assert agy_sess["turn_count"] == 2
    assert codex_sess is not None
    assert codex_sess["cli_session_id"] == "codex-sess-1"
    assert codex_sess["turn_count"] == 2
    assert claude_sess is not None
    assert claude_sess["cli_session_id"] == "claude-sess-1"
    assert claude_sess["turn_count"] == 2


def test_partial_ok_retry_in_round2_critique_filters_manifest_and_injects_r1_delta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("ok = True\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")
    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "gitignore")

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")
    claude_retry_capture = tmp_path / "claude_r2_retry.json"

    agy_r1 = _brief_reply("Agy R1 unique stance", "Choice R1A")
    agy_r2 = _brief_reply("Agy R2 critique", "Choice R2A")
    codex_r1 = _brief_reply("Codex R1 unique stance", "Choice R1B")
    codex_r2 = _brief_reply("Codex R2 critique", "Choice R2B")
    claude_r1 = _brief_reply("Claude R1 unique stance", "Choice R1C")
    claude_r2 = _brief_reply("Claude R2 retry critique", "Choice R2C")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
resp = {agy_r2!r} if is_resume else {agy_r1!r}
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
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
mode = Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    sys.exit(1)
if mode == "CAPTURE_R2":
    Path({repr(str(claude_retry_capture))}).write_text(
        json.dumps({{"prompt": prompt, "cwd": os.getcwd()}}),
        encoding="utf-8",
    )
    resp = {claude_r2!r}
else:
    resp = {claude_r1!r}
print(json.dumps({{"type": "result", "is_error": False, "result": resp, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    r1 = run_council(repo, task="Design architecture")
    assert r1.status == "COMPLETED"

    claude_mode.write_text("FAIL", encoding="utf-8")
    r2 = run_critique(repo)
    assert r2.round_no == 2
    assert r2.status == "PARTIAL_OK"
    assert (repo / ".rika" / "artifacts" / "r2_agy.md").is_file()
    assert (repo / ".rika" / "artifacts" / "r2_codex.md").is_file()

    claude_mode.write_text("CAPTURE_R2", encoding="utf-8")
    r2_retry = run_retry(repo)
    assert r2_retry.round_no == 2
    assert r2_retry.status == "COMPLETED"
    assert r2_retry.succeeded_agents == ["agy", "codex", "claude"]

    captured = json.loads(claude_retry_capture.read_text(encoding="utf-8"))
    prompt_text = captured["prompt"]
    assert ".rika/artifacts/r1_agy.md" in prompt_text
    assert ".rika/artifacts/r1_codex.md" in prompt_text
    assert ".rika/artifacts/r1_claude.md" in prompt_text
    assert "r2_agy.md" not in prompt_text
    assert "r2_codex.md" not in prompt_text
    assert "Agy R1 unique stance" in prompt_text
    assert "Codex R1 unique stance" in prompt_text


@pytest.mark.parametrize("use_unborn_git", [True, False])
def test_partial_ok_retry_in_unborn_head_and_non_git_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_unborn_git: bool,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / ("unborn_repo" if use_unborn_git else "nongit_dir")
    if use_unborn_git:
        _init_git_repo(repo)
    else:
        repo.mkdir()
    (repo / "notes.txt").write_text("hello\n", encoding="utf-8")
    init_blackboard(repo)

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("FAIL", encoding="utf-8")
    capture_file = tmp_path / "retry_cwd.json"

    agy_reply = _brief_reply("Agy design", "Choice A")
    codex_reply = _brief_reply("Codex design", "Choice B")
    claude_reply = _brief_reply("Claude design", "Choice C")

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
if Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
cwd_path = Path(os.getcwd())
Path({repr(str(capture_file))}).write_text(
    json.dumps({{"cwd": str(cwd_path), "has_rika": (cwd_path / ".rika").exists()}}),
    encoding="utf-8",
)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    s1 = run_council(repo, task="Test unborn/non-git retry")
    assert s1.status == "PARTIAL_OK"

    claude_mode.write_text("OK", encoding="utf-8")
    s2 = run_retry(repo)
    assert s2.status == "COMPLETED"
    assert s2.succeeded_agents == ["agy", "codex", "claude"]

    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    assert Path(captured["cwd"]).resolve() != repo.resolve()
    assert captured["has_rika"] is False


def test_deadline_kill_attribution_and_mid_round_disabled_agent_completion(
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
            "round_timeout_sec = 300": "round_timeout_sec = 1",
            "straggler_grace_sec = 45": "straggler_grace_sec = 30",
        },
    )

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("SLEEP", encoding="utf-8")

    agy_reply = _brief_reply("Agy fast", "Option A")
    codex_reply = _brief_reply("Codex fast", "Option B")
    claude_reply = _brief_reply("Claude recovered", "Option C")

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
if Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip() == "SLEEP":
    time.sleep(30)
print(json.dumps({{"type": "result", "is_error": False, "result": {claude_reply!r}, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    # round_timeout_sec (1s) < straggler_grace_sec (30s) -> claude must be deadline_killed
    r1 = run_council(repo, task="Deadline attribution")
    assert r1.status == "PARTIAL_OK"
    db = Database(repo / ".rika" / "state.sqlite")
    with db.connect() as conn:
        timeout_ev = conn.execute(
            "SELECT summary_md FROM events WHERE author = 'claude' AND type = 'TURN_TIMEOUT'"
        ).fetchone()
        assert timeout_ev is not None
        assert "round_timeout_sec" in timeout_ev["summary_md"]

    # Disable codex (which already succeeded in attempt 1) mid-round, then retry claude -> COMPLETED
    cfg_path = repo / ".rika" / "config.toml"
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg_text = cfg_text.replace(
        '[agents.codex]\nadapter = "codex"\nenabled = true',
        '[agents.codex]\nadapter = "codex"\nenabled = false',
    )
    cfg_path.write_text(cfg_text, encoding="utf-8", newline="\n")
    _update_room_config(repo, {"round_timeout_sec = 1": "round_timeout_sec = 30"})
    claude_mode.write_text("OK", encoding="utf-8")

    r1_retry = run_retry(repo)
    assert r1_retry.status == "COMPLETED"
    assert db.get_latest_round()["status"] == "COMPLETED"


def test_cancelled_heartbeat_task_reraises_cancelled_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import rika.orchestrator as orch
    from rika.adapters import get_adapter
    from rika.config import load_config

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    cfg = load_config(repo / ".rika")
    db = Database(repo / ".rika" / "state.sqlite")

    fake_claude = _make_claude_script(tmp_path, "time.sleep(30)\n")
    _patch_fake_binaries(monkeypatch, {"claude": fake_claude})

    async def _cancelled_heartbeat(db_arg: Database, token: str) -> None:
        del db_arg, token
        raise asyncio.CancelledError()

    monkeypatch.setattr(orch, "_heartbeat_loop", _cancelled_heartbeat)

    adapter = get_adapter("claude", cfg.agents["claude"], default_cooldown_sec=cfg.room.default_cooldown_sec)
    turn = orch._PreparedTurn(
        agent_name="claude",
        adapter=adapter,
        prompt="hello",
        session_id=None,
        delivered_seq=0,
        prev_turn_count=0,
        executable="claude",
        stream_log_path=tmp_path / "stream.ndjson",
    )
    plan = orch._RoundPlan(
        command_name="council",
        mode="COUNCIL",
        round_no=1,
        attempt_no=1,
        prior_status=None,
        prior_ok_outcomes={},
        candidate_agents=["claude"],
        enabled_agents=["claude"],
        effective_quorum=1,
        brief_md="test",
        warnings=[],
        is_retry=False,
        force=False,
        allow_partial=False,
        fresh=True,
        room_decisions_rev=0,
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            orch._execute_round_async(
                turns=[turn],
                plan=plan,
                cfg=cfg,
                db=db,
                lease_token="tok",
                execution_cwd=repo,
                staging_dir=tmp_path,
                on_event=None,
            )
        )


def test_prepare_council_plan_validates_contained_brief_md(tmp_path: Path) -> None:
    import rika.orchestrator as orch
    from rika.config import load_config

    repo = tmp_path / "repo"
    init_blackboard(repo)
    rika_dir = repo / ".rika"
    cfg = load_config(rika_dir)
    db = Database(rika_dir / "state.sqlite")

    brief_path = rika_dir / "BRIEF.md"
    brief_path.unlink()
    with pytest.raises(OrchestrationError, match=r"Missing \.rika/BRIEF\.md"):
        orch._prepare_council_plan(rika_dir, cfg, db, task=None, allow_partial=False)

    outside = tmp_path / "outside.md"
    outside.write_text("Secret brief", encoding="utf-8")
    try:
        os.symlink(outside, brief_path)
    except (OSError, NotImplementedError):
        brief_path.mkdir()

    with pytest.raises(OrchestrationError):
        orch._prepare_council_plan(rika_dir, cfg, db, task=None, allow_partial=False)


def test_partial_ok_retry_round2_materializes_filtered_rika_subset_without_round2_or_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("ok = True\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")
    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "gitignore")

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")
    inspect_file = tmp_path / "claude_r2_rika_inspect.json"

    agy_r1 = _brief_reply("Agy R1 unique stance", "Choice R1A")
    agy_r2 = _brief_reply("Agy R2 critique", "Choice R2A")
    codex_r1 = _brief_reply("Codex R1 unique stance", "Choice R1B")
    codex_r2 = _brief_reply("Codex R2 critique", "Choice R2B")
    claude_r1 = _brief_reply("Claude R1 unique stance", "Choice R1C")
    claude_r2 = _brief_reply("Claude R2 retry critique", "Choice R2C")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
resp = {agy_r2!r} if is_resume else {agy_r1!r}
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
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
mode = Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    sys.exit(1)
if mode == "INSPECT_R2":
    rika_dir = Path(os.getcwd()) / ".rika"
    artifacts_dir = rika_dir / "artifacts"
    snapshot = {{
        "rika_exists": rika_dir.is_dir(),
        "brief_exists": (rika_dir / "BRIEF.md").is_file(),
        "decisions_exists": (rika_dir / "DECISIONS.md").is_file(),
        "manifest_text": (rika_dir / "MANIFEST.md").read_text(encoding="utf-8") if (rika_dir / "MANIFEST.md").is_file() else "",
        "r1_agy": (artifacts_dir / "r1_agy.md").read_text(encoding="utf-8") if (artifacts_dir / "r1_agy.md").is_file() else "",
        "r1_codex": (artifacts_dir / "r1_codex.md").read_text(encoding="utf-8") if (artifacts_dir / "r1_codex.md").is_file() else "",
        "r1_claude": (artifacts_dir / "r1_claude.md").read_text(encoding="utf-8") if (artifacts_dir / "r1_claude.md").is_file() else "",
        "r2_agy_exists": (artifacts_dir / "r2_agy.md").exists(),
        "r2_codex_exists": (artifacts_dir / "r2_codex.md").exists(),
        "sqlite_exists": (rika_dir / "state.sqlite").exists(),
        "config_exists": (rika_dir / "config.toml").exists(),
        "deltas_exists": (rika_dir / "deltas").exists(),
        "archive_exists": (rika_dir / "archive").exists(),
    }}
    Path({repr(str(inspect_file))}).write_text(json.dumps(snapshot), encoding="utf-8")
    resp = {claude_r2!r}
else:
    resp = {claude_r1!r}
print(json.dumps({{"type": "result", "is_error": False, "result": resp, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    r1 = run_council(repo, task="Design architecture")
    assert r1.status == "COMPLETED"

    claude_mode.write_text("FAIL", encoding="utf-8")
    r2 = run_critique(repo)
    assert r2.round_no == 2
    assert r2.status == "PARTIAL_OK"

    claude_mode.write_text("INSPECT_R2", encoding="utf-8")
    r2_retry = run_retry(repo)
    assert r2_retry.status == "COMPLETED"

    snap = json.loads(inspect_file.read_text(encoding="utf-8"))
    assert snap["rika_exists"] is True
    assert snap["brief_exists"] is True
    assert snap["decisions_exists"] is True
    assert ".rika/artifacts/r1_agy.md" in snap["manifest_text"]
    assert ".rika/artifacts/r1_codex.md" in snap["manifest_text"]
    assert ".rika/artifacts/r1_claude.md" in snap["manifest_text"]
    assert "r2_" not in snap["manifest_text"]
    assert "Agy R1 unique stance" in snap["r1_agy"]
    assert "Codex R1 unique stance" in snap["r1_codex"]
    assert "Claude R1 unique stance" in snap["r1_claude"]
    assert snap["r2_agy_exists"] is False
    assert snap["r2_codex_exists"] is False
    assert snap["sqlite_exists"] is False
    assert snap["config_exists"] is False
    assert snap["deltas_exists"] is False
    assert snap["archive_exists"] is False


def test_partial_ok_retry_round2_detects_tampering_with_materialized_rika_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("ok = True\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")
    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "gitignore")

    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")

    agy_r1 = _brief_reply("Agy R1 unique stance", "Choice R1A")
    agy_r2 = _brief_reply("Agy R2 critique", "Choice R2A")
    codex_r1 = _brief_reply("Codex R1 unique stance", "Choice R1B")
    codex_r2 = _brief_reply("Codex R2 critique", "Choice R2B")
    claude_r1 = _brief_reply("Claude R1 unique stance", "Choice R1C")
    claude_r2 = _brief_reply("Claude R2 retry critique", "Choice R2C")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
resp = {agy_r2!r} if is_resume else {agy_r1!r}
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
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
mode = Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    sys.exit(1)
if mode == "TAMPER_R2":
    target = Path(os.getcwd()) / ".rika" / "artifacts" / "r1_agy.md"
    target.write_text("tampered content\\n", encoding="utf-8")
    resp = {claude_r2!r}
else:
    resp = {claude_r1!r}
print(json.dumps({{"type": "result", "is_error": False, "result": resp, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    r1 = run_council(repo, task="Design architecture")
    assert r1.status == "COMPLETED"

    claude_mode.write_text("FAIL", encoding="utf-8")
    r2 = run_critique(repo)
    assert r2.round_no == 2
    assert r2.status == "PARTIAL_OK"

    r1_agy_before = (repo / ".rika" / "artifacts" / "r1_agy.md").read_text(encoding="utf-8")
    claude_mode.write_text("TAMPER_R2", encoding="utf-8")
    with pytest.raises(OrchestrationError, match="Read-only cleanliness violation"):
        run_retry(repo)

    db = Database(repo / ".rika" / "state.sqlite")
    latest = db.get_latest_round()
    assert latest is not None and latest["round_no"] == 2
    assert latest["status"] == "FAILED"
    assert db.get_room()["status"] == "ERROR"
    assert (repo / ".rika" / "artifacts" / "r1_agy.md").read_text(encoding="utf-8") == r1_agy_before


def test_orchestrator_config_drift_archives_session_and_tracks_reported_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.config import load_config, save_config

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    cfg = load_config(repo / ".rika")
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="gemini-4-carbon-low",
        effort="low",
    )
    cfg.agents["claude"] = AgentProfileConfig(adapter="claude", enabled=False)
    save_config(repo / ".rika", cfg)

    agy_mode = tmp_path / "agy_mode.txt"
    agy_mode.write_text("WITH_MODEL", encoding="utf-8")
    captures = tmp_path / "captures"
    captures.mkdir()

    agy_r1 = _brief_reply("Agy R1 stance", "Choice A1")
    agy_r2 = _brief_reply("Agy R2 stance", "Choice A2")
    codex_r1 = _brief_reply("Codex R1 stance", "Choice B1")
    codex_r2 = _brief_reply("Codex R2 stance", "Choice B2")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
mode = Path({repr(str(agy_mode))}).read_text(encoding="utf-8").strip()
Path({repr(str(captures))}).joinpath(f"agy_{{len(list(Path({repr(str(captures))}).glob('agy_*.json'))) + 1}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "args": args, "prompt": prompt}}), encoding="utf-8"
)
if mode == "FAIL":
    sys.exit(1)
init_ev = {{"event": "init", "conversation_id": session_id}}
if mode == "WITH_MODEL":
    init_ev["init"] = {{"model": "gemini-4-carbon-low"}}
resp = {agy_r2!r} if mode != "WITH_MODEL" else {agy_r1!r}
print(json.dumps(init_ev), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
resp = {codex_r2!r} if is_resume else {codex_r1!r}
out_path.write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": resp}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})

    r1 = run_council(repo, task="Test config drift")
    assert r1.status == "COMPLETED"
    db = Database(repo / ".rika" / "state.sqlite")
    agy_h1 = db.get_agent_health("agy")
    assert agy_h1["reported_model"] == "gemini-4-carbon-low"
    assert agy_h1["reported_for_model"] == "gemini-4-carbon-low"
    assert agy_h1["reported_for_effort"] == "low"
    agy_s1 = db.get_active_session("agy")
    assert agy_s1 is not None
    assert agy_s1["model"] == "gemini-4-carbon-low"
    assert agy_s1["effort"] == "low"

    # Change config model/effort and omit model from next OK turn -> must force fresh prompt and clear stale reported_model.
    cfg = load_config(repo / ".rika")
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="",
        effort="high",
    )
    save_config(repo / ".rika", cfg)
    agy_mode.write_text("OMIT_MODEL", encoding="utf-8")

    r2 = run_critique(repo)
    assert r2.status == "COMPLETED"
    cap2 = json.loads((captures / "agy_2.json").read_text(encoding="utf-8"))
    assert cap2["is_resume"] is False
    assert "Test config drift" in cap2["prompt"]

    agy_h2 = db.get_agent_health("agy")
    assert agy_h2["reported_model"] is None
    assert agy_h2["reported_for_model"] is None
    assert agy_h2["reported_for_effort"] is None
    agy_s2 = db.get_active_session("agy")
    assert agy_s2 is not None and agy_s2["id"] != agy_s1["id"]
    assert agy_s2["model"] == ""
    assert agy_s2["effort"] == "high"


def test_persist_non_ok_outcomes_tracks_provenance_with_optional_turns_by_agent(
    tmp_path: Path,
) -> None:
    import rika.orchestrator as orch
    from rika.adapters import TurnResult
    from rika.config import RikaConfig

    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    cfg = RikaConfig()
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="gemini-4-carbon-low",
        effort="low",
    )

    with db.lease_session("test", os.getpid(), None) as tok:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.set_agent_health(
            "agy",
            "READY",
            lease_token=tok,
            reported_model="gemini-4-carbon-low",
            configured_model="gemini-4-carbon-low",
            configured_effort="low",
        )
        # With turns_by_agent=None and matching cfg provenance -> preserves reported_model.
        orch._persist_non_ok_outcomes(
            db=db,
            cfg=cfg,
            round_no=1,
            failed_results={
                "agy": TurnResult(
                    status="RATE_LIMITED",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=1,
                    stderr_snippet="429",
                    cooldown_sec=30,
                    duration_ms=5,
                    reported_model=None,
                )
            },
            skipped_cooldowns={},
            lease_token=tok,
        )
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"

        # With turns_by_agent=None and drifted cfg provenance -> clears stale reported_model.
        cfg.agents["agy"] = AgentProfileConfig(
            adapter="agy",
            enabled=True,
            model="other-model",
            effort="low",
        )
        orch._persist_non_ok_outcomes(
            db=db,
            cfg=cfg,
            round_no=1,
            failed_results={
                "agy": TurnResult(
                    status="ERROR",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=1,
                    stderr_snippet="err",
                    cooldown_sec=None,
                    duration_ms=5,
                    reported_model=None,
                )
            },
            skipped_cooldowns={},
            lease_token=tok,
        )
        assert db.get_agent_health("agy")["reported_model"] is None

        # Explicit turns_by_agent override takes precedence over mutated cfg (both match and mismatch).
        db.set_agent_health(
            "agy",
            "READY",
            lease_token=tok,
            reported_model="gemini-4-carbon-low",
            configured_model="gemini-4-carbon-low",
            configured_effort="low",
        )
        cfg.agents["agy"] = AgentProfileConfig(
            adapter="agy",
            enabled=True,
            model="mutated-cfg-model",
            effort="high",
        )
        matching_turn = orch._PreparedTurn(
            agent_name="agy",
            adapter=None,  # type: ignore[arg-type]
            prompt="p",
            session_id=None,
            delivered_seq=0,
            prev_turn_count=0,
            executable="agy",
            stream_log_path=tmp_path / "agy.ndjson",
            configured_model="gemini-4-carbon-low",
            configured_effort="low",
        )
        orch._persist_non_ok_outcomes(
            db=db,
            cfg=cfg,
            round_no=1,
            failed_results={
                "agy": TurnResult(
                    status="RATE_LIMITED",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=1,
                    stderr_snippet="429",
                    cooldown_sec=30,
                    duration_ms=5,
                    reported_model=None,
                )
            },
            skipped_cooldowns={},
            lease_token=tok,
            turns_by_agent={"agy": matching_turn},
        )
        h_preserved = db.get_agent_health("agy")
        assert h_preserved["reported_model"] == "gemini-4-carbon-low"
        assert h_preserved["reported_for_model"] == "gemini-4-carbon-low"
        assert h_preserved["reported_for_effort"] == "low"

        # Now cfg matches stored provenance, while turns_by_agent has drifted model/effort -> clears stale reported_model.
        cfg.agents["agy"] = AgentProfileConfig(
            adapter="agy",
            enabled=True,
            model="gemini-4-carbon-low",
            effort="low",
        )
        drifted_turn = orch._PreparedTurn(
            agent_name="agy",
            adapter=None,  # type: ignore[arg-type]
            prompt="p",
            session_id=None,
            delivered_seq=0,
            prev_turn_count=0,
            executable="agy",
            stream_log_path=tmp_path / "agy.ndjson",
            configured_model="turn-override-model",
            configured_effort="high",
        )
        orch._persist_non_ok_outcomes(
            db=db,
            cfg=cfg,
            round_no=1,
            failed_results={
                "agy": TurnResult(
                    status="ERROR",
                    cli_session_id=None,
                    artifact_path=None,
                    exit_code=1,
                    stderr_snippet="err",
                    cooldown_sec=None,
                    duration_ms=5,
                    reported_model=None,
                )
            },
            skipped_cooldowns={},
            lease_token=tok,
            turns_by_agent={"agy": drifted_turn},
        )
        assert db.get_agent_health("agy")["reported_model"] is None


def test_critique_fresh_true_reconciles_config_drift_and_archives_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.config import load_config, save_config

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)

    cfg = load_config(repo / ".rika")
    cfg.room = cfg.room.model_copy(update={"min_quorum": 1})
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="gemini-4-carbon-low",
        effort="low",
    )
    cfg.agents["claude"] = AgentProfileConfig(adapter="claude", enabled=False)
    save_config(repo / ".rika", cfg)

    agy_mode = tmp_path / "agy_mode.txt"
    agy_mode.write_text("WITH_MODEL", encoding="utf-8")

    agy_r1 = _brief_reply("Agy R1 stance", "Choice A1")
    codex_r1 = _brief_reply("Codex R1 stance", "Choice B1")
    codex_r2 = _brief_reply("Codex R2 stance", "Choice B2")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
mode = Path({repr(str(agy_mode))}).read_text(encoding="utf-8").strip()
if mode == "FAIL":
    sys.exit(1)
print(json.dumps({{"event": "init", "conversation_id": session_id, "init": {{"model": "gemini-4-carbon-low"}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": {agy_r1!r}}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
resp = {codex_r2!r} if is_resume else {codex_r1!r}
out_path.write_text(resp, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": session_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": resp}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})

    r1 = run_council(repo, task="Test fresh critique drift reconciliation")
    assert r1.status == "COMPLETED"
    db = Database(repo / ".rika" / "state.sqlite")
    agy_s1 = db.get_active_session("agy")
    assert agy_s1 is not None and agy_s1["model"] == "gemini-4-carbon-low"
    assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"

    # Mutate agy config and force FAIL during fresh critique with allow_partial=True:
    # reconcile_agent_config_drift must archive agy_s1 and clear stale reported_model even when force_fresh=True.
    cfg = load_config(repo / ".rika")
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="",
        effort="high",
    )
    save_config(repo / ".rika", cfg)
    agy_mode.write_text("FAIL", encoding="utf-8")

    r2 = run_critique(repo, fresh=True, allow_partial=True)
    assert r2.status == "PARTIAL_OK"
    assert db.get_active_session("agy") is None
    assert db.get_agent_health("agy")["reported_model"] is None
    with db.connect() as conn:
        row = conn.execute(
            "SELECT is_active, archived_at FROM agent_sessions WHERE id = ?",
            (agy_s1["id"],),
        ).fetchone()
        assert row is not None and row["is_active"] == 0 and row["archived_at"] is not None


def test_run_council_rejects_placeholder_brief_md_and_placeholder_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    _patch_fake_binaries(monkeypatch, {})
    repo = tmp_path / "repo"
    init_blackboard(repo)

    with pytest.raises(OrchestrationError, match="placeholder"):
        run_council(repo)

    for bad_task in ("   \n", "\ufeff# Brief\n\n", "## brief:"):
        with pytest.raises(OrchestrationError, match="placeholder"):
            run_council(repo, task=bad_task)


def test_phase_compatibility_blocks_council_critique_retry_bakeoff_during_active_swarm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.bakeoff import BakeoffError, run_bakeoff
    from rika.lock import run_lock
    from rika.proc import get_process_create_time
    from rika.queries import check_swarm_phase_compatibility

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "commit gitignore")

    codex_mode = tmp_path / "codex_mode.txt"
    codex_mode.write_text("OK", encoding="utf-8")
    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("OK", encoding="utf-8")

    agy_r1 = _brief_reply("Agy R1", "Choice A1")
    codex_r1 = _brief_reply("Codex R1", "Choice B1")
    claude_r1 = _brief_reply("Claude R1", "Choice C1")
    agy_r2 = _brief_reply("Agy R2", "Choice A2")
    codex_r2 = _brief_reply("Codex R2", "Choice B2")
    claude_r2 = _brief_reply("Claude R2", "Choice C2")

    fake_agy = _make_agy_script(
        tmp_path,
        f"""
if "RIKA_AGENT_SLOT" in os.environ:
    Path("agy_out.txt").write_text("agy bakeoff\\n", encoding="utf-8")
    resp = "bakeoff ok"
else:
    resp = {agy_r2!r} if is_resume else {agy_r1!r}
print(json.dumps({{"event": "init", "conversation_id": session_id}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": session_id, "status": "SUCCESS", "response": resp}}}}), flush=True)
""",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"""
if Path({repr(str(codex_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
if "RIKA_AGENT_SLOT" in os.environ:
    Path("codex_out.txt").write_text("codex bakeoff\\n", encoding="utf-8")
    resp = "bakeoff ok"
else:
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
if Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip() == "FAIL":
    sys.exit(1)
if "RIKA_AGENT_SLOT" in os.environ:
    Path("claude_out.txt").write_text("claude bakeoff\\n", encoding="utf-8")
    resp = "bakeoff ok"
else:
    resp = {claude_r2!r} if is_resume else {claude_r1!r}
print(json.dumps({{"type": "result", "is_error": False, "result": resp, "session_id": session_id}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    # Reach phase=LOCKED with latest_round=QUORUM_NOT_MET (retryable and bakeoff-ready!)
    r1 = run_council(repo, task="Design modular service")
    assert r1.status == "COMPLETED"
    run_lock(repo, title="Use modular service", body="Split components cleanly.")

    codex_mode.write_text("FAIL", encoding="utf-8")
    claude_mode.write_text("FAIL", encoding="utf-8")
    with pytest.raises(OrchestrationError, match="QUORUM_NOT_MET"):
        run_critique(repo)

    db = Database(repo / ".rika" / "state.sqlite")
    assert db.get_room()["phase"] == "LOCKED"
    latest = db.get_latest_round()
    assert latest is not None and latest["status"] == "QUORUM_NOT_MET"

    # Insert active swarm run + hold live 'swarm' lease -> council, critique, retry, bakeoff all blocked
    run_id = "20261216T000000Z-swphase"
    swarm_tok = db.acquire_lease(
        "swarm",
        os.getpid(),
        get_process_create_time(os.getpid()),
        ttl_sec=60,
    )
    try:
        db.create_swarm_run(
            run_id=run_id,
            goal_md="Swarm goal",
            base_branch="master",
            base_commit=_git(repo, "rev-parse", "HEAD").strip(),
            integration_branch=f"rika/swarm/{run_id}/integration",
            integration_worktree="/tmp/wt/integration",
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=2,
            review_plan=False,
            lease_token=swarm_tok,
        )

        with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
            run_council(repo, task="Overwrite brief")
        with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
            run_critique(repo)
        with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
            run_retry(repo)
        with pytest.raises(BakeoffError, match=r"(?i)swarm"):
            run_bakeoff(repo)
    finally:
        db.release_lease(swarm_tok)

    # Release lease with swarm_runs.status = 'INTERRUPTED' (cleaned_at IS NULL AND promoted_at IS NULL):
    # council and critique remain blocked, while retry and bakeoff proceed!
    with db.lease_session("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.update_swarm_run(run_id, status="INTERRUPTED", lease_token=tok)

    with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
        run_council(repo, task="Overwrite brief")
    with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
        run_critique(repo)

    codex_mode.write_text("OK", encoding="utf-8")
    claude_mode.write_text("OK", encoding="utf-8")
    retry_res = run_retry(repo)
    assert retry_res.round_no == 2
    assert retry_res.status == "COMPLETED"

    # Re-lock to test bakeoff proceeding while swarm run is INTERRUPTED
    run_lock(repo, title="Finalize split", body="Ready for bakeoff.")
    bakeoff_res = run_bakeoff(repo)
    assert len(bakeoff_res.results) == 3

    # Also verify shared helper blocks all 4 commands on PAUSING and unblocks once cleaned_at/promoted_at is set
    with db.lease_session("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.update_swarm_run(run_id, status="PAUSING", lease_token=tok)
    for cmd in ("council", "critique", "retry", "bakeoff"):
        with pytest.raises(OrchestrationError, match=r"(?i)swarm"):
            check_swarm_phase_compatibility(db, command=cmd, error_cls=OrchestrationError)

    with db.lease_session("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.update_swarm_run(
            run_id, status="PAUSED", cleaned_at="2026-12-16T01:00:00Z", lease_token=tok
        )
    for cmd in ("council", "critique", "retry", "bakeoff"):
        check_swarm_phase_compatibility(db, command=cmd, error_cls=OrchestrationError)


def test_orchestrator_injects_domain_memory_on_fresh_round_and_skips_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.config import load_config, save_config
    from rika.orchestrator import run_council, run_critique
    from rika.proc import get_process_create_time

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(
        kind="convention",
        title="Always add src/ to sys.path",
        body="Use conftest.py",
        path_prefixes=["*"],
        lease_token=token,
    )
    db.release_lease(token)

    cfg = load_config(repo / ".rika")
    cfg.agents["claude"] = AgentProfileConfig(adapter="claude", enabled=False)
    save_config(repo / ".rika", cfg)
    prompts_seen: Path = tmp_path / "prompts"
    prompts_seen.mkdir()
    fake_agy = _make_agy_script(
        tmp_path,
        f"Path({repr(str(prompts_seen))}).joinpath(f'agy_{{\"res\" if is_resume else \"fresh\"}}.txt').write_text(prompt, encoding='utf-8'); print(json.dumps({{'event':'result','result':{{'conversation_id':session_id,'status':'SUCCESS','response':{_brief_reply('S1','C1')!r}}}}}), flush=True)",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"out_path.write_text({_brief_reply('S2','C2')!r}, encoding='utf-8'); print(json.dumps({{'type':'thread.started','thread_id':session_id}})); print(json.dumps({{'type':'item.completed','item':{{'type':'agent_message','text':{_brief_reply('S2','C2')!r}}}}}))",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    run_council(repo, task="Design app")
    run_critique(repo)
    assert "Always add src/ to sys.path" in (prompts_seen / "agy_fresh.txt").read_text(encoding="utf-8")
    assert "Always add src/ to sys.path" not in (prompts_seen / "agy_res.txt").read_text(encoding="utf-8")
    assert not (repo / ".rika" / "MEMORY.md").exists()


