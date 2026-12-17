"""Tests for Rika parallel out-of-tree git worktree bake-off runner and cleanup."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import rika.config as rika_config
from rika.adapters import StreamEvent
from rika.bakeoff import (
    BakeoffCandidateResult,
    BakeoffError,
    BakeoffRunSummary,
    CleanSummary,
    run_bakeoff,
    run_clean,
)
from rika.blackboard import (
    atomic_write_text,
    compute_repo_hash,
    get_staging_root,
    init_blackboard,
    render_manifest_md,
)
from rika.config import AgentProfileConfig
from rika.db import Database, LeaseError
from rika.lock import run_lock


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


def _write_script(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / f"{name}.py"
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


def _update_config(repo_root: Path, replacements: dict[str, str]) -> None:
    cfg_path = repo_root / ".rika" / "config.toml"
    text = cfg_path.read_text(encoding="utf-8")
    for old, new in replacements.items():
        assert old in text, f"Expected {old!r} in config.toml"
        text = text.replace(old, new)
    cfg_path.write_text(text, encoding="utf-8", newline="\n")


def _prepare_locked_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    cache_dir = _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial commit")

    rika_dir = init_blackboard(repo)
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "add gitignore")

    atomic_write_text(rika_dir / "BRIEF.md", "Implement greeting improvement.\n")
    atomic_write_text(rika_dir / "artifacts" / "r1_agy.md", "# Proposal\nUse greet()\n")
    atomic_write_text(
        rika_dir / "MANIFEST.md",
        render_manifest_md([".rika/artifacts/r1_agy.md"], max_chars=1200),
    )

    db = Database(rika_dir / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), None)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db.release_lease(tok)

    run_lock(repo, title="Keep greet signature", body="Do not break greet().")
    return repo, cache_dir


def test_bakeoff_runs_concurrent_worktrees_captures_untracked_and_committed_diffs_and_redacts_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, cache_dir = _prepare_locked_git_repo(tmp_path, monkeypatch)
    base_commit = _git(repo, "rev-parse", "--verify", "HEAD").strip()

    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), None)
    db.upsert_session(
        "agy",
        "read-only-sess-1",
        last_seen_seq=1,
        turn_count=1,
        decisions_rev=1,
        cwd=str(repo),
        last_turn_status="OK",
        last_turn_at="2026-12-13T00:00:00Z",
        lease_token=tok,
    )
    db.release_lease(tok)

    captures_dir = tmp_path / "captures"
    captures_dir.mkdir()
    check_timeline = tmp_path / "check_timeline.jsonl"

    bootstrap_script = _write_script(
        tmp_path,
        "bootstrap",
        f"""
import json, os, sys
from pathlib import Path

slot = os.environ["RIKA_AGENT_SLOT"]
Path({repr(str(captures_dir))}).joinpath(f"bootstrap_{{slot}}.json").write_text(
    json.dumps({{
        "slot": slot,
        "offset": os.environ["RIKA_PORT_OFFSET"],
        "cwd": os.getcwd(),
    }}),
    encoding="utf-8",
)
""",
    )
    lint_script = _write_script(
        tmp_path,
        "lint",
        f"""
import json, os, sys, time
from pathlib import Path

slot = os.environ["RIKA_AGENT_SLOT"]
start = time.monotonic()
time.sleep(0.05)
end = time.monotonic()
with Path({repr(str(check_timeline))}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"phase": "lint", "slot": slot, "start": start, "end": end}}) + "\\n")
Path({repr(str(captures_dir))}).joinpath(f"lint_{{slot}}.json").write_text(
    json.dumps({{
        "slot": slot,
        "offset": os.environ["RIKA_PORT_OFFSET"],
        "cwd": os.getcwd(),
    }}),
    encoding="utf-8",
)
print("lint ok Authorization: Bearer sk-lint-secret-1234")
""",
    )
    test_script = _write_script(
        tmp_path,
        "test_runner",
        f"""
import json, os, sys, time
from pathlib import Path

slot = os.environ["RIKA_AGENT_SLOT"]
start = time.monotonic()
time.sleep(0.05)
end = time.monotonic()
with Path({repr(str(check_timeline))}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"phase": "test", "slot": slot, "start": start, "end": end}}) + "\\n")
Path({repr(str(captures_dir))}).joinpath(f"test_{{slot}}.json").write_text(
    json.dumps({{
        "slot": slot,
        "offset": os.environ["RIKA_PORT_OFFSET"],
        "cwd": os.getcwd(),
    }}),
    encoding="utf-8",
)
print("2 passed")
""",
    )

    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        f"""
import json, os, subprocess, sys
from pathlib import Path

payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
prompt = payload["message"]["content"]
assert "-r" not in sys.argv[1:]
Path({repr(str(captures_dir))}).joinpath("turn_agy.json").write_text(
    json.dumps({{
        "slot": os.environ["RIKA_AGENT_SLOT"],
        "offset": os.environ["RIKA_PORT_OFFSET"],
        "cwd": os.getcwd(),
        "prompt": prompt,
    }}),
    encoding="utf-8",
)
Path("app.py").write_text("def greet():\\n    return 'hello from agy'\\n", encoding="utf-8")
subprocess.run(["git", "add", "app.py"], check=True)
subprocess.run(["git", "commit", "-m", "agy accidental commit"], check=True)
Path("notes_secret.txt").write_text(
    "OPENAI_API_KEY=sk-live-secret1234\\nAuthorization: Bearer sk-proj-topsecret999\\n",
    encoding="utf-8",
)
print(json.dumps({{"event": "init", "conversation_id": "bakeoff-agy"}}), flush=True)
print("stream secret sk-live-stream8888", file=sys.stderr, flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "bakeoff-agy", "status": "SUCCESS", "response": "done"}}}}), flush=True)
""",
    )

    fake_codex = _write_script(
        tmp_path,
        "fake_codex",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
out_path = Path(args[args.index("-o") + 1])
Path({repr(str(captures_dir))}).joinpath("turn_codex.json").write_text(
    json.dumps({{
        "slot": os.environ["RIKA_AGENT_SLOT"],
        "offset": os.environ["RIKA_PORT_OFFSET"],
        "cwd": os.getcwd(),
        "prompt": prompt,
    }}),
    encoding="utf-8",
)
Path("app.py").write_text("def greet():\\n    return 'hello from codex'\\n", encoding="utf-8")
Path("extra.py").write_text("CODEX_EXTRA = True\\n", encoding="utf-8")
out_path.write_text("done codex", encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "bakeoff-codex"}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "done codex"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )

    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    _update_config(
        repo,
        {
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            "bootstrap_cmd = []": f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(bootstrap_script))}]",
            "lint_cmd = []": f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(lint_script))}]",
            "test_cmd = []": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(test_script))}]",
        },
    )

    events: list[StreamEvent] = []
    summary = run_bakeoff(repo, spec="Keep output concise", on_event=events.append)

    assert isinstance(summary, BakeoffRunSummary)
    assert summary.base_commit == base_commit
    assert summary.warnings == []
    assert len(summary.results) == 2

    by_agent = {r.agent_name: r for r in summary.results}
    for slot_idx, agent_name in enumerate(["agy", "codex"]):
        res = by_agent[agent_name]
        assert isinstance(res, BakeoffCandidateResult)
        assert res.status == "PASSED"
        assert res.check_exit_code == 0
        assert res.branch_name == f"rika/{summary.run_id}/{agent_name}"
        expected_wt = (
            cache_dir / "rika" / "worktrees" / compute_repo_hash(repo) / summary.run_id / agent_name
        )
        assert res.worktree_path.resolve() == expected_wt.resolve()
        assert res.worktree_path.is_dir()
        assert not res.worktree_path.is_relative_to(repo)
        assert res.diff_path == repo / ".rika" / "artifacts" / f"bakeoff_{summary.run_id}_{agent_name}.diff"
        assert res.diff_path.is_file()
        assert "sk-lint-secret-1234" not in res.check_summary

        for phase in ("bootstrap", "lint", "test"):
            cap = json.loads((captures_dir / f"{phase}_{slot_idx}.json").read_text(encoding="utf-8"))
            assert cap["slot"] == str(slot_idx)
            assert cap["offset"] == str(slot_idx * 100)
            assert Path(cap["cwd"]).resolve() == expected_wt.resolve()

        turn_cap = json.loads((captures_dir / f"turn_{agent_name}.json").read_text(encoding="utf-8"))
        assert turn_cap["slot"] == str(slot_idx)
        assert turn_cap["offset"] == str(slot_idx * 100)
        assert Path(turn_cap["cwd"]).resolve() == expected_wt.resolve()
        assert "Keep output concise" in turn_cap["prompt"]
        assert "Keep greet signature" in turn_cap["prompt"]

    # Agent 1 diff must include BOTH committed tracked edit and untracked file with secrets redacted
    agy_diff = by_agent["agy"].diff_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
    assert "hello from agy" in agy_diff
    assert "notes_secret.txt" in agy_diff
    assert "sk-live-secret1234" not in agy_diff
    assert "sk-proj-topsecret999" not in agy_diff
    assert "[REDACTED]" in agy_diff

    # Agent 2 diff must include tracked edit and untracked extra.py
    codex_diff = by_agent["codex"].diff_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
    assert "hello from codex" in codex_diff
    assert "extra.py" in codex_diff
    assert "CODEX_EXTRA = True" in codex_diff

    # Stream logs redacted
    agy_stream = get_staging_root(repo) / "streams" / f"bakeoff_{summary.run_id}_agy.ndjson"
    assert agy_stream.is_file()
    stream_text = agy_stream.read_text(encoding="utf-8")
    assert "sk-live-stream8888" not in stream_text
    assert "[REDACTED]" in stream_text

    # Verification checks serialized when test_parallel = false (no overlapping slot intervals)
    timeline = [json.loads(line) for line in check_timeline.read_text(encoding="utf-8").splitlines()]
    slot0_entries = [e for e in timeline if e["slot"] == "0"]
    slot1_entries = [e for e in timeline if e["slot"] == "1"]
    s0_range = (min(e["start"] for e in slot0_entries), max(e["end"] for e in slot0_entries))
    s1_range = (min(e["start"] for e in slot1_entries), max(e["end"] for e in slot1_entries))
    assert s0_range[1] <= s1_range[0] or s1_range[1] <= s0_range[0]

    # MANIFEST.md includes round + bakeoff diff paths within manifest_max_chars
    manifest_text = (repo / ".rika" / "MANIFEST.md").read_text(encoding="utf-8")
    assert ".rika/artifacts/r1_agy.md" in manifest_text
    assert f".rika/artifacts/bakeoff_{summary.run_id}_agy.diff" in manifest_text
    assert f".rika/artifacts/bakeoff_{summary.run_id}_codex.diff" in manifest_text
    assert len(manifest_text) <= 1200

    # READ_ONLY session preserved untouched; room idle in BAKEOFF; main repo clean
    sess = db.get_active_session("agy")
    assert sess is not None and sess["cli_session_id"] == "read-only-sess-1"
    room = db.get_room()
    assert room["phase"] == "BAKEOFF"
    assert room["status"] == "IDLE"
    assert _git(repo, "status", "--porcelain", "-uall") == ""
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        assert conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone() is None
        wt_rows = conn.execute("SELECT * FROM worktrees ORDER BY id ASC").fetchall()
        assert len(wt_rows) == 2
        assert all(r["status"] == "PASSED" and r["check_exit_code"] == 0 for r in wt_rows)


def test_bakeoff_bootstrap_failure_empty_checks_lint_fail_fast_cooldown_and_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Dirty repo rejected without allow_dirty, allowed with warning ONLY when dirty entries exist
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    with pytest.raises(BakeoffError, match="dirty"):
        run_bakeoff(repo)
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_room()["status"] == "IDLE"

    # Put all agents on cooldown -> COOLDOWN_SKIPPED logged & BakeoffError before mutating phase/status
    future_cd = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    tok = db.acquire_lease("test", os.getpid(), None)
    for agent_name in ("agy", "codex", "claude"):
        db.set_agent_health(agent_name, "RATE_LIMITED", cooldown_until=future_cd, last_error="429", lease_token=tok)
    db.release_lease(tok)

    (repo / "dirty.txt").unlink()
    with pytest.raises(BakeoffError, match="cooldown"):
        run_bakeoff(repo, allow_dirty=True)
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_room()["status"] == "IDLE"
    assert db.list_worktrees() == []
    with db.connect() as conn:
        cd_events = conn.execute("SELECT author FROM events WHERE type = 'COOLDOWN_SKIPPED'").fetchall()
        assert {r["author"] for r in cd_events} == {"agy", "codex", "claude"}

    # Clear cooldown for agy & codex; keep claude cooled down
    tok = db.acquire_lease("test", os.getpid(), None)
    db.clear_cooldown("agy", lease_token=tok)
    db.clear_cooldown("codex", lease_token=tok)
    db.release_lease(tok)

    # 2) Failing / missing bootstrap_cmd marks worktree ERROR and skips spawning agent
    agy_spawned = tmp_path / "agy_spawned.txt"
    codex_spawned = tmp_path / "codex_spawned.txt"
    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        f"""
import json, sys
from pathlib import Path
Path({repr(str(agy_spawned))}).write_text("spawned", encoding="utf-8")
Path("agy_change.txt").write_text("agy ok\\n", encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "ok"}}}}), flush=True)
""",
    )
    fake_codex = _write_script(
        tmp_path,
        "fake_codex",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
out_path = Path(args[args.index("-o") + 1])
Path({repr(str(codex_spawned))}).write_text("spawned", encoding="utf-8")
Path("codex_change.txt").write_text("codex ok\\n", encoding="utf-8")
out_path.write_text("ok", encoding="utf-8")
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "ok"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _write_script(tmp_path, "fake_claude", "import sys; sys.exit(0)\n")
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude})

    # Missing bootstrap executable (OSError)
    _update_config(
        repo,
        {
            "bootstrap_cmd = []": 'bootstrap_cmd = ["definitely_missing_bootstrap_exe_xyz"]',
        },
    )
    summary_missing_bs = run_bakeoff(repo, allow_dirty=True)
    # Clean repo with allow_dirty=True emits NO dirty warning
    assert summary_missing_bs.warnings == []
    assert not agy_spawned.exists()
    assert not codex_spawned.exists()
    res_map = {r.agent_name: r for r in summary_missing_bs.results}
    assert res_map["agy"].status == "ERROR"
    assert res_map["codex"].status == "ERROR"
    assert res_map["claude"].status == "ERROR"
    assert res_map["claude"].branch_name == ""
    assert res_map["claude"].check_summary == "COOLDOWN_SKIPPED"
    wt_list_before_clean = _git(repo, "worktree", "list", "--porcelain")
    assert wt_list_before_clean.count("worktree ") == 3  # main + agy + codex (no claude)

    # Failing bootstrap exit code 1 on slot 0 only
    failing_bs = _write_script(
        tmp_path,
        "failing_bs",
        """
import os, sys
if os.environ["RIKA_AGENT_SLOT"] == "0":
    print("bootstrap failed on slot 0", file=sys.stderr)
    sys.exit(2)
""",
    )
    _update_config(
        repo,
        {
            'bootstrap_cmd = ["definitely_missing_bootstrap_exe_xyz"]': f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(failing_bs))}]",
        },
    )
    # Empty lint_cmd=[] and test_cmd=[] -> slot 1 (codex) passes with check_exit_code=0
    summary_bs_and_empty = run_bakeoff(repo)
    res_map2 = {r.agent_name: r for r in summary_bs_and_empty.results}
    assert res_map2["agy"].status == "ERROR"
    assert res_map2["agy"].check_exit_code == 2
    assert not agy_spawned.exists()
    assert res_map2["codex"].status == "PASSED"
    assert res_map2["codex"].check_exit_code == 0
    assert res_map2["codex"].diff_path is not None and res_map2["codex"].diff_path.is_file()

    # 3) Failing lint_cmd skips test_cmd (fail-fast) and marks worktree FAILED; dirty tree emits warning
    test_marker = tmp_path / "test_ran.txt"
    fail_lint = _write_script(
        tmp_path,
        "fail_lint",
        """
