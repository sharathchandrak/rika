"""Wave 2 CLI tests and full end-to-end integration (`council`, `critique`, `retry`, `lock`)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

import rika.cli as rika_cli
import rika.config as rika_config
from rika.cleanliness import CleanlinessError
from rika.cli import app
from rika.config import AgentProfileConfig
from rika.db import Database, LeaseError, PhaseTransitionError
from rika.lock import LockError
from rika.orchestrator import OrchestrationError


def _setup_cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    return cache_dir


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
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")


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


def _brief_reply(
    position: str,
    choice: str,
    risk: str = "None",
    files: list[str] | None = None,
) -> str:
    payload = {
        "position": position,
        "key_choices": [choice],
        "risks_or_conflicts": [risk],
        "files_referenced": files or ["README.md"],
    }
    return (
        "```rika-brief\n"
        + json.dumps(payload)
        + "\n```\n\n## Full Proposal & Tradeoffs\n\n"
        + position
    )


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def test_wave2_cli_help_and_no_inverse_boolean_flags() -> None:
    runner = CliRunner()

    council_help = runner.invoke(app, ["council", "--help"])
    assert council_help.exit_code == 0
    council_out = _strip_ansi(council_help.output)
    assert "--allow-partial" in council_out
    assert "--no-allow-partial" not in council_out

    critique_help = runner.invoke(app, ["critique", "--help"])
    assert critique_help.exit_code == 0
    critique_out = _strip_ansi(critique_help.output)
    assert "--fresh" in critique_out
    assert "--allow-partial" in critique_out
    assert "--no-fresh" not in critique_out
    assert "--no-allow-partial" not in critique_out

    retry_help = runner.invoke(app, ["retry", "--help"])
    assert retry_help.exit_code == 0
    retry_out = _strip_ansi(retry_help.output)
    assert "--force" in retry_out
    assert "--no-force" not in retry_out

    lock_help = runner.invoke(app, ["lock", "--help"])
    assert lock_help.exit_code == 0
    lock_out = _strip_ansi(lock_help.output)
    for flag in ("--title", "--body", "--supersedes", "--edit"):
        assert flag in lock_out
    assert "--no-edit" not in lock_out

    # Confirm Typer rejects --no-* flags rather than silently accepting them
    for args in (
        ["council", "--no-allow-partial", "Design cache"],
        ["critique", "--no-fresh"],
        ["critique", "--no-allow-partial"],
        ["retry", "--no-force"],
        ["lock", "--no-edit", "--title", "T", "--body", "B"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code != 0


def test_e2e_init_council_critique_retry_lock_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.chdir(repo)

    captures = tmp_path / "captures"
    captures.mkdir()
    claude_mode = tmp_path / "claude_mode.txt"
    claude_mode.write_text("RATE_LIMIT", encoding="utf-8")

    agy_r1 = _brief_reply("Agy proposes SQLite cache", "Use SQLite WAL")
    agy_r2 = _brief_reply("Agy critiques TTL boundaries", "Add TTL eviction")
    codex_r1 = _brief_reply("Codex proposes in-memory LRU", "Use bounded LRU")
    codex_r2 = _brief_reply("Codex agrees on SQLite WAL", "Converge on WAL + LRU")
    claude_r1 = _brief_reply("Claude proposes hybrid cache", "Tiered WAL + LRU")
    claude_r2 = _brief_reply("Claude validates critique deltas", "Enforce max size")

    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
prompt = payload["message"]["content"]
is_resume = "-r" in args
count_file = Path({repr(str(captures / "agy.count"))})
n = int(count_file.read_text()) + 1 if count_file.exists() else 1
count_file.write_text(str(n))
Path({repr(str(captures))} + f"/agy_call{{n}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt, "cwd": os.getcwd()}})
)
reply = {agy_r1!r} if n == 1 else {agy_r2!r}
print(json.dumps({{"event": "init", "conversation_id": "agy-sess-1"}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "agy-sess-1", "status": "SUCCESS", "response": reply}}}}), flush=True)
""",
    )
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
is_resume = "resume" in args
out_path = Path(args[args.index("-o") + 1])
count_file = Path({repr(str(captures / "codex.count"))})
n = int(count_file.read_text()) + 1 if count_file.exists() else 1
count_file.write_text(str(n))
Path({repr(str(captures))} + f"/codex_call{{n}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt, "cwd": os.getcwd()}})
)
reply = {codex_r1!r} if n == 1 else {codex_r2!r}
out_path.write_text(reply, encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "codex-sess-1"}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": reply}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
    )
    fake_claude = _write_fake_cli(
        tmp_path,
        "claude",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
is_resume = "-r" in args
count_file = Path({repr(str(captures / "claude.count"))})
n = int(count_file.read_text()) + 1 if count_file.exists() else 1
count_file.write_text(str(n))
Path({repr(str(captures))} + f"/claude_call{{n}}.json").write_text(
    json.dumps({{"is_resume": is_resume, "prompt": prompt, "cwd": os.getcwd()}})
)
mode = Path({repr(str(claude_mode))}).read_text(encoding="utf-8").strip()
if mode == "RATE_LIMIT":
    print("HTTP 429 rate limit exceeded, retry_after: 120", file=sys.stderr)
    sys.exit(1)
reply = {claude_r1!r} if n == 2 else {claude_r2!r}
print(json.dumps({{"type": "result", "is_error": False, "result": reply, "session_id": "claude-sess-1"}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    runner = CliRunner()

    # 1. rika init
    init_res = runner.invoke(app, ["init"])
    assert init_res.exit_code == 0, init_res.output
    assert (repo / ".rika" / "state.sqlite").is_file()

    # 2. rika council "Design cache" (2 OK, 1 RATE_LIMITED -> PARTIAL_OK)
    council_res = runner.invoke(app, ["council", "Design cache"])
    assert council_res.exit_code == 0, council_res.output
    assert "round=1" in council_res.output
    assert "attempt=1" in council_res.output
    assert "status=PARTIAL_OK" in council_res.output
    assert "agy" in council_res.output
    assert "codex" in council_res.output
    assert "claude" in council_res.output
    assert "r1_delta.md" in council_res.output

    # 3. rika status
    status1 = runner.invoke(app, ["status"])
    assert status1.exit_code == 0, status1.output
    assert "phase=COUNCIL" in status1.output
    assert "r1 attempt=1 mode=COUNCIL status=PARTIAL_OK" in status1.output
    assert "claude: RATE_LIMITED" in status1.output

    # 4. rika retry without --force fails due to active cooldown
    retry_blocked = runner.invoke(app, ["retry"])
    assert retry_blocked.exit_code == 1
    assert "cooldown" in retry_blocked.output.lower()

    # 5. rika retry --force recovers claude in isolated worktree & compiles attempt 2
    claude_mode.write_text("OK", encoding="utf-8")
    retry_res = runner.invoke(app, ["retry", "--force"])
    assert retry_res.exit_code == 0, retry_res.output
    assert "round=1" in retry_res.output
    assert "attempt=2" in retry_res.output
    assert "status=COMPLETED" in retry_res.output
    assert "r1_delta.md" in retry_res.output

    claude_call2 = json.loads((captures / "claude_call2.json").read_text(encoding="utf-8"))
    assert Path(claude_call2["cwd"]).resolve() != repo.resolve()
    r1_delta = (repo / ".rika" / "deltas" / "r1_delta.md").read_text(encoding="utf-8")
    assert "Claude proposes hybrid cache" in r1_delta

    # 6. rika critique (watermark deduplication & peer delta framing)
    critique_res = runner.invoke(app, ["critique"])
    assert critique_res.exit_code == 0, critique_res.output
    assert "round=2" in critique_res.output
    assert "attempt=1" in critique_res.output
    assert "mode=CRITIQUE" in critique_res.output
    assert "status=COMPLETED" in critique_res.output
    assert "r2_delta.md" in critique_res.output

    agy_call2 = json.loads((captures / "agy_call2.json").read_text(encoding="utf-8"))
    assert agy_call2["is_resume"] is True
    assert "# Round 1 Delta" in agy_call2["prompt"]
    assert "Claude proposes hybrid cache" in agy_call2["prompt"]
    # Watermark-deduped delta only delivers unseen Round 1 delta (no duplicate Round 0/2)
    assert agy_call2["prompt"].count("# Round 1 Delta") == 1

    db = Database(repo / ".rika" / "state.sqlite")
    r1_seq = db.get_round_delta(1)["seq"]
    assert db.get_active_session("agy")["last_seen_seq"] == r1_seq
    assert db.get_active_session("codex")["last_seen_seq"] == r1_seq
    assert db.get_active_session("claude")["last_seen_seq"] == r1_seq

    # 7. rika lock --title "Use SQLite WAL" --body "Agreed"
    lock_res = runner.invoke(
        app,
        ["lock", "--title", "Use SQLite WAL", "--body", "Agreed"],
    )
    assert lock_res.exit_code == 0, lock_res.output
    assert "D-1" in lock_res.output
    assert "decisions_rev=1" in lock_res.output
    assert "phase=LOCKED" in lock_res.output
    assert "DECISIONS.md" in lock_res.output
    assert "Use SQLite WAL" in (repo / ".rika" / "DECISIONS.md").read_text(encoding="utf-8")

    # 8. rika status -> phase=LOCKED, decisions_rev=1, active turns=0
    status2 = runner.invoke(app, ["status"])
    assert status2.exit_code == 0, status2.output
    assert "phase=LOCKED" in status2.output
    assert "decisions_rev=1" in status2.output
    assert "agy: READY turns=0" in status2.output
    assert "codex: READY turns=0" in status2.output
    assert "claude: READY turns=0" in status2.output


def test_wave2_cli_uninitialized_room_exits_with_code_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    for args in (
        ["council", "Design cache"],
        ["critique"],
        ["retry"],
        ["lock", "--title", "Decision", "--body", "Body"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 1
        assert "not initialized" in res.output.lower()


@pytest.mark.parametrize(
    ("exc_factory",),
    [
        (lambda: OrchestrationError("quorum not met"),),
        (lambda: CleanlinessError("dirty file"),),
        (lambda: LockError("invalid title"),),
        (lambda: LeaseError("lease held"),),
        (lambda: PhaseTransitionError("invalid phase"),),
        (lambda: OSError("disk full"),),
        (lambda: ValueError("bad config value"),),
        (lambda: tomllib.TOMLDecodeError("bad toml", "", 0),),
        (lambda: KeyError("missing_key"),),
    ],
)
def test_wave2_cli_catches_expected_errors_and_exits_with_code_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    def _raise(*args, **kwargs):
        del args, kwargs
        raise exc_factory()

    monkeypatch.setattr(rika_cli, "run_council", _raise)
    monkeypatch.setattr(rika_cli, "run_critique", _raise)
    monkeypatch.setattr(rika_cli, "run_retry", _raise)
    monkeypatch.setattr(rika_cli, "run_lock", _raise)

    for args in (
        ["council", "Task"],
        ["critique"],
        ["retry"],
        ["lock", "--title", "T", "--body", "B"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 1
        assert "Error:" in res.output


def test_wave2_cli_forwards_flags_and_surfaces_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.lock import LockResult
    from rika.orchestrator import RoundRunSummary

    monkeypatch.chdir(tmp_path)
    recorded: dict[str, object] = {}

    def _fake_council(repo_root: Path, task: str | None = None, *, allow_partial: bool = False):
        recorded["council"] = (repo_root, task, allow_partial)
        return RoundRunSummary(
            round_no=1,
            attempt_no=1,
            mode="COUNCIL",
            status="PARTIAL_OK",
            succeeded_agents=["agy"],
            failed_agents=["codex"],
            skipped_agents=["claude"],
            delta_path=tmp_path / ".rika" / "deltas" / "r1_delta.md",
            warnings=["codex: SCHEMA_WARNING fallback used"],
        )

    def _fake_critique(repo_root: Path, *, fresh: bool = False, allow_partial: bool = False):
        recorded["critique"] = (repo_root, fresh, allow_partial)
        return RoundRunSummary(
            round_no=2,
            attempt_no=1,
            mode="CRITIQUE",
            status="COMPLETED",
            succeeded_agents=["agy", "codex", "claude"],
            failed_agents=[],
            skipped_agents=[],
            delta_path=tmp_path / ".rika" / "deltas" / "r2_delta.md",
            warnings=[],
        )

    def _fake_retry(repo_root: Path, *, force: bool = False):
        recorded["retry"] = (repo_root, force)
        return RoundRunSummary(
            round_no=1,
            attempt_no=2,
            mode="COUNCIL",
            status="COMPLETED",
            succeeded_agents=["agy", "codex", "claude"],
            failed_agents=[],
            skipped_agents=[],
            delta_path=tmp_path / ".rika" / "deltas" / "r1_delta.md",
            warnings=[],
        )

    def _fake_lock(
        repo_root: Path,
        *,
        title: str | None = None,
        body: str | None = None,
        supersedes: str | None = None,
        edit: bool = False,
    ):
        recorded["lock"] = (repo_root, title, body, supersedes, edit)
        return LockResult(
            decision_id=2,
            decisions_rev=2,
            phase="LOCKED",
            decisions_md_path=tmp_path / ".rika" / "DECISIONS.md",
        )

    monkeypatch.setattr(rika_cli, "run_council", _fake_council)
    monkeypatch.setattr(rika_cli, "run_critique", _fake_critique)
    monkeypatch.setattr(rika_cli, "run_retry", _fake_retry)
    monkeypatch.setattr(rika_cli, "run_lock", _fake_lock)

    runner = CliRunner()

    c_res = runner.invoke(app, ["council", "My task", "--allow-partial"])
    assert c_res.exit_code == 0, c_res.output
    assert recorded["council"] == (tmp_path, "My task", True)
    assert "skipped=claude" in c_res.output
    assert "warnings:" in c_res.output
    assert "SCHEMA_WARNING fallback used" in c_res.output

    cr_res = runner.invoke(app, ["critique", "--fresh", "--allow-partial"])
    assert cr_res.exit_code == 0, cr_res.output
    assert recorded["critique"] == (tmp_path, True, True)

    r_res = runner.invoke(app, ["retry", "--force"])
    assert r_res.exit_code == 0, r_res.output
    assert recorded["retry"] == (tmp_path, True)

    l_res = runner.invoke(
        app,
        ["lock", "--title", "New", "--body", "Text", "--supersedes", "D-1", "--edit"],
    )
    assert l_res.exit_code == 0, l_res.output
    assert recorded["lock"] == (tmp_path, "New", "Text", "D-1", True)
    assert "decision_id=D-2" in l_res.output
    assert "decisions_rev=2" in l_res.output

