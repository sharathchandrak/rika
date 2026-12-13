"""Wave 3 CLI tests and E2E integration (`bakeoff`, `clean`, `ui`)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.applications import Starlette
from typer.testing import CliRunner

import rika.cli as rika_cli
import rika.config as rika_config
from rika.bakeoff import (
    BakeoffCandidateResult,
    BakeoffError,
    BakeoffRunSummary,
    CleanSummary,
)
from rika.cli import app
from rika.config import AgentProfileConfig
from rika.ui_server import UiServerError, UiServerHandle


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


def _brief_reply(position: str, choice: str) -> str:
    payload = {
        "position": position,
        "key_choices": [choice],
        "risks_or_conflicts": ["None"],
        "files_referenced": ["README.md"],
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


def test_wave3_cli_help_flags_and_no_inverse_flags() -> None:
    runner = CliRunner()

    bakeoff_help = runner.invoke(app, ["bakeoff", "--help"])
    assert bakeoff_help.exit_code == 0, bakeoff_help.output
    bakeoff_out = _strip_ansi(bakeoff_help.output)
    assert "--allow-dirty" in bakeoff_out
    assert "--no-allow-dirty" not in bakeoff_out

    clean_help = runner.invoke(app, ["clean", "--help"])
    assert clean_help.exit_code == 0, clean_help.output
    clean_out = _strip_ansi(clean_help.output)
    assert "--all" in clean_out
    assert "--no-all" not in clean_out

    ui_help = runner.invoke(app, ["ui", "--help"])
    assert ui_help.exit_code == 0, ui_help.output
    ui_out = _strip_ansi(ui_help.output)
    assert "--port" in ui_out

    for args in (
        ["bakeoff", "--no-allow-dirty"],
        ["clean", "--no-all"],
        ["ui", "--port", "-1"],
        ["ui", "--port", "65536"],
        ["ui", "--port", "not-a-port"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code != 0


def test_wave3_cli_e2e_init_council_lock_bakeoff_status_clean_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.chdir(repo)

    agy_reply = _brief_reply("Agy proposes module layout", "Split module")
    codex_reply = _brief_reply("Codex proposes single file", "Keep compact")
    claude_reply = _brief_reply("Claude proposes typed config", "Validate schema")

    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        f"""
import json, os, sys
from pathlib import Path

json.loads(sys.stdin.buffer.read().decode("utf-8"))
if "RIKA_AGENT_SLOT" in os.environ:
    Path("agy_impl.txt").write_text("agy bakeoff change\\n", encoding="utf-8")
    reply = "Implemented by agy"
else:
    reply = {agy_reply!r}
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
sys.stdin.buffer.read()
out_path = Path(args[args.index("-o") + 1])
if "RIKA_AGENT_SLOT" in os.environ:
    Path("codex_impl.txt").write_text("codex bakeoff change\\n", encoding="utf-8")
    reply = "Implemented by codex"
else:
    reply = {codex_reply!r}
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

sys.stdin.buffer.read()
if "RIKA_AGENT_SLOT" in os.environ:
    Path("claude_impl.txt").write_text("claude bakeoff change\\n", encoding="utf-8")
    reply = "Implemented by claude"
else:
    reply = {claude_reply!r}