import sys
print("lint error on line 1", file=sys.stderr)
sys.exit(3)
""",
    )
    marker_test = _write_script(
        tmp_path,
        "marker_test",
        f"from pathlib import Path; Path({repr(str(test_marker))}).write_text('ran', encoding='utf-8')\n",
    )
    _update_config(
        repo,
        {
            f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(failing_bs))}]": "bootstrap_cmd = []",
            "lint_cmd = []": f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(fail_lint))}]",
            "test_cmd = []": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(marker_test))}]",
        },
    )
    (repo / "dirty.txt").write_text("dirty again\n", encoding="utf-8")
    summary_lint_fail = run_bakeoff(repo, allow_dirty=True)
    assert len(summary_lint_fail.warnings) == 1
    assert "dirty" in summary_lint_fail.warnings[0].lower()
    assert not test_marker.exists()
    res_map3 = {r.agent_name: r for r in summary_lint_fail.results}
    assert res_map3["agy"].status == "FAILED"
    assert res_map3["agy"].check_exit_code == 3
    assert res_map3["codex"].status == "FAILED"
    assert res_map3["codex"].check_exit_code == 3

    # 4) run_clean removes worktrees + rika/* branches (skipping checked-out branch with warning),
    # marks DB rows CLEANED, rebuilds MANIFEST.md without CLEANED diffs, and clean_all prunes staging
    (repo / "dirty.txt").unlink()
    _git(repo, "checkout", "-b", "rika/manual-checked-out")
    try:
        clean_res = run_clean(repo, clean_all=True)
    finally:
        _git(repo, "checkout", "-")
        _git(repo, "branch", "-D", "rika/manual-checked-out")

    assert isinstance(clean_res, CleanSummary)
    assert clean_res.removed_worktrees == 6  # 3 runs * 2 ready agents (agy, codex)
    assert clean_res.removed_branches == 6
    assert any("rika/manual-checked-out" in w for w in clean_res.warnings)
    assert clean_res.pruned_logs >= 4  # stream .ndjson + bakeoff_* dirs

    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert _git(repo, "branch", "--list", "rika/*").strip() == ""
    all_wts = db.list_worktrees()
    assert len(all_wts) == 9  # 3 runs * 3 agents (including cooled-down claude rows)
    assert all(w["status"] == "CLEANED" and w["cleaned_at"] is not None for w in all_wts)

    manifest_after_clean = (repo / ".rika" / "MANIFEST.md").read_text(encoding="utf-8")
    assert ".rika/artifacts/r1_agy.md" in manifest_after_clean
    assert "bakeoff_" not in manifest_after_clean

    staging_root = get_staging_root(repo)
    streams_dir = staging_root / "streams"
    assert not list(streams_dir.glob("*.ndjson")) if streams_dir.exists() else True
    assert not [p for p in staging_root.iterdir() if p.name.startswith("bakeoff_")]


def test_bakeoff_prevalidation_guards_and_worktree_root_inside_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)

    # Uninitialized repo
    uninit = tmp_path / "uninit"
    uninit.mkdir()
    with pytest.raises(BakeoffError, match="not initialized"):
        run_bakeoff(uninit)

    # Wrong room phase (INIT)
    non_git = tmp_path / "non_git"
    non_git.mkdir()
    init_blackboard(non_git)
    with pytest.raises(BakeoffError, match="phase INIT"):
        run_bakeoff(non_git)

    # Locked room in non-git dir fails git validation without mutating phase/status
    db_ng = Database(non_git / ".rika" / "state.sqlite")
    tok = db_ng.acquire_lease("test", os.getpid(), None)
    db_ng.create_round(1, 1, "COUNCIL", 2, tok)
    db_ng.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db_ng.lock_decision("D1", "Body", None, tok)
    db_ng.release_lease(tok)
    with pytest.raises(BakeoffError, match="git"):
        run_bakeoff(non_git)
    assert db_ng.get_room()["phase"] == "LOCKED"
    assert db_ng.get_room()["status"] == "IDLE"

    # Unborn HEAD git repo fails before mutating room state
    unborn = tmp_path / "unborn"
    _init_git_repo(unborn)
    init_blackboard(unborn)
    db_ub = Database(unborn / ".rika" / "state.sqlite")
    tok = db_ub.acquire_lease("test", os.getpid(), None)
    db_ub.create_round(1, 1, "COUNCIL", 2, tok)
    db_ub.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db_ub.lock_decision("D1", "Body", None, tok)
    db_ub.release_lease(tok)
    with pytest.raises(BakeoffError, match="HEAD"):
        run_bakeoff(unborn)
    assert db_ub.get_room()["phase"] == "LOCKED"
    assert db_ub.get_room()["status"] == "IDLE"

    # worktree_root inside repo_root or .rika/ fails before mutating room state
    repo, _ = _prepare_locked_git_repo(tmp_path / "case_wt", monkeypatch)
    db_repo = Database(repo / ".rika" / "state.sqlite")
    _update_config(repo, {'worktree_root = ""': 'worktree_root = ".worktrees"'})
    with pytest.raises(BakeoffError, match="outside"):
        run_bakeoff(repo)
    assert db_repo.get_room()["phase"] == "LOCKED"
    assert db_repo.get_room()["status"] == "IDLE"

    _update_config(repo, {'worktree_root = ".worktrees"': 'worktree_root = ".rika/wt"'})
    with pytest.raises(BakeoffError, match="outside"):
        run_bakeoff(repo)
    assert db_repo.get_room()["phase"] == "LOCKED"
    assert db_repo.get_room()["status"] == "IDLE"


def test_bakeoff_turn_failure_rate_limit_and_heartbeat_loss_during_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) Turn error & rate-limit handling, plus missing test_cmd OSError handling
    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        """
import sys
print("HTTP 429 rate limit exceeded, retry_after: 60", file=sys.stderr)
sys.exit(1)
""",
    )
    fake_codex = _write_script(
        tmp_path,
        "fake_codex",
        """
import json, sys
from pathlib import Path
args = sys.argv[1:]
out_path = Path(args[args.index("-o") + 1])
Path("app.py").write_text("def greet():\\n    return 'codex edited'\\n", encoding="utf-8")
out_path.write_text("ok", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    _update_config(
        repo,
        {
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            "test_cmd = []": 'test_cmd = ["nonexistent_test_executable_xyz"]',
        },
    )

    summary = run_bakeoff(repo)
    by_agent = {r.agent_name: r for r in summary.results}
    assert by_agent["agy"].status == "ERROR"
    assert by_agent["agy"].diff_path is None
    assert db.get_agent_health("agy")["status"] == "RATE_LIMITED"
    assert by_agent["codex"].status == "FAILED"
    assert by_agent["codex"].diff_path is not None and by_agent["codex"].diff_path.is_file()

    # 2) Heartbeat LeaseError aborts verification check via FIRST_COMPLETED and cleans up
    import rika.bakeoff as bakeoff_mod

    tok = db.acquire_lease("test", os.getpid(), None)
    db.clear_cooldown("agy", lease_token=tok)
    db.release_lease(tok)

    slow_test = _write_script(tmp_path, "slow_test", "import time; time.sleep(30)\n")
    fake_agy_ok = _write_script(
        tmp_path,
        "fake_agy_ok",
        """
import json
from pathlib import Path
Path("app.py").write_text("def greet():\\n    return 'agy ok'\\n", encoding="utf-8")
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy_ok, "codex": fake_codex})
    _update_config(
        repo,
        {
            'test_cmd = ["nonexistent_test_executable_xyz"]': f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(slow_test))}]",
        },
    )

    monkeypatch.setattr(bakeoff_mod, "_HEARTBEAT_INTERVAL_SEC", 0.1)
    orig_renew = Database.renew_lease

    def _failing_renew(self: Database, lease_token: str, ttl_sec: int = 60, room_id: str = "default") -> None:
        del self, lease_token, ttl_sec, room_id
        raise LeaseError("simulated lease loss during check")

    monkeypatch.setattr(Database, "renew_lease", _failing_renew)
    try:
        with pytest.raises(BakeoffError, match="lease lost"):
            run_bakeoff(repo)
    finally:
        monkeypatch.setattr(Database, "renew_lease", orig_renew)

    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM active_processes").fetchone()[0] == 0
        assert conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone() is None

    # Clean up remaining worktrees cleanly after simulated crash/lease loss
    clean_res = run_clean(repo, clean_all=True)
    assert clean_res.removed_worktrees >= 2
    assert db.get_room()["status"] == "IDLE"


def test_bakeoff_parallel_checks_diff_error_timeout_rollback_and_clean_rmtree_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    # 1) test_parallel = true runs both verification checks concurrently (proven via barrier)
    barrier_dir = tmp_path / "barrier"
    barrier_dir.mkdir()
    parallel_test = _write_script(
        tmp_path,
        "parallel_test",
        f"""
import os, sys, time
from pathlib import Path

bdir = Path({repr(str(barrier_dir))})
slot = os.environ["RIKA_AGENT_SLOT"]
(bdir / f"started_{{slot}}").write_text("1", encoding="utf-8")
other = "1" if slot == "0" else "0"
deadline = time.monotonic() + 5.0
while time.monotonic() < deadline:
    if (bdir / f"started_{{other}}").exists():
        sys.exit(0)
    time.sleep(0.02)
print("checks were serialized instead of parallel!", file=sys.stderr)
sys.exit(1)
""",
    )
    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        """
import json
from pathlib import Path
Path("app.py").write_text("def greet():\\n    return 'agy parallel'\\n", encoding="utf-8")
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    fake_codex = _write_script(
        tmp_path,
        "fake_codex",
        """
import json, sys
from pathlib import Path
args = sys.argv[1:]
out_path = Path(args[args.index("-o") + 1])
Path("app.py").write_text("def greet():\\n    return 'codex parallel'\\n", encoding="utf-8")
out_path.write_text("ok", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    _update_config(
        repo,
        {
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            "test_parallel = false": "test_parallel = true",
            "test_cmd = []": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(parallel_test))}]",
        },
    )

    p_summary = run_bakeoff(repo)
    assert all(r.status == "PASSED" for r in p_summary.results)

    # 2) Corrupt one worktree's .git file so `git worktree remove --force` fails and triggers shutil.rmtree fallback
    agy_wt_path = next(r.worktree_path for r in p_summary.results if r.agent_name == "agy")
    (agy_wt_path / ".git").unlink()
    clean_fb = run_clean(repo)
    assert clean_fb.removed_worktrees == 2
    assert clean_fb.removed_branches == 2
    assert not agy_wt_path.exists()
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    # 3) git diff failure marks worktree ERROR, logs BAKEOFF_CHECK, and skips verification checks
    import rika.bakeoff as bakeoff_mod

    check_marker = tmp_path / "should_not_run.txt"
    marker_test = _write_script(
        tmp_path,
        "marker_test",
        f"from pathlib import Path; Path({repr(str(check_marker))}).write_text('ran', encoding='utf-8')\n",
    )
    _update_config(
        repo,
        {
            f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(parallel_test))}]": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(marker_test))}]",
        },
    )
    orig_diff_sync = bakeoff_mod._capture_git_diff_sync
    monkeypatch.setattr(
        bakeoff_mod,
        "_capture_git_diff_sync",
        lambda wt_path, base_commit: (False, "git diff failed: simulated failure"),
    )
    try:
        diff_fail_summary = run_bakeoff(repo)
    finally:
        monkeypatch.setattr(bakeoff_mod, "_capture_git_diff_sync", orig_diff_sync)

    assert not check_marker.exists()
    assert all(r.status == "ERROR" and r.diff_path is None for r in diff_fail_summary.results)
    with db.connect() as conn:
        check_evs = conn.execute(
            "SELECT summary_md FROM events WHERE type = 'BAKEOFF_CHECK'"
        ).fetchall()
        assert any("simulated failure" in (r["summary_md"] or "") for r in check_evs)

    # 4) bootstrap_cmd timeout marks worktree ERROR and skips spawning agent
    agent_marker = tmp_path / "agent_after_timeout.txt"
    fake_agy_marker = _write_script(
        tmp_path,
        "fake_agy_marker",
        f"""
import json
from pathlib import Path
Path({repr(str(agent_marker))}).write_text("ran", encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": "ok"}}}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy_marker, "codex": fake_codex})
    sleep_bs = _write_script(tmp_path, "sleep_bs", "import time; time.sleep(10)\n")
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = true': '[agents.codex]\nadapter = "codex"\nenabled = false',
            "command_timeout_sec = 300": "command_timeout_sec = 1",
            "bootstrap_cmd = []": f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(sleep_bs))}]",
        },
    )
    bs_timeout_summary = run_bakeoff(repo)
    assert not agent_marker.exists()
    assert len(bs_timeout_summary.results) == 1
    assert bs_timeout_summary.results[0].status == "ERROR"
    assert "timed out" in bs_timeout_summary.results[0].check_summary

    # 5) Partial git worktree add failure rolls back earlier worktree & branch cleanly
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = false': '[agents.codex]\nadapter = "codex"\nenabled = true',
            "command_timeout_sec = 1": "command_timeout_sec = 300",
            f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(sleep_bs))}]": "bootstrap_cmd = []",
        },
    )
    orig_run_git = bakeoff_mod._run_git
    add_calls = 0

    def _fail_second_worktree_add(cwd: Path, args: list[str], *, env=None):
        nonlocal add_calls
        if args and args[0] == "worktree" and len(args) >= 2 and args[1] == "add":
            add_calls += 1
            if add_calls == 2:
                return subprocess.CompletedProcess(
                    args=["git", *args],
                    returncode=128,
                    stdout="",
                    stderr="simulated second worktree add failure",
                )
        return orig_run_git(cwd, args, env=env)

    # First clean earlier runs so worktree/branch counts are exact
    run_clean(repo, clean_all=True)
    monkeypatch.setattr(bakeoff_mod, "_run_git", _fail_second_worktree_add)
    try:
        with pytest.raises(BakeoffError, match="git worktree add failed"):
            run_bakeoff(repo)
    finally:
        monkeypatch.setattr(bakeoff_mod, "_run_git", orig_run_git)

    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert _git(repo, "branch", "--list", "rika/*").strip() == ""
    assert db.get_room()["status"] == "IDLE"
    assert all(w["status"] == "CLEANED" for w in db.list_worktrees())


@pytest.mark.parametrize(
    "bad_agent_name",
    ["../../escape", "bad/name", "bad.name"],
)
def test_bakeoff_rejects_invalid_agent_name_before_mutating_state_and_enforces_path_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_agent_name: str,
) -> None:
    repo, cache_dir = _prepare_locked_git_repo(tmp_path, monkeypatch)
    invoked_marker = tmp_path / "should_not_invoke.txt"
    guard_script = _write_script(
        tmp_path,
        "guard_cli",
        f"import sys; from pathlib import Path; Path({repr(str(invoked_marker))}).write_text('ran', encoding='utf-8'); sys.exit(1)\n",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": guard_script, "codex": guard_script, "claude": guard_script},
    )
    db = Database(repo / ".rika" / "state.sqlite")
    cfg_path = repo / ".rika" / "config.toml"
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg_text += (
        f'\n[agents."{bad_agent_name}"]\n'
        'adapter = "agy"\n'
        "enabled = true\n"
    )
    cfg_path.write_text(cfg_text, encoding="utf-8", newline="\n")

    with pytest.raises(BakeoffError, match="Invalid agent name"):
        run_bakeoff(repo)

    # Pre-mutation: room phase/status, worktrees, and external/intended directories untouched
    assert not invoked_marker.exists()
    room = db.get_room()
    assert room["phase"] == "LOCKED"
    assert room["status"] == "IDLE"
    assert db.list_worktrees() == []
    assert not (repo.parent / "escape").exists()
    assert not (cache_dir / "rika" / "worktrees").exists()


def test_bakeoff_path_boundary_helpers_block_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rika.bakeoff as bakeoff_mod
    from rika.adapters import get_adapter

    repo, cache_dir = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")
    base_commit = _git(repo, "rev-parse", "--verify", "HEAD").strip()
    wt_base = cache_dir / "rika" / "worktrees" / compute_repo_hash(repo)
    wt_base.mkdir(parents=True, exist_ok=True)
    staging_root = get_staging_root(repo)

    tok = db.acquire_lease("test", os.getpid(), None)
    try:
        adapter = get_adapter("agy", AgentProfileConfig(adapter="agy", enabled=True))
        with pytest.raises(BakeoffError, match="escapes"):
            bakeoff_mod._create_candidate_worktrees(
                repo_root=repo,
                wt_base=wt_base,
                staging_root=staging_root,
                run_id="20261213T120000Z-abc123",
                base_commit=base_commit,
                ready_agents=["../../escape"],
                adapters={"../../escape": (adapter, "agy")},
                db=db,
                lease_token=tok,
            )
        assert not (wt_base.parent / "escape").exists()
        assert db.list_worktrees() == []
    finally:
        db.release_lease(tok)


def test_clean_keeps_worktree_uncleaned_when_directory_removal_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    import rika.bakeoff as bakeoff_mod

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        """
import json
from pathlib import Path
Path("app.py").write_text("def greet():\\n    return 'agy clean fail'\\n", encoding="utf-8")
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    fake_codex = _write_script(
        tmp_path,
        "fake_codex",
        """