print(json.dumps({{"type": "result", "is_error": False, "result": reply, "session_id": "claude-sess-1"}}), flush=True)
""",
    )
    _patch_fake_binaries(
        monkeypatch,
        {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude},
    )

    runner = CliRunner()

    init_res = runner.invoke(app, ["init"])
    assert init_res.exit_code == 0, init_res.output
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "commit rika gitignore")

    council_res = runner.invoke(app, ["council", "Implement feature X"])
    assert council_res.exit_code == 0, council_res.output
    assert "status=COMPLETED" in council_res.output

    lock_res = runner.invoke(
        app,
        ["lock", "--title", "Feature X Plan", "--body", "Proceed with module split."],
    )
    assert lock_res.exit_code == 0, lock_res.output
    assert "phase=LOCKED" in lock_res.output

    bakeoff_res = runner.invoke(app, ["bakeoff", "Create candidate files"])
    assert bakeoff_res.exit_code == 0, bakeoff_res.output
    assert "run_id=" in bakeoff_res.output
    assert "agy:" in bakeoff_res.output
    assert "codex:" in bakeoff_res.output
    assert "claude:" in bakeoff_res.output
    assert "status=PASSED" in bakeoff_res.output

    status_after_bakeoff = runner.invoke(app, ["status"])
    assert status_after_bakeoff.exit_code == 0, status_after_bakeoff.output
    assert "phase=BAKEOFF" in status_after_bakeoff.output
    assert "Active worktrees:" in status_after_bakeoff.output
    assert "status=PASSED" in status_after_bakeoff.output

    clean_res = runner.invoke(app, ["clean"])
    assert clean_res.exit_code == 0, clean_res.output
    assert "removed_worktrees=3" in clean_res.output
    assert "removed_branches=3" in clean_res.output
    assert "pruned_logs=0" in clean_res.output

    status_after_clean = runner.invoke(app, ["status"])
    assert status_after_clean.exit_code == 0, status_after_clean.output
    assert "Active worktrees: none" in status_after_clean.output


def test_wave3_cli_forwards_flags_and_handles_bakeoff_and_ui_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    recorded: dict[str, object] = {}

    def _fake_bakeoff(
        repo_root: Path,
        spec: str | None = None,
        *,
        allow_dirty: bool = False,
    ) -> BakeoffRunSummary:
        recorded["bakeoff"] = (repo_root, spec, allow_dirty)
        return BakeoffRunSummary(
            run_id="20261213T120000Z-abc123",
            base_commit="deadbeefcafebabe",
            results=[
                BakeoffCandidateResult(
                    agent_name="agy",
                    worktree_id=1,
                    branch_name="rika/20261213T120000Z-abc123/agy",
                    worktree_path=tmp_path / "wt" / "agy",
                    status="PASSED",
                    check_exit_code=0,
                    diff_path=tmp_path / ".rika" / "artifacts" / "bakeoff_1_agy.diff",
                    check_summary="test_cmd: PASS",
                )
            ],
            warnings=["Working tree is dirty"],
        )

    def _fake_clean(repo_root: Path, *, clean_all: bool = False) -> CleanSummary:
        recorded["clean"] = (repo_root, clean_all)
        return CleanSummary(
            removed_worktrees=1,
            removed_branches=1,
            pruned_logs=2,
            warnings=["Skipped active branch"],
        )

    def _fake_serve_ui(
        repo_root: Path,
        *,
        port: int | None = None,
        on_ready=None,
    ) -> None:
        recorded["ui"] = (repo_root, port, on_ready is not None)
        assert on_ready is not None
        on_ready(
            UiServerHandle(
                host="127.0.0.1",
                port=8123 if port is None else port,
                launch_token="launch-tok-123",
                bearer_token="bearer-tok-456",
                login_url="http://127.0.0.1:8123/auth?token=launch-tok-123",
                app=Starlette(),
            )
        )

    monkeypatch.setattr(rika_cli, "run_bakeoff", _fake_bakeoff)
    monkeypatch.setattr(rika_cli, "run_clean", _fake_clean)
    monkeypatch.setattr(rika_cli, "serve_ui", _fake_serve_ui)

    runner = CliRunner()

    b_res = runner.invoke(app, ["bakeoff", "Add tests", "--allow-dirty"])
    assert b_res.exit_code == 0, b_res.output
    assert recorded["bakeoff"] == (tmp_path, "Add tests", True)
    assert "Working tree is dirty" in b_res.output
    assert "status=PASSED" in b_res.output

    c_res = runner.invoke(app, ["clean", "--all"])
    assert c_res.exit_code == 0, c_res.output
    assert recorded["clean"] == (tmp_path, True)
    assert "removed_worktrees=1" in c_res.output
    assert "pruned_logs=2" in c_res.output
    assert "Skipped active branch" in c_res.output

    u_res = runner.invoke(app, ["ui", "--port", "8123"])
    assert u_res.exit_code == 0, u_res.output
    assert recorded["ui"] == (tmp_path, 8123, True)
    assert "http://127.0.0.1:8123/auth?token=launch-tok-123" in u_res.output

    def _raise_bakeoff_exit2(*args, **kwargs):
        del args, kwargs
        raise BakeoffError("custom exit", exit_code=2)

    def _raise_ui_error(*args, **kwargs):
        del args, kwargs
        raise UiServerError("Failed to bind 127.0.0.1:8123")

    monkeypatch.setattr(rika_cli, "run_bakeoff", _raise_bakeoff_exit2)
    monkeypatch.setattr(rika_cli, "serve_ui", _raise_ui_error)

    b_err = runner.invoke(app, ["bakeoff"])
    assert b_err.exit_code == 2
    assert "Error: custom exit" in b_err.output

    u_err = runner.invoke(app, ["ui", "--port", "8123"])
    assert u_err.exit_code == 1
    assert "Error: Failed to bind 127.0.0.1:8123" in u_err.output


def test_wave3_cli_uninitialized_room_exits_with_code_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    for args in (
        ["bakeoff"],
        ["clean"],
        ["ui"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 1
        assert "not initialized" in res.output.lower()


def test_wave3_cli_echo_bakeoff_prints_none_for_cooled_down_empty_worktree_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    wt_path = tmp_path / "wt" / "agy"

    def _fake_bakeoff(
        repo_root: Path,
        spec: str | None = None,
        *,
        allow_dirty: bool = False,
    ) -> BakeoffRunSummary:
        del repo_root, spec, allow_dirty
        return BakeoffRunSummary(
            run_id="20261213T120000Z-cd9999",
            base_commit="deadbeefcafebabe",
            results=[
                BakeoffCandidateResult(
                    agent_name="agy",
                    worktree_id=1,
                    branch_name="rika/20261213T120000Z-cd9999/agy",
                    worktree_path=wt_path,
                    status="PASSED",
                    check_exit_code=0,
                    diff_path=tmp_path / ".rika" / "artifacts" / "bakeoff_1_agy.diff",
                    check_summary="test_cmd: PASS",
                ),
                BakeoffCandidateResult(
                    agent_name="codex",
                    worktree_id=2,
                    branch_name="",
                    worktree_path=Path(""),
                    status="ERROR",
                    check_exit_code=None,
                    diff_path=None,
                    check_summary="COOLDOWN_SKIPPED",
                ),
            ],
            warnings=[],
        )

    monkeypatch.setattr(rika_cli, "run_bakeoff", _fake_bakeoff)
    res = CliRunner().invoke(app, ["bakeoff"])
    assert res.exit_code == 0, res.output
    assert f"path={wt_path}" in res.output
    assert "codex: status=ERROR worktree_id=2 branch=none path=none " in res.output
    assert "path=." not in res.output