import json, sys
from pathlib import Path
args = sys.argv[1:]
out_path = Path(args[args.index("-o") + 1])
Path("app.py").write_text("def greet():\\n    return 'codex clean ok'\\n", encoding="utf-8")
out_path.write_text("ok", encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    _update_config(
        repo,
        {
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
        },
    )

    summary = run_bakeoff(repo)
    by_agent = {r.agent_name: r for r in summary.results}
    agy_wt = by_agent["agy"].worktree_path
    codex_wt = by_agent["codex"].worktree_path
    assert agy_wt.is_dir() and codex_wt.is_dir()

    orig_run_git = bakeoff_mod._run_git
    orig_rmtree = shutil.rmtree

    def _fail_agy_wt_remove(cwd: Path, args: list[str], *, env=None):
        if (
            len(args) >= 4
            and args[0] == "worktree"
            and args[1] == "remove"
            and os.path.normcase(os.path.realpath(args[3]))
            == os.path.normcase(os.path.realpath(agy_wt))
        ):
            return subprocess.CompletedProcess(
                args=["git", *args],
                returncode=1,
                stdout="",
                stderr="simulated locked worktree",
            )
        return orig_run_git(cwd, args, env=env)

    def _fail_agy_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if os.path.normcase(os.path.realpath(str(path))) == os.path.normcase(
            os.path.realpath(agy_wt)
        ):
            if not kwargs.get("ignore_errors", False):
                raise PermissionError("simulated locked directory")
            return
        orig_rmtree(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(bakeoff_mod, "_run_git", _fail_agy_wt_remove)
    monkeypatch.setattr(shutil, "rmtree", _fail_agy_rmtree)

    clean_res = run_clean(repo)

    assert clean_res.removed_worktrees == 1
    assert any(str(agy_wt) in w for w in clean_res.warnings)
    assert agy_wt.exists()
    assert not codex_wt.exists()

    rows_by_agent = {row["agent_name"]: row for row in db.list_worktrees()}
    assert rows_by_agent["agy"]["status"] != "CLEANED"
    assert rows_by_agent["agy"]["cleaned_at"] is None
    assert rows_by_agent["codex"]["status"] == "CLEANED"
    assert rows_by_agent["codex"]["cleaned_at"] is not None

    manifest_text = (repo / ".rika" / "MANIFEST.md").read_text(encoding="utf-8")
    assert f".rika/artifacts/bakeoff_{summary.run_id}_agy.diff" in manifest_text
    assert f".rika/artifacts/bakeoff_{summary.run_id}_codex.diff" not in manifest_text


def test_bakeoff_whitespace_only_stream_falls_back_to_real_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rika.bakeoff as bakeoff_mod

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)

    lint_pass_stderr = _write_script(
        tmp_path,
        "lint_pass_stderr",
        """
import sys
sys.stdout.write("\\n  \\n")
sys.stderr.write("REAL_STDERR_PASS\\n")
""",
    )
    test_fail_stdout = _write_script(
        tmp_path,
        "test_fail_stdout",
        """
import sys
sys.stderr.write("\\n  \\n")
sys.stdout.write("REAL_DIAGNOSTIC\\n")
sys.exit(1)
""",
    )
    fake_agy = _write_script(
        tmp_path,
        "fake_agy",
        """
import json
from pathlib import Path
Path("app.py").write_text("def greet():\\n    return 'agy diag'\\n", encoding="utf-8")
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy})
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = true': '[agents.codex]\nadapter = "codex"\nenabled = false',
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            "lint_cmd = []": f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(lint_pass_stderr))}]",
            "test_cmd = []": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(test_fail_stdout))}]",
        },
    )

    summary = run_bakeoff(repo)
    assert len(summary.results) == 1
    res = summary.results[0]
    assert res.status == "FAILED"
    assert "REAL_STDERR_PASS" in res.check_summary
    assert "REAL_DIAGNOSTIC" in res.check_summary

    # Also verify _capture_git_diff_sync strips stderr before falling back to stdout
    orig_run_git = bakeoff_mod._run_git
    monkeypatch.setattr(
        bakeoff_mod,
        "_run_git",
        lambda cwd, args, *, env=None: subprocess.CompletedProcess(
            args=["git", *args],
            returncode=128,
            stdout="REAL_GIT_DIAGNOSTIC\n",
            stderr="\n  \n",
        ),
    )
    try:
        ok, detail = bakeoff_mod._capture_git_diff_sync(repo, "HEAD")
    finally:
        monkeypatch.setattr(bakeoff_mod, "_run_git", orig_run_git)
    assert not ok
    assert "REAL_GIT_DIAGNOSTIC" in detail


def test_bakeoff_turn_error_clears_check_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    # Simulate agy headless permission denial: exit code 0 + "jetski: no output produced" on stderr
    fake_agy_perm_denied = _write_script(
        tmp_path,
        "fake_agy_perm_denied",
        """
import json, sys
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": ""}}), flush=True)
sys.stderr.write("jetski: no output produced — command permission auto-denied\\n")
sys.exit(0)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy_perm_denied})
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = true': '[agents.codex]\nadapter = "codex"\nenabled = false',
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
        },
    )

    summary = run_bakeoff(repo)
    assert len(summary.results) == 1
    res = summary.results[0]
    assert res.status == "ERROR"
    assert res.diff_path is None
    assert res.check_exit_code is None
    row = db.get_worktree(res.worktree_id)
    assert row is not None and row["status"] == "ERROR"
    assert row["check_exit_code"] is None


def test_bakeoff_rejects_room_error_status_without_mutating_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    invoked_marker = tmp_path / "should_not_invoke.txt"
    guard_script = _write_script(
        tmp_path,
        "guard_cli",
        f"import sys; from pathlib import Path; Path({repr(str(invoked_marker))}).write_text('ran', encoding='utf-8'); sys.exit(1)\n",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": guard_script, "codex": guard_script, "claude": guard_script},
    )
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), None)
    db.set_room_state(status="ERROR", lease_token=tok)
    db.release_lease(tok)

    with pytest.raises(BakeoffError, match="status is ERROR"):
        run_bakeoff(repo)

    assert not invoked_marker.exists()
    room = db.get_room()
    assert room["phase"] == "LOCKED"
    assert room["status"] == "ERROR"
    new_tok = db.acquire_lease("test-after", os.getpid(), None)
    db.release_lease(new_tok)


def test_bakeoff_setup_failure_preserves_locked_phase_and_skips_cooldown_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rika.bakeoff as bakeoff_mod

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    fake_script = _write_script(
        tmp_path,
        "fake_agent",
        'print("{}", flush=True)\n',
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_script, "codex": fake_script})

    future = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_agent_health(
        "claude",
        "RATE_LIMITED",
        cooldown_until=future,
        last_error="429",
    )

    orig_run_git = bakeoff_mod._run_git
    add_calls = 0

    def _fail_second_worktree_add(cwd: Path, args: list[str], *, env=None):
        nonlocal add_calls
        if args and args[0] == "worktree" and len(args) >= 2 and args[1] == "add":
            add_calls += 1
            if add_calls == 2:
                return subprocess.CompletedProcess(
                    args=["git", *args],
                    returncode=128,
                    stdout="",
                    stderr="simulated second worktree add failure",
                )
        return orig_run_git(cwd, args, env=env)

    monkeypatch.setattr(bakeoff_mod, "_run_git", _fail_second_worktree_add)
    try:
        with pytest.raises(BakeoffError, match="git worktree add failed"):
            run_bakeoff(repo)
    finally:
        monkeypatch.setattr(bakeoff_mod, "_run_git", orig_run_git)

    room = db.get_room()
    assert room["phase"] == "LOCKED"
    assert room["status"] == "IDLE"
    assert db.list_worktrees() == []
    assert _git(repo, "branch", "--list", "rika/*").strip() == ""
    staging_root = get_staging_root(repo)
    if staging_root.exists():
        assert not [p for p in staging_root.iterdir() if p.name.startswith("bakeoff_")]


def test_clean_prunes_only_expired_staging_logs_by_default_and_all_with_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    staging_root = get_staging_root(repo)
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)

    now_ts = time.time()
    old_ts = now_ts - 25 * 3600

    old_stream = streams_dir / "old.ndjson"
    old_stream.write_text("{}\n", encoding="utf-8")
    os.utime(old_stream, (old_ts, old_ts))

    bakeoff_old = staging_root / "bakeoff_old"
    bakeoff_old.mkdir()
    bakeoff_old_file = bakeoff_old / "file.txt"
    bakeoff_old_file.write_text("old", encoding="utf-8")
    os.utime(bakeoff_old_file, (old_ts, old_ts))
    os.utime(bakeoff_old, (old_ts, old_ts))

    round_old = staging_root / "r1_a1"
    round_old.mkdir()
    round_old_file = round_old / "agy_turn.md"
    round_old_file.write_text("old turn", encoding="utf-8")
    os.utime(round_old_file, (old_ts, old_ts))
    os.utime(round_old, (old_ts, old_ts))

    fresh_stream = streams_dir / "fresh.ndjson"
    fresh_stream.write_text("{}\n", encoding="utf-8")

    bakeoff_fresh = staging_root / "bakeoff_fresh"
    bakeoff_fresh.mkdir()
    (bakeoff_fresh / "file.txt").write_text("fresh", encoding="utf-8")

    round_fresh = staging_root / "r2_a1"
    round_fresh.mkdir()
    (round_fresh / "agy_turn.md").write_text("fresh turn", encoding="utf-8")

    bakeoff_mixed = staging_root / "bakeoff_mixed"
    bakeoff_mixed.mkdir()
    (bakeoff_mixed / "fresh_child.txt").write_text("fresh child", encoding="utf-8")
    os.utime(bakeoff_mixed, (old_ts, old_ts))

    res_default = run_clean(repo)
    assert res_default.pruned_logs == 3
    assert not old_stream.exists()
    assert not bakeoff_old.exists()
    assert not round_old.exists()
    assert fresh_stream.exists()
    assert bakeoff_fresh.exists()
    assert round_fresh.exists()
    assert bakeoff_mixed.exists()

    res_all = run_clean(repo, clean_all=True)
    assert res_all.pruned_logs == 4
    assert not fresh_stream.exists()
    assert not bakeoff_fresh.exists()
    assert not round_fresh.exists()
    assert not bakeoff_mixed.exists()


def test_bakeoff_strips_rika_nested_from_check_commands_but_keeps_on_agent_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("RIKA_NESTED", "1")
    check_script = _write_script(
        tmp_path,
        "check_env",
        "import os, sys\nsys.exit(1 if 'RIKA_NESTED' in os.environ else 0)\n",
    )
    agent_script = _write_script(
        tmp_path,
        "fake_codex",
        (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "if sys.argv[1:] == ['--version']: print('codex 0.177.4'); raise SystemExit(0)\n"
            "if sys.argv[1:3] == ['login', 'status']: print('Logged in'); raise SystemExit(0)\n"
            "assert os.environ.get('RIKA_NESTED') == '1'\n"
            "Path('out.txt').write_text('ok', encoding='utf-8')\n"
            "idx = sys.argv.index('-o') + 1\n"
            "Path(sys.argv[idx]).write_text('done', encoding='utf-8')\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 't1'}))\n"
            "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'done'}}))\n"
        ),
    )
    _patch_fake_binaries(monkeypatch, {"codex": agent_script})
    wt_root = tmp_path / "wt"
    check_argv = json.dumps([sys.executable, str(check_script)])
    _update_config(
        repo,
        {
            '[agents.agy]\nadapter = "agy"\nenabled = true': '[agents.agy]\nadapter = "agy"\nenabled = false',
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            'worktree_root = ""': f"worktree_root = {json.dumps(str(wt_root))}",
            "bootstrap_cmd = []": f"bootstrap_cmd = {check_argv}",
            "lint_cmd = []": f"lint_cmd = {check_argv}",
            "test_cmd = []": f"test_cmd = {check_argv}",
        },
    )
    summary = run_bakeoff(repo)
    assert summary.results[0].agent_name == "codex"
    assert summary.results[0].status == "PASSED"
    assert summary.results[0].check_exit_code == 0


def test_bakeoff_checks_phase_before_room_error_status(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("test", os.getpid(), None)
    db.set_room_state(status="ERROR", lease_token=tok)
    db.release_lease(tok)

    with pytest.raises(BakeoffError, match="phase INIT"):
        run_bakeoff(repo)


def test_bakeoff_record_turn_outcome_tracks_reported_model_provenance(
    tmp_path: Path,
) -> None:
    import rika.bakeoff as bakeoff_mod
    from rika.adapters import TurnResult
    from rika.config import RikaConfig

    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    cfg = RikaConfig()
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy",
        enabled=True,
        model="gemini-4-carbon-low",
        effort="low",
    )

    tok = db.acquire_lease("test", os.getpid(), None)
    try:
        bakeoff_mod._record_turn_outcome(
            db=db,
            cfg=cfg,
            agent_name="agy",
            res=TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=None,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=10,
                reported_model="gemini-4-carbon-low",
            ),
            lease_token=tok,
        )
        h1 = db.get_agent_health("agy")
        assert h1["reported_model"] == "gemini-4-carbon-low"
        assert h1["reported_for_model"] == "gemini-4-carbon-low"
        assert h1["reported_for_effort"] == "low"

        # Failure under matching provenance preserves reported_model.
        bakeoff_mod._record_turn_outcome(
            db=db,
            cfg=cfg,
            agent_name="agy",
            res=TurnResult(
                status="ERROR",
                cli_session_id=None,
                artifact_path=None,
                exit_code=1,
                stderr_snippet="boom",
                cooldown_sec=None,
                duration_ms=10,
                reported_model=None,
            ),
            lease_token=tok,
        )
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"

        # Failure under changed provenance clears reported_model.
        cfg.agents["agy"] = AgentProfileConfig(
            adapter="agy",
            enabled=True,
            model="other-model",
            effort="low",
        )
        bakeoff_mod._record_turn_outcome(
            db=db,
            cfg=cfg,
            agent_name="agy",
            res=TurnResult(
                status="TIMEOUT",
                cli_session_id=None,
                artifact_path=None,
                exit_code=None,
                stderr_snippet="timed out",
                cooldown_sec=None,
                duration_ms=10,
                reported_model=None,
            ),
            lease_token=tok,
        )
        assert db.get_agent_health("agy")["reported_model"] is None

        # OK turn with reported_model then subsequent OK turn omitting reported_model clears stale value.
        bakeoff_mod._record_turn_outcome(
            db=db,
            cfg=cfg,
            agent_name="agy",
            res=TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=None,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=10,
                reported_model="other-model",
            ),
            lease_token=tok,
        )
        assert db.get_agent_health("agy")["reported_model"] == "other-model"
        bakeoff_mod._record_turn_outcome(
            db=db,
            cfg=cfg,
            agent_name="agy",
            res=TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=None,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=10,
                reported_model=None,
            ),
            lease_token=tok,
        )
        h_cleared = db.get_agent_health("agy")
        assert h_cleared["reported_model"] is None
        assert h_cleared["reported_for_model"] is None
        assert h_cleared["reported_for_effort"] is None
    finally:
        db.release_lease(tok)


def test_bakeoff_emits_sequential_lifecycle_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)

    bootstrap_ok = _write_script(tmp_path, "bs_ok", "print('bootstrap ok')\n")
    lint_ok = _write_script(tmp_path, "lint_ok", "print('lint ok')\n")
    test_ok = _write_script(tmp_path, "test_ok", "print('test ok')\n")

    fake_agy = _write_script(
        tmp_path,
        "fake_agy_tel",
        """
import json
from pathlib import Path

Path("app.py").write_text("def greet():\\n    return 'telemetry ok'\\n", encoding="utf-8")
print(json.dumps({"event": "init", "conversation_id": "tel-1"}), flush=True)
print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file"}}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": "tel-1", "status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy})
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = true': '[agents.codex]\nadapter = "codex"\nenabled = false',
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
            "bootstrap_cmd = []": f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(bootstrap_ok))}]",
            "lint_cmd = []": f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(lint_ok))}]",
            "test_cmd = []": f"test_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(test_ok))}]",
        },
    )

    stream_events: list[StreamEvent] = []
    summary = run_bakeoff(repo, on_event=stream_events.append)
    assert summary.results[0].status == "PASSED"

    stream_log = get_staging_root(repo) / "streams" / f"bakeoff_{summary.run_id}_agy.ndjson"
    assert stream_log.is_file()
    ndjson_records = [
        json.loads(line)
        for line in stream_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(ndjson_records) == len(stream_events)
    assert [(ev.activity, ev.sub_activity) for ev in stream_events] == [
        ("validating", "bootstrap"),
        ("coding", None),
        ("thinking", "init"),
        ("coding", "edit"),
        ("done", None),
        ("validating", "diff"),
        ("validating", "lint"),
        ("testing", "test"),
        ("done", None),
    ]
    assert [(r.get("activity"), r.get("sub_activity")) for r in ndjson_records] == [
        (ev.activity, ev.sub_activity) for ev in stream_events
    ]

    # Bootstrap failure emits validating -> error and stops before turn/diff/lint/test.
    bootstrap_fail = _write_script(tmp_path, "bs_fail", "import sys; print('bs boom', file=sys.stderr); sys.exit(2)\n")
    _update_config(
        repo,
        {
            f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(bootstrap_ok))}]": (
                f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(bootstrap_fail))}]"
            ),
        },
    )
    bs_fail_events: list[StreamEvent] = []
    bs_fail_summary = run_bakeoff(repo, on_event=bs_fail_events.append)
    assert bs_fail_summary.results[0].status == "ERROR"
    assert [(ev.activity, ev.sub_activity) for ev in bs_fail_events] == [
        ("validating", "bootstrap"),
        ("error", "bootstrap"),
    ]

    # Lint failure emits validating (diff) -> validating (lint) -> error (skipping test).
    lint_fail = _write_script(tmp_path, "lint_fail", "import sys; print('lint boom', file=sys.stderr); sys.exit(3)\n")
    _update_config(
        repo,
        {
            f"bootstrap_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(bootstrap_fail))}]": "bootstrap_cmd = []",
            f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(lint_ok))}]": (
                f"lint_cmd = [{json.dumps(sys.executable)}, {json.dumps(str(lint_fail))}]"
            ),
        },
    )
    lint_fail_events: list[StreamEvent] = []
    lint_fail_summary = run_bakeoff(repo, on_event=lint_fail_events.append)
    assert lint_fail_summary.results[0].status == "FAILED"
    assert [(ev.activity, ev.sub_activity) for ev in lint_fail_events] == [
        ("coding", None),
        ("thinking", "init"),
        ("coding", "edit"),
        ("done", None),
        ("validating", "diff"),
        ("validating", "lint"),
        ("error", None),
    ]


def test_bakeoff_lifecycle_events_emit_concise_detail_and_keep_full_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rika.bakeoff as bakeoff_mod

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")

    fake_agy_ok = _write_script(
        tmp_path,
        "fake_agy_concise_ok",
        """
import json
from pathlib import Path

Path("app.py").write_text("def greet():\\n    return 'concise ok'\\n", encoding="utf-8")
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}), flush=True)
""",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy_ok})
    _update_config(
        repo,
        {
            '[agents.codex]\nadapter = "codex"\nenabled = true': '[agents.codex]\nadapter = "codex"\nenabled = false',
            '[agents.claude]\nadapter = "claude"\nenabled = true': '[agents.claude]\nadapter = "claude"\nenabled = false',
        },
    )

    # Site 1a: bootstrap failure with exit code 2 and multiline stderr
    bs_fail = _write_script(
        tmp_path,
        "bs_multiline_fail",
        "import sys; sys.stderr.write('bs err line1\\nbs err line2\\n'); sys.exit(2)\n",
    )
    bs_fail_argv = f"[{json.dumps(sys.executable)}, {json.dumps(str(bs_fail))}]"
    _update_config(repo, {"bootstrap_cmd = []": f"bootstrap_cmd = {bs_fail_argv}"})

    events_bs: list[StreamEvent] = []
    res_bs = run_bakeoff(repo, on_event=events_bs.append)
    assert res_bs.results[0].status == "ERROR"
    ev_bs = events_bs[-1]
    assert (ev_bs.activity, ev_bs.sub_activity) == ("error", "bootstrap")
    assert ev_bs.detail == "Bootstrap failed (exit 2)"
    assert "\n" not in (ev_bs.detail or "")
    assert "bs err line1\nbs err line2" in ev_bs.text.replace("\r\n", "\n")
    row_bs = db.get_worktree(res_bs.results[0].worktree_id)
    assert row_bs is not None and "bs err line1\nbs err line2" in (
        row_bs["check_summary"] or ""
    ).replace("\r\n", "\n")

    # Site 1b: bootstrap failure with exit_code=None (timeout)
    with monkeypatch.context() as mp:
        async def _fake_bs_timeout(*args, **kwargs):
            return (False, None, "bootstrap_cmd timed out after 1s\nextra detail", 1000)

        mp.setattr(bakeoff_mod, "_run_single_check_step", _fake_bs_timeout)
        events_bs_none: list[StreamEvent] = []
        res_bs_none = run_bakeoff(repo, on_event=events_bs_none.append)
    ev_bs_none = events_bs_none[-1]
    assert (ev_bs_none.activity, ev_bs_none.sub_activity) == ("error", "bootstrap")
    assert ev_bs_none.detail == "Bootstrap failed"
    assert "\n" not in (ev_bs_none.detail or "")
    assert "bootstrap_cmd timed out after 1s\nextra detail" in ev_bs_none.text.replace("\r\n", "\n")
    row_bs_none = db.get_worktree(res_bs_none.results[0].worktree_id)
    assert row_bs_none is not None and "bootstrap_cmd timed out after 1s\nextra detail" in (
        row_bs_none["check_summary"] or ""
    ).replace("\r\n", "\n")

    _update_config(repo, {f"bootstrap_cmd = {bs_fail_argv}": "bootstrap_cmd = []"})

    # Site 2a: authoring turn ERROR with multiline error
    fake_agy_err = _write_script(
        tmp_path,
        "fake_agy_err",
        """
import json
print(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "auth line1\\nauth line2"}}), flush=True)
""",
    )
    with monkeypatch.context() as mp:
        _patch_fake_binaries(mp, {"agy": fake_agy_err})
        events_auth_err: list[StreamEvent] = []
        res_auth_err = run_bakeoff(repo, on_event=events_auth_err.append)
    ev_auth_err = events_auth_err[-1]
    assert (ev_auth_err.activity, ev_auth_err.sub_activity) == ("error", None)
    assert ev_auth_err.detail == "Authoring failed (ERROR)"
    assert "\n" not in (ev_auth_err.detail or "")
    assert "auth line1\nauth line2" in ev_auth_err.text.replace("\r\n", "\n")
    row_auth_err = db.get_worktree(res_auth_err.results[0].worktree_id)
    assert row_auth_err is not None and "auth line1\nauth line2" in (
        row_auth_err["check_summary"] or ""
    ).replace("\r\n", "\n")

    # Site 2b: authoring turn TIMEOUT with multiline error
    fake_agy_timeout = _write_script(
        tmp_path,
        "fake_agy_timeout",
        """
import json
print(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "timeout line1\\ntimeout line2", "finished_reason": "print_timeout"}}), flush=True)
""",
    )
    with monkeypatch.context() as mp:
        _patch_fake_binaries(mp, {"agy": fake_agy_timeout})
        events_auth_to: list[StreamEvent] = []
        res_auth_to = run_bakeoff(repo, on_event=events_auth_to.append)
    ev_auth_to = events_auth_to[-1]
    assert (ev_auth_to.activity, ev_auth_to.sub_activity) == ("error", None)
    assert ev_auth_to.detail == "Authoring failed (TIMEOUT)"
    assert "\n" not in (ev_auth_to.detail or "")
    assert "timeout line1\ntimeout line2" in ev_auth_to.text.replace("\r\n", "\n")
    row_auth_to = db.get_worktree(res_auth_to.results[0].worktree_id)
    assert row_auth_to is not None and "timeout line1\ntimeout line2" in (
        row_auth_to["check_summary"] or ""
    ).replace("\r\n", "\n")

    # Site 3: diff capture failure with multiline error
    with monkeypatch.context() as mp:
        mp.setattr(
            bakeoff_mod,
            "_capture_git_diff_sync",
            lambda wt_path, base_commit: (False, "line1\nline2 diff error"),
        )
        events_diff: list[StreamEvent] = []
        res_diff = run_bakeoff(repo, on_event=events_diff.append)
    ev_diff = events_diff[-1]
    assert (ev_diff.activity, ev_diff.sub_activity) == ("error", "diff")
    assert ev_diff.detail == "Diff capture failed"
    assert "\n" not in (ev_diff.detail or "")
    assert "line2 diff error" in ev_diff.text
    row_diff = db.get_worktree(res_diff.results[0].worktree_id)
    assert row_diff is not None and "line2 diff error" in (row_diff["check_summary"] or "")

    # Site 4a: verification checks pass with multiline output
    test_pass = _write_script(
        tmp_path,
        "test_multiline_pass",
        "print('pass line1\\npass line2')\n",
    )
    test_pass_argv = f"[{json.dumps(sys.executable)}, {json.dumps(str(test_pass))}]"
    _update_config(repo, {"test_cmd = []": f"test_cmd = {test_pass_argv}"})

    events_pass: list[StreamEvent] = []
    res_pass = run_bakeoff(repo, on_event=events_pass.append)
    assert res_pass.results[0].status == "PASSED"
    ev_pass = events_pass[-1]
    assert (ev_pass.activity, ev_pass.sub_activity) == ("done", None)
    assert ev_pass.detail == "Checks passed (exit 0)"
    assert "\n" not in (ev_pass.detail or "")
    assert "pass line1\npass line2" in ev_pass.text.replace("\r\n", "\n")
    row_pass = db.get_worktree(res_pass.results[0].worktree_id)
    assert row_pass is not None and "pass line1\npass line2" in (
        row_pass["check_summary"] or ""
    ).replace("\r\n", "\n")

    # Site 4b: verification checks fail with exit code 4 and multiline failure trace
    test_fail = _write_script(
        tmp_path,
        "test_multiline_fail",
        "import sys; sys.stderr.write('fail line1\\nfail line2\\n'); sys.exit(4)\n",
    )
    test_fail_argv = f"[{json.dumps(sys.executable)}, {json.dumps(str(test_fail))}]"
    _update_config(repo, {f"test_cmd = {test_pass_argv}": f"test_cmd = {test_fail_argv}"})

    events_fail: list[StreamEvent] = []
    res_fail = run_bakeoff(repo, on_event=events_fail.append)
    assert res_fail.results[0].status == "FAILED"
    ev_fail = events_fail[-1]
    assert (ev_fail.activity, ev_fail.sub_activity) == ("error", None)
    assert ev_fail.detail == "Checks failed (exit 4)"
    assert "\n" not in (ev_fail.detail or "")
    assert "fail line1\nfail line2" in ev_fail.text.replace("\r\n", "\n")
    row_fail = db.get_worktree(res_fail.results[0].worktree_id)
    assert row_fail is not None and "fail line1\nfail line2" in (
        row_fail["check_summary"] or ""
    ).replace("\r\n", "\n")

    # Site 4c: verification checks fail with check_exit_code=None (timeout)
    with monkeypatch.context() as mp:
        async def _fake_checks_timeout(*args, **kwargs):
            return ("FAILED", None, "test_cmd timed out\ndetail", 1000)

        mp.setattr(bakeoff_mod, "_run_verification_checks", _fake_checks_timeout)
        events_chk_none: list[StreamEvent] = []
        res_chk_none = run_bakeoff(repo, on_event=events_chk_none.append)
    ev_chk_none = events_chk_none[-1]
    assert (ev_chk_none.activity, ev_chk_none.sub_activity) == ("error", None)
    assert ev_chk_none.detail == "Checks failed"
    assert "\n" not in (ev_chk_none.detail or "")
    assert "test_cmd timed out\ndetail" in ev_chk_none.text.replace("\r\n", "\n")
    row_chk_none = db.get_worktree(res_chk_none.results[0].worktree_id)
    assert row_chk_none is not None and "test_cmd timed out\ndetail" in (
        row_chk_none["check_summary"] or ""
    ).replace("\r\n", "\n")


def test_bakeoff_clean_excludes_swarm_branches_and_staging_and_blocks_running_swarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    staging_root = get_staging_root(repo)
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)
    bake_log = streams_dir / "bakeoff_r1_agy.ndjson"
    swarm_log = streams_dir / "swarm_sw1_c0_orch_agy.ndjson"
    swarm_dir = staging_root / "swarm_sw1"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    bake_log.write_text('{"text":"bake"}\n', encoding="utf-8")
    swarm_log.write_text('{"text":"swarm"}\n', encoding="utf-8")

    # Create a bakeoff branch and non-conflicting swarm branches in real git
    _git(repo, "branch", "rika/20261216T000000Z-bk1/agy")
    _git(repo, "branch", "rika/swarm/sw1/integration")
    _git(repo, "branch", "rika/swarm/sw1/t1_a1")

    # Insert swarm_runs row cleanly whether Task 2 full DDL is already present or not
    db = Database(repo / ".rika" / "state.sqlite")
    with db.connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='swarm_runs'"
        ).fetchone()
        if exists is None:
            conn.execute(
                "CREATE TABLE swarm_runs (id TEXT PRIMARY KEY, room_id TEXT, status TEXT)"
            )
            conn.execute(
                "INSERT INTO swarm_runs (id, room_id, status) VALUES ('sw1', 'default', 'RUNNING')"
            )
        else:
            conn.execute(
                """
                INSERT INTO swarm_runs (
                    id, room_id, goal_md, base_branch, base_commit,
                    integration_branch, integration_worktree,
                    orchestrator_agent, verifier_agent, max_total_workers,
                    status, started_at, updated_at
                ) VALUES (
                    'sw1', 'default', 'Goal', 'main', 'abc123',
                    'rika/swarm/sw1/integration', '/tmp/wt', 'agy', 'codex', 3,
                    'RUNNING', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z'
                )
                """
            )

    import rika.bakeoff as bakeoff_mod
    from rika.proc import get_process_create_time

    tok_swarm = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    with pytest.raises(BakeoffError, match="(?i)swarm") as exc_live:
        run_clean(repo, clean_all=True)
    assert "Cannot run 'clean' while a swarm run is active" in str(exc_live.value)

    # Without a live lease, _inspect_swarm_clean_guard still rejects RUNNING/PAUSING directly,
    # while run_clean's startup recovery transitions unowned RUNNING -> INTERRUPTED and protects swarm state.
    db.release_lease(tok_swarm)
    with pytest.raises(BakeoffError, match=r"RUNNING/PAUSING"):
        bakeoff_mod._inspect_swarm_clean_guard(db)

    res = run_clean(repo, clean_all=True)
    assert res.removed_branches == 1
    with db.connect() as conn:
        row = conn.execute("SELECT status FROM swarm_runs WHERE id = 'sw1'").fetchone()
    assert row is not None and row["status"] == "INTERRUPTED"
    branches = _git(repo, "branch", "--list", "rika/*")
    assert "rika/20261216T000000Z-bk1/agy" not in branches
    assert "rika/swarm/sw1/integration" in branches
    assert "rika/swarm/sw1/t1_a1" in branches
    assert not bake_log.exists()
    assert swarm_log.is_file()
    assert swarm_dir.is_dir()

    # PAUSED swarm run also protects rika/swarm/* and swarm_* staging during run_clean
    _git(repo, "branch", "rika/20261216T000000Z-bk2/agy")
    bake_log.write_text('{"text":"bake2"}\n', encoding="utf-8")
    with db.connect() as conn:
        conn.execute("UPDATE swarm_runs SET status = 'PAUSED' WHERE id = 'sw1'")

    res_paused = run_clean(repo, clean_all=True)
    assert res_paused.removed_branches == 1
    branches_paused = _git(repo, "branch", "--list", "rika/*")
    assert "rika/20261216T000000Z-bk2/agy" not in branches_paused
    assert "rika/swarm/sw1/integration" in branches_paused
    assert "rika/swarm/sw1/t1_a1" in branches_paused
    assert not bake_log.exists()
    assert swarm_log.is_file()
    assert swarm_dir.is_dir()


def test_bakeoff_injects_domain_memory_and_never_creates_or_touches_memory_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.bakeoff as bakeoff_mod
    from rika.adapters import TurnResult
    from rika.bakeoff import run_bakeoff
    from rika.proc import get_process_create_time

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(
        kind="convention",
        title="Use src/ sys.path",
        body="conftest body",
        path_prefixes=["*"],
        lease_token=token,
    )
    db.release_lease(token)
    assert not (repo / ".rika" / "MEMORY.md").exists()
    seen_prompt: list[str] = []

    class _MemInspectAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(self, prompt: str, *args: object, **kwargs: object) -> TurnResult:
            del args, kwargs
            seen_prompt.append(prompt)
            return TurnResult(
                status="OK",
                cli_session_id=None,
                artifact_path=None,
                exit_code=0,
                stderr_snippet="",
                cooldown_sec=None,
                duration_ms=5,
            )

    monkeypatch.setattr(
        bakeoff_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_MemInspectAdapter(n), n) for n in ready},
    )
    run_bakeoff(repo)
    assert seen_prompt and "Use src/ sys.path" in seen_prompt[0]
    assert not (repo / ".rika" / "MEMORY.md").exists()





