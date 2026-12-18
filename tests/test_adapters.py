"""Contract tests for verified CLI adapters (agy, codex, claude)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

import rika.config as rika_config
from rika.adapters import (
    AdapterHealth,
    AgyAdapter,
    BaseAdapter,
    ClaudeAdapter,
    CodexAdapter,
    StreamEvent,
    TurnResult,
    classify_error,
    get_adapter,
)
from rika.adapters.agy import _AgyTurnParser
from rika.adapters.claude import _ClaudeTurnParser
from rika.adapters.codex import _CodexTurnParser
from rika.config import AgentProfileConfig
from rika.proc import RunOutput


def _write_fake_cli(tmp_path: Path, name: str, body: str) -> Path:
    script_path = tmp_path / f"fake_{name}.py"
    script_path.write_text(body, encoding="utf-8", newline="\n")
    return script_path


def _patch_fake_binary(
    monkeypatch: pytest.MonkeyPatch,
    mapping: dict[str, Path],
) -> None:
    def _fake_resolve(profile: AgentProfileConfig) -> list[str] | None:
        script = mapping.get(profile.adapter)
        if script is None:
            return None
        return [sys.executable, str(script)]

    monkeypatch.setattr(rika_config, "resolve_binary", _fake_resolve)


def test_agy_adapter_stream_json_stdin_turn_and_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture_dir = tmp_path / "captured"
    capture_dir.mkdir()
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.5.30")
    sys.exit(0)
if args == ["usage", "--json"]:
    print(json.dumps({{"status": "SUCCESS", "command": {{"name": "usage", "data": {{"groups": [{{"name": "default", "remaining_fraction": 0.9}}]}}}}}}))
    sys.exit(0)

turn_idx = 2 if "-r" in args else 1
raw_stdin = sys.stdin.buffer.read()
assert not raw_stdin.startswith(b"\\xef\\xbb\\xbf"), "stdin must not have UTF-8 BOM"
stdin_text = raw_stdin.decode("utf-8")

Path({repr(str(capture_dir))}).joinpath(f"argv_{{turn_idx}}.json").write_text(
    json.dumps({{"args": args, "cwd": os.getcwd(), "stdin": stdin_text}}),
    encoding="utf-8",
)

conv_id = "5397feab-b64f-4bb1-af7d-946723206f09"
print(json.dumps({{"event": "init", "conversation_id": conv_id, "init": {{"cwd": os.getcwd(), "permission_mode": "request-review"}}}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "ACTIVE", "text_delta": f"Turn {{turn_idx}} token sk-secret123456"}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": conv_id, "status": "SUCCESS", "response": f"Turn {{turn_idx}} token sk-secret123456"}}}}), flush=True)
""",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    profile = AgentProfileConfig(adapter="agy", enabled=True, binary="")
    adapter = AgyAdapter("agy", profile, default_cooldown_sec=300)
    assert isinstance(adapter, BaseAdapter)

    health = asyncio.run(adapter.check_health())
    assert isinstance(health, AdapterHealth)
    assert health.agent_name == "agy"
    assert health.found is True
    assert health.version == "agy 1.5.30"
    assert health.authenticated is True

    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    staging_dir = tmp_path / "staging"
    stream_log_1 = tmp_path / "streams" / "r1_agy.ndjson"
    events_1: list[StreamEvent] = []
    spawns: list[tuple[int, int | None, float | None]] = []

    res1 = asyncio.run(
        adapter.run_turn(
            "Propose design — α",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=stream_log_1,
            mode="READ_ONLY",
            timeout_sec=60,
            on_event=events_1.append,
            on_spawn=lambda pid, pgid, ct: spawns.append((pid, pgid, ct)),
        )
    )
    assert isinstance(res1, TurnResult)
    assert res1.status == "OK"
    assert res1.exit_code == 0
    assert res1.cli_session_id == "5397feab-b64f-4bb1-af7d-946723206f09"
    assert res1.artifact_path == str(staging_dir / "agy_turn.md")
    assert len(spawns) == 1 and spawns[0][0] > 0

    turn1_meta = json.loads((capture_dir / "argv_1.json").read_text(encoding="utf-8"))
    args1 = turn1_meta["args"]
    assert "--disable-slash-commands" not in args1
    assert "--print=" in args1
    assert ["--input-format", "stream-json"] == args1[args1.index("--input-format") : args1.index("--input-format") + 2]
    assert ["--output-format", "stream-json"] == args1[args1.index("--output-format") : args1.index("--output-format") + 2]
    assert ["--mode", "plan"] == args1[args1.index("--mode") : args1.index("--mode") + 2]
    assert "--sandbox" in args1
    assert ["--print-timeout", "60s"] == args1[args1.index("--print-timeout") : args1.index("--print-timeout") + 2]
    assert "-r" not in args1

    stdin_payload = json.loads(turn1_meta["stdin"].strip())
    assert stdin_payload == {
        "event": "user",
        "message": {"role": "user", "content": "Propose design — α"},
    }

    turn_md = (staging_dir / "agy_turn.md").read_text(encoding="utf-8")
    assert "sk-secret123456" not in turn_md
    assert "[REDACTED]" in turn_md

    assert stream_log_1.is_file()
    log_lines = [json.loads(line) for line in stream_log_1.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(log_lines) == len(events_1)
    assert all("sk-secret123456" not in json.dumps(line) for line in log_lines)
    assert any(ev.kind == "stdout" and "[REDACTED]" in ev.text for ev in events_1)

    # Turn 2: resume with session_id in WORKTREE_WRITE mode
    stream_log_2 = tmp_path / "streams" / "r2_agy.ndjson"
    (staging_dir / "agy_turn.md").unlink()
    res2 = asyncio.run(
        adapter.run_turn(
            "Implement fix",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=stream_log_2,
            mode="WORKTREE_WRITE",
            session_id=res1.cli_session_id,
            timeout_sec=45,
        )
    )
    assert res2.status == "OK"
    assert res2.artifact_path is None
    assert not (staging_dir / "agy_turn.md").exists()

    turn2_meta = json.loads((capture_dir / "argv_2.json").read_text(encoding="utf-8"))
    args2 = turn2_meta["args"]
    assert ["--mode", "accept-edits"] == args2[args2.index("--mode") : args2.index("--mode") + 2]
    assert "--sandbox" in args2
    assert ["-r", "5397feab-b64f-4bb1-af7d-946723206f09"] == args2[args2.index("-r") : args2.index("-r") + 2]


def test_codex_adapter_turn_and_resume_with_config_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture_dir = tmp_path / "captured"
    capture_dir.mkdir()
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.177.4")
    sys.exit(0)
if args == ["login", "status"]:
    print("Logged in using ChatGPT")
    sys.exit(0)
if args == ["doctor", "--json"]:
    print(json.dumps({{"checks": {{"config.load": {{"details": {{"model": "gpt-6.3-astra"}}}}}}}}))
    sys.exit(0)

is_resume = "resume" in args
idx = 2 if is_resume else 1
prompt_text = sys.stdin.buffer.read().decode("utf-8")

if "FAIL_WRITE" in prompt_text:
    out_idx = args.index("-o") + 1
    Path(args[out_idx]).write_text("partial tainted output sk-tainted123", encoding="utf-8")
    print("fatal error", file=sys.stderr)
    sys.exit(2)

if "TIMEOUT_WRITE" in prompt_text:
    out_idx = args.index("-o") + 1
    Path(args[out_idx]).write_text("timeout secret sk-timeout123", encoding="utf-8")
    time.sleep(10)
    sys.exit(0)

out_idx = args.index("-o") + 1
Path(args[out_idx]).write_text(f"Final answer {{idx}} Authorization: Bearer topsecret999", encoding="utf-8")

Path({repr(str(capture_dir))}).joinpath(f"turn_{{idx}}.json").write_text(
    json.dumps({{"args": args, "cwd": os.getcwd(), "prompt": prompt_text}}),
    encoding="utf-8",
)

thread_id = "01a26ed9-08d2-7932-a713-89b8594e9fda"
print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "item_1", "type": "agent_message", "text": f"Final answer {{idx}} Authorization: Bearer topsecret999", "phase": "final_answer"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 100, "output_tokens": 20}}}}), flush=True)
""",
    )
    _patch_fake_binary(monkeypatch, {"codex": fake_codex})

    profile = AgentProfileConfig(adapter="codex", enabled=True, binary="")
    adapter = CodexAdapter("codex", profile, default_cooldown_sec=300)

    health = asyncio.run(adapter.check_health())
    assert health.found is True
    assert health.version == "codex-cli 0.177.4"
    assert health.authenticated is True
    assert health.configured_model is None
    assert health.detected_default_model == "gpt-6.3-astra"

    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    staging_dir = tmp_path / "staging"

    res1 = asyncio.run(
        adapter.run_turn(
            "Review architecture",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "r1_codex.ndjson",
            mode="READ_ONLY",
            timeout_sec=90,
        )
    )
    assert res1.status == "OK"
    assert res1.cli_session_id == "01a26ed9-08d2-7932-a713-89b8594e9fda"
    assert res1.artifact_path == str(staging_dir / "codex_turn.md")

    turn1 = json.loads((capture_dir / "turn_1.json").read_text(encoding="utf-8"))
    raw_out = staging_dir / "codex_raw.md"
    assert turn1["args"] == [
        "-a",
        "never",
        "exec",
        "-s",
        "read-only",
        "--config",
        'approval_policy="never"',
        "--config",
        'sandbox_mode="read-only"',
        "-C",
        str(work_dir),
        "--color",
        "never",
        "--skip-git-repo-check",
        "--json",
        "-o",
        str(raw_out),
        "-",
    ]
    assert turn1["prompt"] == "Review architecture"
    assert not raw_out.exists()
    assert all(
        "topsecret999" not in p.read_text(encoding="utf-8")
        for p in staging_dir.iterdir()
        if p.is_file()
    )
    turn_md = (staging_dir / "codex_turn.md").read_text(encoding="utf-8")
    assert "topsecret999" not in turn_md
    assert "[REDACTED]" in turn_md

    # Turn 2: resume in READ_ONLY
    res2 = asyncio.run(
        adapter.run_turn(
            "Critique peer brief",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "r2_codex.ndjson",
            mode="READ_ONLY",
            session_id=res1.cli_session_id,
            timeout_sec=90,
        )
    )
    assert res2.status == "OK"
    assert not raw_out.exists()
    turn2 = json.loads((capture_dir / "turn_2.json").read_text(encoding="utf-8"))
    assert Path(turn2["cwd"]).resolve() == work_dir.resolve()
    assert turn2["args"] == [
        "exec",
        "resume",
        "01a26ed9-08d2-7932-a713-89b8594e9fda",
        "--config",
        'approval_policy="never"',
        "--config",
        'sandbox_mode="read-only"',
        "--skip-git-repo-check",
        "--json",
        "-o",
        str(raw_out),
        "-",
    ]

    # Non-OK READ_ONLY turn must NOT publish codex_turn.md and must clean up codex_raw.md
    (staging_dir / "codex_turn.md").unlink()
    res_fail = asyncio.run(
        adapter.run_turn(
            "FAIL_WRITE",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "r3_codex.ndjson",
            mode="READ_ONLY",
            timeout_sec=30,
        )
    )
    assert res_fail.status == "ERROR"
    assert res_fail.artifact_path is None
    assert not raw_out.exists()
    assert not (staging_dir / "codex_turn.md").exists()

    # Timed-out turn must also clean up codex_raw.md
    res_timeout = asyncio.run(
        adapter.run_turn(
            "TIMEOUT_WRITE",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "to_codex.ndjson",
            mode="READ_ONLY",
            timeout_sec=1,
        )
    )
    assert res_timeout.status == "TIMEOUT"
    assert res_timeout.artifact_path is None
    assert not raw_out.exists()
    assert not (staging_dir / "codex_turn.md").exists()

    # WORKTREE_WRITE uses workspace-write, returns artifact_path=None, and removes codex_raw.md
    res_wt = asyncio.run(
        adapter.run_turn(
            "Write code",
            cwd=work_dir,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "wt_codex.ndjson",
            mode="WORKTREE_WRITE",
            timeout_sec=30,
        )
    )
    assert res_wt.status == "OK"
    assert res_wt.artifact_path is None
    assert not raw_out.exists()
    assert not (staging_dir / "codex_turn.md").exists()
    turn_wt = json.loads((capture_dir / "turn_1.json").read_text(encoding="utf-8"))
    assert "workspace-write" in turn_wt["args"]
    assert 'sandbox_mode="workspace-write"' in turn_wt["args"]


def test_claude_adapter_auth_error_is_not_rate_limited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_claude = _write_fake_cli(
        tmp_path,
        "claude_unauth",
        """
import json, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.77 (Claude Code)")
    sys.exit(0)
if args == ["auth", "status"]:
    print(json.dumps({"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"}))
    sys.exit(0)

print(json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "result": "Not logged in · Please run /login",
    "session_id": "11111111-2222-3333-4444-555555555555",
}))
sys.exit(1)
""",
    )
    _patch_fake_binary(monkeypatch, {"claude": fake_claude})

    profile = AgentProfileConfig(adapter="claude", enabled=True, binary="")
    adapter = ClaudeAdapter("claude", profile, default_cooldown_sec=300)

    health = asyncio.run(adapter.check_health())
    assert health.found is True
    assert health.version == "2.1.77 (Claude Code)"
    assert health.authenticated is False

    staging_dir = tmp_path / "staging"
    res = asyncio.run(
        adapter.run_turn(
            "Hello",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "r1_claude.ndjson",
            mode="READ_ONLY",
            timeout_sec=30,
        )
    )
    assert res.status == "ERROR"
    assert res.cooldown_sec is None
    assert res.artifact_path is None
    assert not (staging_dir / "claude_turn.md").exists()
    assert "Not logged in" in res.stderr_snippet


def test_claude_adapter_ok_turn_resume_worktree_and_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture_dir = tmp_path / "captured"
    capture_dir.mkdir()
    fake_claude = _write_fake_cli(
        tmp_path,
        "claude_ok",
        f"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.77 (Claude Code)")
    sys.exit(0)
if args == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True, "authMethod": "oauth", "apiProvider": "firstParty"}}))
    sys.exit(0)

prompt = sys.stdin.buffer.read().decode("utf-8")
turn_no = 2 if "-r" in args else 1
Path({repr(str(capture_dir))}).joinpath(f"turn_{{turn_no}}.json").write_text(
    json.dumps({{"args": args, "prompt": prompt}}),
    encoding="utf-8",
)
print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "OK" if prompt == "Reply with OK only." else f"Claude answer {{turn_no}}",
    "session_id": "22222222-3333-4444-5555-666666666666",
}}))
""",
    )
    _patch_fake_binary(monkeypatch, {"claude": fake_claude})

    profile = AgentProfileConfig(adapter="claude", enabled=True, binary="")
    adapter = ClaudeAdapter("claude", profile, default_cooldown_sec=300)

    health_smoke = asyncio.run(adapter.check_health(smoke=True))
    assert health_smoke.found is True
    assert health_smoke.authenticated is True
    assert "smoke" in health_smoke.detail.lower()

    staging_dir = tmp_path / "staging"
    res1 = asyncio.run(
        adapter.run_turn(
            "Analyze design",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "r1_claude.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res1.status == "OK"
    assert res1.cli_session_id == "22222222-3333-4444-5555-666666666666"
    assert res1.artifact_path == str(staging_dir / "claude_turn.md")
    assert (staging_dir / "claude_turn.md").read_text(encoding="utf-8") == "Claude answer 1"

    t1 = json.loads((capture_dir / "turn_1.json").read_text(encoding="utf-8"))
    assert t1["args"] == [
        "-p",
        "--output-format",
        "json",
        "--permission-mode",
        "dontAsk",
        "--tools",
        "Read,Glob,Grep",
        "--disable-slash-commands",
        "--strict-mcp-config",
    ]

    res2 = asyncio.run(
        adapter.run_turn(
            "Apply changes",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "wt_claude.ndjson",
            mode="WORKTREE_WRITE",
            session_id=res1.cli_session_id,
        )
    )
    assert res2.status == "OK"
    assert res2.artifact_path is None
    t2 = json.loads((capture_dir / "turn_2.json").read_text(encoding="utf-8"))
    assert t2["args"] == [
        "-p",
        "--output-format",
        "json",
        "--permission-mode",
        "acceptEdits",
        "--allowedTools",
        "Bash,Edit,Write,Read,Glob,Grep",
        "--disable-slash-commands",
        "--strict-mcp-config",
        "-r",
        "22222222-3333-4444-5555-666666666666",
    ]


def test_rate_limit_timeout_redaction_and_ok_quota_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy_rl",
        """
import json, sys, time

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.5.30")
    sys.exit(0)
if args == ["usage", "--json"]:
    print(json.dumps({"status": "SUCCESS"}))
    sys.exit(0)

payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
prompt = payload["message"]["content"]

if prompt == "RATE_LIMIT_RETRY":
    print("Authorization: Bearer secret_abc_123 HTTP 429 quota exceeded retry_after: 45", file=sys.stderr)
    sys.exit(1)
if prompt == "RATE_LIMIT_DEFAULT":
    print("Usage limit reached, too many requests", file=sys.stderr)
    sys.exit(1)
if prompt == "SLEEP_TIMEOUT":
    time.sleep(10)
    sys.exit(0)
if prompt == "OK_MENTION_QUOTA":
    print(json.dumps({"event": "init", "conversation_id": "conv-ok"}))
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-ok", "status": "SUCCESS", "response": "We handle 429 quota limits gracefully."}}))
    sys.exit(0)
""",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    profile = AgentProfileConfig(adapter="agy", enabled=True, binary="")
    adapter = AgyAdapter("agy", profile, default_cooldown_sec=300)
    staging_dir = tmp_path / "staging"

    res_rl = asyncio.run(
        adapter.run_turn(
            "RATE_LIMIT_RETRY",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "rl.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res_rl.status == "RATE_LIMITED"
    assert res_rl.cooldown_sec == 45
    assert res_rl.artifact_path is None
    assert "secret_abc_123" not in res_rl.stderr_snippet
    assert "[REDACTED]" in res_rl.stderr_snippet
    rl_log = (tmp_path / "streams" / "rl.ndjson").read_text(encoding="utf-8")
    assert "secret_abc_123" not in rl_log
    assert "[REDACTED]" in rl_log

    res_rl_default = asyncio.run(
        adapter.run_turn(
            "RATE_LIMIT_DEFAULT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "rl2.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res_rl_default.status == "RATE_LIMITED"
    assert res_rl_default.cooldown_sec == 300

    res_timeout = asyncio.run(
        adapter.run_turn(
            "SLEEP_TIMEOUT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "to.ndjson",
            mode="READ_ONLY",
            timeout_sec=1,
        )
    )
    assert res_timeout.status == "TIMEOUT"
    assert res_timeout.exit_code is None
    assert res_timeout.artifact_path is None
    assert not (staging_dir / "agy_turn.md").exists()

    res_ok_quota = asyncio.run(
        adapter.run_turn(
            "OK_MENTION_QUOTA",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "ok_q.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res_ok_quota.status == "OK"
    assert res_ok_quota.cooldown_sec is None
    assert res_ok_quota.artifact_path == str(staging_dir / "agy_turn.md")


def test_classify_error_precedence_and_reset_timestamp() -> None:
    # Auth error takes precedence over rate-limit keywords
    status, cooldown = classify_error(
        stdout_text="429 quota hint",
        stderr_text="HTTP 401 unauthorized: Not logged in",
        exit_code=1,
        default_cooldown_sec=300,
    )
    assert status == "ERROR"
    assert cooldown is None

    # ISO reset timestamp far in future extracts positive seconds
    status_ts, cooldown_ts = classify_error(
        stdout_text="",
        stderr_text='rate_limit exceeded, resets_at="2099-01-01T00:00:00Z"',
        exit_code=1,
        default_cooldown_sec=300,
    )
    assert status_ts == "RATE_LIMITED"
    assert cooldown_ts is not None and cooldown_ts > 300

    # ISO timestamp on retry_after / reset_after must not parse year as seconds
    for key in ("retry_after", "reset_after"):
        s_iso, cd_iso = classify_error(
            stdout_text="",
            stderr_text=f'rate_limit exceeded, "{key}": "2099-01-01T00:00:00Z"',
            exit_code=1,
            default_cooldown_sec=300,
        )
        assert s_iso == "RATE_LIMITED"
        assert cd_iso is not None and cd_iso > 1_000_000

    # authentication_error and unauthenticated take precedence over 429
    for auth_msg in ("429 authentication_error: invalid token", "429 unauthenticated request"):
        s_auth, cd_auth = classify_error(
            stdout_text="",
            stderr_text=auth_msg,
            exit_code=1,
            default_cooldown_sec=300,
        )
        assert s_auth == "ERROR"
        assert cd_auth is None


def test_agy_empty_structured_response_and_null_usage_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.proc import RunOutput

    fake_agy = _write_fake_cli(
        tmp_path,
        "agy_empty",
        """
import json, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.5.30")
    sys.exit(0)
if args == ["usage", "--json"]:
    print(json.dumps({"status": "SUCCESS", "command": {"data": None}}))
    sys.exit(0)

prompt = json.loads(sys.stdin.buffer.read().decode("utf-8"))["message"]["content"]
print(json.dumps({"event": "init", "conversation_id": "conv-empty"}), flush=True)
if prompt == "EMPTY_STRING":
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-empty", "status": "SUCCESS", "response": ""}}), flush=True)
else:
    print(json.dumps({"event": "result", "result": {"conversation_id": "conv-empty", "status": "SUCCESS"}}), flush=True)
""",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    profile = AgentProfileConfig(adapter="agy", enabled=True, binary="")
    adapter = AgyAdapter("agy", profile, default_cooldown_sec=300)

    health = asyncio.run(adapter.check_health())
    assert health.authenticated is True
    assert health.detail == "usage status=SUCCESS (0 groups)"

    null_groups_auth = adapter.parse_auth_status(
        RunOutput(
            exit_code=0,
            timed_out=False,
            stdout=json.dumps({"status": "SUCCESS", "command": {"data": {"groups": None}}}),
            stderr="",
            duration_ms=1,
            pid=1,
            pgid=None,
        )
    )
    assert null_groups_auth == (True, "usage status=SUCCESS (0 groups)")

    staging_dir = tmp_path / "staging"
    for idx, prompt in enumerate(("EMPTY_STRING", "OMITTED_RESPONSE"), start=1):
        res = asyncio.run(
            adapter.run_turn(
                prompt,
                cwd=tmp_path,
                staging_dir=staging_dir,
                stream_log_path=tmp_path / "streams" / f"empty_{idx}.ndjson",
                mode="READ_ONLY",
            )
        )
        assert res.status == "OK"
        assert res.exit_code == 0
        assert res.artifact_path == str(staging_dir / "agy_turn.md")
        turn_md = (staging_dir / "agy_turn.md").read_text(encoding="utf-8")
        assert turn_md == ""
        assert "{" not in turn_md
        assert "conv-empty" not in turn_md


def test_agy_headless_permission_denied_no_output_maps_to_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy_perm_denied",
        """
import json, sys

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.5.30")
    sys.exit(0)
if args == ["usage", "--json"]:
    print(json.dumps({"status": "SUCCESS", "command": {"data": {"groups": []}}}))
    sys.exit(0)

_ = sys.stdin.buffer.read()
print(json.dumps({"event": "init", "conversation_id": "conv-perm"}), flush=True)
sys.stderr.write(
    'jetski: no output produced — a tool required the "command" permission '
    'that headless mode cannot prompt for, so it was auto-denied.\\n'
)
sys.stderr.flush()
print(json.dumps({"event": "result", "result": {"conversation_id": "conv-perm", "status": "SUCCESS", "response": ""}}), flush=True)
""",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"), default_cooldown_sec=300)
    staging_dir = tmp_path / "staging"
    res = asyncio.run(
        adapter.run_turn(
            "Analyze repo",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "perm.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res.status == "ERROR"
    assert res.artifact_path is None
    assert "no output produced" in res.stderr_snippet
    assert not (staging_dir / "agy_turn.md").exists()


def test_get_adapter_and_missing_binary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_fake_binary(monkeypatch, {})

    agy = get_adapter("agy", AgentProfileConfig(adapter="agy"), 120)
    codex = get_adapter("codex_alt", AgentProfileConfig(adapter="codex"), 120)
    claude = get_adapter("claude", AgentProfileConfig(adapter="claude"), 120)
    assert isinstance(agy, AgyAdapter)
    assert isinstance(codex, CodexAdapter)
    assert isinstance(claude, ClaudeAdapter)

    with pytest.raises(ValueError):
        get_adapter("unknown", AgentProfileConfig(adapter="unknown"), 120)

    health = asyncio.run(agy.check_health())
    assert health.found is False
    assert health.binary_path is None
    assert health.authenticated is None

    turn = asyncio.run(
        codex.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "staging",
            stream_log_path=tmp_path / "stream.ndjson",
            mode="READ_ONLY",
        )
    )
    assert turn.status == "ERROR"
    assert turn.artifact_path is None


def test_run_turn_injects_rika_nested_without_mutating_caller_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        (
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "if args == ['--version']: print('codex 0.177.4'); raise SystemExit(0)\n"
            "if args[:2] == ['login', 'status']: print('Logged in'); raise SystemExit(0)\n"
            "if args == ['doctor', '--json']: print(json.dumps({'checks': {'config.load': {'details': {'model': 'gpt-6.3-astra'}}}})); raise SystemExit(0)\n"
            "out_idx = args.index('-o') + 1\n"
            "val = os.environ.get('RIKA_NESTED')\n"
            "assert val == '1', f'expected RIKA_NESTED=1, got {val!r}'\n"
            "Path = __import__('pathlib').Path\n"
            "Path(args[out_idx]).write_text(f'NESTED={val}', encoding='utf-8')\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 't-nested'}))\n"
            "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': f'NESTED={val}'}}))\n"
        ),
    )
    _patch_fake_binary(monkeypatch, {"codex": fake_codex})
    adapter = get_adapter("codex", AgentProfileConfig(adapter="codex"))
    caller_env = {"SLOT": "1"}
    ro = asyncio.run(
        adapter.run_turn(
            "hi",
            tmp_path,
            tmp_path / "st1",
            tmp_path / "s1.ndjson",
            "READ_ONLY",
            env=caller_env,
        )
    )
    assert ro.status == "OK" and caller_env == {"SLOT": "1"}
    assert ro.artifact_path is not None
    assert "NESTED=1" in Path(ro.artifact_path).read_text(encoding="utf-8")
    ww = asyncio.run(
        adapter.run_turn(
            "hi",
            tmp_path,
            tmp_path / "st2",
            tmp_path / "s2.ndjson",
            "WORKTREE_WRITE",
            env=caller_env,
        )
    )
    assert ww.status == "OK" and caller_env == {"SLOT": "1"}
    assert "NESTED=1" in (tmp_path / "s2.ndjson").read_text(encoding="utf-8")
    health = asyncio.run(adapter.check_health(smoke=True))
    assert health.smoke_ok is True


def test_adapters_wire_model_and_effort_flags_matching_adapter_notes(tmp_path: Path) -> None:
    agy = AgyAdapter("agy", AgentProfileConfig(adapter="agy", model="gemini-4-carbon-low", effort="low"))
    agy_argv = agy.build_turn_argv(["agy"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    assert agy_argv[-4:] == ["--model", "gemini-4-carbon-low", "--effort", "low"]

    codex = CodexAdapter("codex", AgentProfileConfig(adapter="codex", model="gpt-6.3-astra", effort="minimal"))
    fresh_argv = codex.build_turn_argv(["codex"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    resume_argv = codex.build_turn_argv(["codex"], "READ_ONLY", tmp_path, tmp_path, "tid-1", 90)
    for argv in (fresh_argv, resume_argv):
        assert argv[-1] == "-"
        m_idx = argv.index("-m")
        assert argv[m_idx : m_idx + 2] == ["-m", "gpt-6.3-astra"]
        effort_idx = argv.index('model_reasoning_effort="minimal"')
        assert effort_idx >= 1 and argv[effort_idx - 1 : effort_idx + 1] == [
            "--config",
            'model_reasoning_effort="minimal"',
        ]

    claude = ClaudeAdapter("claude", AgentProfileConfig(adapter="claude", model="opus", effort="xhigh"))
    claude_argv = claude.build_turn_argv(["claude"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    assert claude_argv[-4:] == ["--model", "opus", "--effort", "xhigh"]


def test_agy_parser_captures_init_model_and_codex_claude_leave_reported_none(tmp_path: Path) -> None:
    p = _AgyTurnParser()
    p.on_stdout_line(json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-carbon-low"}}))
    assert p.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model == "gemini-4-carbon-low"

    p_null = _AgyTurnParser()
    p_null.on_stdout_line(json.dumps({"event": "init", "conversation_id": "c2", "init": None}))
    assert p_null.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None

    cp = _CodexTurnParser(tmp_path / "codex_raw.md")
    cp.on_stdout_line(json.dumps({"type": "thread.started", "thread_id": "t1", "model": "ignored"}))
    assert cp.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None

    clp = _ClaudeTurnParser()
    clp.on_stdout_line(json.dumps({"type": "result", "session_id": "s1", "result": "ok", "model": "ignored"}))
    assert clp.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None


def test_discover_models_and_smoke_timeout_forwarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    probe_capture = tmp_path / "probe_meta.json"
    fake_agy = _write_fake_cli(
        tmp_path, "agy",
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"if sys.argv[1:] == ['models']:\n"
        f"    Path({repr(str(probe_capture))}).write_text(json.dumps({{'cwd': os.getcwd(), 'rika_nested': os.environ.get('RIKA_NESTED')}}), encoding='utf-8')\n"
        "    print('Fetching available models...'); print('gemini-4-carbon-low\\tGemini 4 Carbon'); print('sk-leaktoken1234\\tLeaked'); sys.exit(0)\n"
    )
    fake_codex = _write_fake_cli(
        tmp_path, "codex",
        "import json, sys\n"
        "if sys.argv[1:] == ['--version']: print('codex 0.177.4'); sys.exit(0)\n"
        "if sys.argv[1:] == ['login', 'status']: print('Logged in'); sys.exit(0)\n"
        "if sys.argv[1:] == ['doctor', '--json']: print(json.dumps({'checks': {'config.load': {'details': {'model': 'gpt-6.3-astra'}}}})); sys.exit(0)\n"
    )
    fake_claude = _write_fake_cli(tmp_path, "claude", "import sys; sys.exit(0)\n")
    _patch_fake_binary(monkeypatch, {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude})

    agy_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert agy_res.available is True and [m.id for m in agy_res.models] == ["gemini-4-carbon-low"]
    probe_meta = json.loads(probe_capture.read_text(encoding="utf-8"))
    assert probe_meta["rika_nested"] == "1"
    assert Path(probe_meta["cwd"]).name.startswith("rika_probe_")
    assert Path(probe_meta["cwd"]).resolve() != Path.cwd().resolve()

    codex_res = asyncio.run(CodexAdapter("codex", AgentProfileConfig(adapter="codex")).discover_models())
    assert codex_res.available is True and codex_res.default_model == "gpt-6.3-astra"
    codex_health_default = asyncio.run(
        CodexAdapter("codex", AgentProfileConfig(adapter="codex")).check_health()
    )
    assert codex_health_default.configured_model is None
    assert codex_health_default.detected_default_model == "gpt-6.3-astra"

    claude_res = asyncio.run(ClaudeAdapter("claude", AgentProfileConfig(adapter="claude")).discover_models())
    assert [m.id for m in claude_res.models] == ["sonnet", "opus", "fable"]

    # check_health skips detect_default_model when profile.model is set & forwards smoke_timeout_sec
    seen_timeouts: list[int] = []
    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy", model="gemini-4-carbon-low"))
    async def _fake_turn(*args, **kwargs):
        seen_timeouts.append(kwargs["timeout_sec"])
        return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
    monkeypatch.setattr(adapter, "run_turn", _fake_turn)
    monkeypatch.setattr(adapter, "_run_probe", lambda *a, **k: asyncio.sleep(0, result=RunOutput(exit_code=0, stdout="1.5.31", stderr="", timed_out=False, duration_ms=1, pid=1, pgid=None)))
    health = asyncio.run(adapter.check_health(smoke=True, smoke_timeout_sec=120))
    assert seen_timeouts == [120] and health.configured_model == "gemini-4-carbon-low" and health.detected_default_model is None


def test_discover_models_edge_cases_and_reported_model_propagation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.adapters import AgentDiscoveryResult, ModelOption
    from rika.adapters.base import _validate_discovered_model_id

    assert _validate_discovered_model_id("  gemini-4-carbon-low  ") == "gemini-4-carbon-low"
    assert _validate_discovered_model_id("anthropic/claude-opus-4-6") == "anthropic/claude-opus-4-6"
    assert _validate_discovered_model_id("sk-leaktoken1234") is None
    assert _validate_discovered_model_id("bad..model") is None
    assert _validate_discovered_model_id("-bad-flag") is None
    assert _validate_discovered_model_id(123) is None

    # Missing binary degrades gracefully
    _patch_fake_binary(monkeypatch, {})
    missing_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert isinstance(missing_res, AgentDiscoveryResult)
    assert missing_res.available is False
    assert missing_res.models == []
    assert "Executable not found" in missing_res.detail

    # Agy deduplicates, skips blank/tab-less lines, redacts & bounds labels, and degrades on OSError/timeout/nonzero exit
    long_label = "Label " + ("x" * 250) + " sk-secret123456"
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        "import sys\n"
        "print('Fetching available models...')\n"
        "print('')\n"
        "print('gemini-4-carbon-low\\tFirst Label')\n"
        "print('gemini-4-carbon-low\\tDuplicate Label')\n"
        "print('bad..id\\tInvalid')\n"
        f"print('anthropic/claude-opus-4-6\\t' + {long_label!r})\n"
        "sys.exit(0)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})
    agy_dedup = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert agy_dedup.available is True
    assert [m.id for m in agy_dedup.models] == ["gemini-4-carbon-low", "anthropic/claude-opus-4-6"]
    assert agy_dedup.models[0] == ModelOption(id="gemini-4-carbon-low", label="First Label")
    assert len(agy_dedup.models[1].label) <= 200
    assert "sk-secret123456" not in agy_dedup.models[1].label

    agy_probe_adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"))

    async def _raise_oserror(*a, **k):
        raise OSError("boom sk-secret99999")

    monkeypatch.setattr(agy_probe_adapter, "_run_probe", _raise_oserror)
    agy_err_res = asyncio.run(agy_probe_adapter.discover_models())
    assert agy_err_res.available is False
    assert "sk-secret99999" not in agy_err_res.detail
    assert len(agy_err_res.detail) <= 200

    for probe_out, expected_snippet in (
        (
            RunOutput(exit_code=None, stdout="", stderr="   \n", timed_out=True, duration_ms=15000, pid=1, pgid=None),
            "models probe timed out",
        ),
        (
            RunOutput(exit_code=2, stdout="stdout error sk-secret99999", stderr="  \n\t ", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "stdout error [REDACTED]",
        ),
        (
            RunOutput(exit_code=3, stdout="", stderr="", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "models probe failed (exit=3)",
        ),
    ):
        monkeypatch.setattr(
            agy_probe_adapter,
            "_run_probe",
            lambda *a, out=probe_out, **k: asyncio.sleep(0, result=out),
        )
        res = asyncio.run(agy_probe_adapter.discover_models())
        assert res.available is False
        assert res.models == []
        assert expected_snippet in res.detail
        assert "sk-secret99999" not in res.detail

    # Codex OSError, timeout, nonzero exit, malformed JSON, and non-dict JSON degrade cleanly
    fake_codex_dummy = _write_fake_cli(tmp_path, "codex_dummy", "import sys; sys.exit(0)\n")
    _patch_fake_binary(monkeypatch, {"codex": fake_codex_dummy})
    codex_probe_adapter = CodexAdapter("codex", AgentProfileConfig(adapter="codex"))
    monkeypatch.setattr(codex_probe_adapter, "_run_probe", _raise_oserror)
    codex_err_res = asyncio.run(codex_probe_adapter.discover_models())
    assert codex_err_res.available is False
    assert codex_err_res.default_model is None
    assert "sk-secret99999" not in codex_err_res.detail

    for probe_out, expected_snippet in (
        (
            RunOutput(exit_code=None, stdout="", stderr="  \n", timed_out=True, duration_ms=15000, pid=1, pgid=None),
            "doctor probe timed out",
        ),
        (
            RunOutput(exit_code=2, stdout="doctor stdout err sk-secret99999", stderr=" \t\n", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "doctor stdout err [REDACTED]",
        ),
        (
            RunOutput(exit_code=4, stdout="", stderr="", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "doctor probe failed (exit=4)",
        ),
        (
            RunOutput(exit_code=0, stdout="{not-json", stderr="", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "invalid doctor JSON",
        ),
        (
            RunOutput(exit_code=0, stdout='["gpt-6.3-astra"]', stderr="", timed_out=False, duration_ms=5, pid=1, pgid=None),
            "invalid doctor JSON payload",
        ),
    ):
        monkeypatch.setattr(
            codex_probe_adapter,
            "_run_probe",
            lambda *a, out=probe_out, **k: asyncio.sleep(0, result=out),
        )
        res = asyncio.run(codex_probe_adapter.discover_models())
        assert res.available is False
        assert res.default_model is None
        assert res.models == []
        assert expected_snippet in res.detail
        assert "sk-secret99999" not in res.detail

    # run_turn redacts and propagates reported_model across OK, ERROR, and TIMEOUT
    fake_agy_turn = _write_fake_cli(
        tmp_path,
        "agy",
        "import json, sys, time\n"
        "args = sys.argv[1:]\n"
        "if args == ['--version']: print('agy 1.5.31'); sys.exit(0)\n"
        "if args == ['usage', '--json']: print(json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': []}}})); sys.exit(0)\n"
        "prompt = json.loads(sys.stdin.buffer.read().decode('utf-8'))['message']['content']\n"
        "if prompt == 'SECRET_MODEL':\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'c-sec', 'init': {'model': 'Authorization: Bearer sk-secret-model-999'}}), flush=True)\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c-sec', 'status': 'SUCCESS', 'response': 'OK'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "if prompt == 'ERR_MODEL':\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'c-err', 'init': {'model': 'gemini-4-carbon-low'}}), flush=True)\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c-err', 'status': 'ERROR', 'response': 'boom'}}), flush=True)\n"
        "    sys.exit(1)\n"
        "if prompt == 'TIMEOUT_MODEL':\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'c-to', 'init': {'model': 'gemini-4-carbon-low'}}), flush=True)\n"
        "    time.sleep(10)\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'event': 'init', 'conversation_id': 'c-rm', 'init': {'model': 'gemini-4-carbon-low'}}), flush=True)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c-rm', 'status': 'SUCCESS', 'response': 'OK'}}), flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy_turn})
    agy_turn_adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy", effort="low"))
    h = asyncio.run(agy_turn_adapter.check_health())
    assert h.configured_model is None
    assert h.configured_effort == "low"
    assert h.detected_default_model is None

    turn_ok = asyncio.run(
        agy_turn_adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_rm",
            stream_log_path=tmp_path / "rm.ndjson",
            mode="READ_ONLY",
        )
    )
    assert turn_ok.status == "OK"
    assert turn_ok.reported_model == "gemini-4-carbon-low"

    turn_secret = asyncio.run(
        agy_turn_adapter.run_turn(
            "SECRET_MODEL",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_sec",
            stream_log_path=tmp_path / "sec.ndjson",
            mode="READ_ONLY",
        )
    )
    assert turn_secret.status == "OK"
    assert turn_secret.reported_model == "Authorization: Bearer [REDACTED]"
    assert "sk-secret-model-999" not in turn_secret.reported_model

    turn_err = asyncio.run(
        agy_turn_adapter.run_turn(
            "ERR_MODEL",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_err",
            stream_log_path=tmp_path / "err.ndjson",
            mode="READ_ONLY",
        )
    )
    assert turn_err.status == "ERROR"
    assert turn_err.reported_model == "gemini-4-carbon-low"

    turn_timeout = asyncio.run(
        agy_turn_adapter.run_turn(
            "TIMEOUT_MODEL",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_to",
            stream_log_path=tmp_path / "to.ndjson",
            mode="READ_ONLY",
            timeout_sec=1,
        )
    )
    assert turn_timeout.status == "TIMEOUT"
    assert turn_timeout.reported_model == "gemini-4-carbon-low"


def test_run_probe_and_smoke_ignore_tempdir_cleanup_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as base_mod

    recorded_calls: list[tuple[str | None, bool]] = []

    class _CleanupGuardedTempDir:
        def __init__(
            self,
            *,
            prefix: str | None = None,
            ignore_cleanup_errors: bool = False,
        ) -> None:
            recorded_calls.append((prefix, ignore_cleanup_errors))
            self._ignore = ignore_cleanup_errors
            self._path = tmp_path / f"td_{len(recorded_calls)}"
            self._path.mkdir(parents=True, exist_ok=True)

        def __enter__(self) -> str:
            return str(self._path)

        def __exit__(self, exc_type, exc, tb) -> None:
            if not self._ignore:
                raise PermissionError(
                    32,
                    "The process cannot access the file because it is being used by another process",
                    str(self._path),
                )

    monkeypatch.setattr(base_mod.tempfile, "TemporaryDirectory", _CleanupGuardedTempDir)

    async def _fake_run_subprocess(*args, **kwargs) -> RunOutput:
        return RunOutput(
            exit_code=0,
            stdout="gemini-4-carbon-low\tGemini 4 Carbon\n",
            stderr="",
            timed_out=False,
            duration_ms=5,
            pid=1,
            pgid=None,
        )

    monkeypatch.setattr(base_mod, "run_subprocess", _fake_run_subprocess)
    monkeypatch.setattr(base_mod, "resolve_adapter_binary", lambda _prof: ["agy"])

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy", model="gemini-4-carbon-low"))
    probe_out = asyncio.run(adapter._run_probe(["agy", "models"]))
    assert probe_out.exit_code == 0
    assert "gemini-4-carbon-low" in probe_out.stdout

    async def _fake_run_turn(*args, **kwargs) -> TurnResult:
        return TurnResult(
            status="OK",
            cli_session_id=None,
            artifact_path=None,
            exit_code=0,
            stderr_snippet="",
            cooldown_sec=None,
            duration_ms=5,
        )

    monkeypatch.setattr(adapter, "run_turn", _fake_run_turn)
    health = asyncio.run(adapter.check_health(smoke=True))
    assert health.smoke_ok is True
    assert recorded_calls == [
        ("rika_probe_", True),
        ("rika_probe_", True),
        ("rika_probe_", True),
        ("rika_smoke_agy_", True),
    ]


def test_agy_family_collapsing_noise_filter_and_codex_claude_supported_efforts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        "import sys\n"
        "sys.stderr.write('Fetching available models...\\r\\nFetching available models…\\n')\n"
        "for row in [\n"
        "    'gemini-4-hydrogen\\tGemini 4 Hydrogen',\n"
        "    'gemini-4-hydrogen-low\\tGemini 4 Hydrogen (Low)',\n"
        "    'gemini-4-hydrogen-high\\tGemini 4 Hydrogen (High)',\n"
        "    'gemini-4-neon-low\\tGemini 4 Neon (Low)',\n"
        "    'gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)',\n"
        "    'gemini-4-neon-medium\\tGemini 4 Neon (Medium)',\n"
        "    'gemini-4-neon\\tGemini 4 Neon',\n"
        "    'gemini-pro-orchestrator\\tOrchestrator (Default)',\n"
        "    'gemini-pro-orchestrator-neon\\tOrchestrator (Neon)',\n"
        "    'custom-model-v1\\tCustom Model V1',\n"
        "    'gemini-4-carbon-low\\tUnlabeled Carbon Low',\n"
        "]:\n"
        "    print(row)\n"
        "sys.exit(0)\n",
    )
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        "import json, sys\n"
        "if sys.argv[1:] == ['doctor', '--json']:\n"
        "    print(json.dumps({'checks': {'config.load': {'details': {'model': 'gpt-6.3-astra'}}}}))\n"
        "sys.exit(0)\n",
    )
    fake_claude = _write_fake_cli(tmp_path, "claude", "import sys; sys.exit(0)\n")
    _patch_fake_binary(monkeypatch, {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude})

    agy_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert agy_res.available is True
    assert agy_res.detail == ""
    by_id = {m.id: m for m in agy_res.models}
    assert list(by_id) == [
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-pro-orchestrator",
        "gemini-pro-orchestrator-neon",
        "custom-model-v1",
        "gemini-4-carbon-low",
    ]
    assert by_id["gemini-4-hydrogen"].label == "Gemini 4 Hydrogen"
    assert by_id["gemini-4-hydrogen"].supported_efforts == ["low", "high"]
    assert by_id["gemini-4-neon"].label == "Gemini 4 Neon"
    assert by_id["gemini-4-neon"].supported_efforts == ["low", "medium", "xhigh"]
    assert by_id["gemini-pro-orchestrator"].supported_efforts == []
    assert by_id["gemini-pro-orchestrator-neon"].supported_efforts == []
    assert by_id["custom-model-v1"].supported_efforts is None
    assert by_id["gemini-4-carbon-low"].supported_efforts is None

    codex_res = asyncio.run(CodexAdapter("codex", AgentProfileConfig(adapter="codex")).discover_models())
    assert codex_res.models[0].supported_efforts == [
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ]
    claude_res = asyncio.run(ClaudeAdapter("claude", AgentProfileConfig(adapter="claude")).discover_models())
    assert all(m.supported_efforts == ["low", "medium", "high", "xhigh", "max"] for m in claude_res.models)

    # Non-benign stderr on exit-0 is preserved (with benign lines stripped) and redacted/bounded.
    fake_agy_warn = _write_fake_cli(
        tmp_path,
        "agy_warn",
        "import sys\n"
        "sys.stderr.write('Fetching available models...\\rReal warning sk-leaktoken1234\\rFetching available models\\n')\n"
        "print('gemini-4-hydrogen-low\\t(Low)')\n"
        "print('gemini-4-hydrogen-low\\tDup (Low)')\n"
        "print('orch-alias\\tMy Orchestrator Mode')\n"
        "sys.exit(0)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy_warn})
    warn_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert warn_res.available is True
    assert warn_res.detail == "Real warning [REDACTED]"
    assert warn_res.models[0].id == "gemini-4-hydrogen"
    assert warn_res.models[0].label == "gemini-4-hydrogen"
    assert warn_res.models[0].supported_efforts == ["low"]
    assert warn_res.models[1].id == "orch-alias"
    assert warn_res.models[1].supported_efforts == []


def test_stream_event_redacts_before_truncation_and_parsers_emit_verified_activities(
    tmp_path: Path,
) -> None:
    from rika.adapters import ActivityState, StreamEvent, append_stream_event
    from rika.adapters.agy import _AgyTurnParser
    from rika.adapters.claude import _ClaudeTurnParser
    from rika.adapters.codex import _CodexTurnParser

    allowed: tuple[ActivityState, ...] = (
        "idle",
        "thinking",
        "reading",
        "coding",
        "testing",
        "validating",
        "waiting",
        "retrying",
        "cooldown",
        "done",
        "error",
    )
    assert len(allowed) == 11

    ev = StreamEvent(
        agent_name="agy",
        kind="tool",
        text="read_file",
        timestamp="2026-12-16T00:00:00Z",
        activity="reading",
        detail=("x" * 115) + " sk-supersecret9999",
        sub_activity="cmd-" + ("y" * 40),
    )
    assert "sk-supersecret9999" not in (ev.detail or "")
    assert len(ev.detail or "") == 120
    assert len(ev.sub_activity or "") == 32

    ev_blank = StreamEvent(
        agent_name="agy",
        kind="status",
        text="ok",
        timestamp="2026-12-16T00:00:00Z",
        detail="   ",
        sub_activity=" \t ",
    )
    assert ev_blank.detail is None
    assert ev_blank.sub_activity is None

    ev_secret_sub = StreamEvent(
        agent_name="agy",
        kind="tool",
        text="cmd",
        timestamp="2026-12-16T00:00:00Z",
        sub_activity=("z" * 28) + " sk-subsecret1234",
    )
    assert "sk-subsecret1234" not in (ev_secret_sub.sub_activity or "")
    assert len(ev_secret_sub.sub_activity or "") == 32

    log_path = tmp_path / "streams" / "b1_agy.ndjson"
    emitted: list[StreamEvent] = []
    append_stream_event(log_path, ev, on_event=emitted.append)
    assert len(emitted) == 1 and "b1_agy.ndjson" in str(log_path)
    assert json.loads(log_path.read_text(encoding="utf-8").strip())["activity"] == "reading"

    ap = _AgyTurnParser()
    assert ap.on_stdout_events(
        json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon"}}),
        mode="READ_ONLY",
    )[0][2:] == ("thinking", "Session initialized", "init")
    assert ap.session_id == "c1"
    assert ap.reported_model == "gemini-4-neon"
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file"}}),
        mode="READ_ONLY",
    )[0][2:] == ("reading", "read_file", "read_file")
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_info": {"name": "replace_file_content"}}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("coding", "replace_file_content", "edit")
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file"}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("coding", "write_file", "edit")
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command"}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("testing", "run_command", "cmd")
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "custom_search_tool"}}),
        mode="READ_ONLY",
    )[0][2:] == ("thinking", "custom_search_tool", "custom_search_tool")
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "hi"}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("coding", "Drafting output", None)
    assert ap.on_stdout_events(
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "!"}}),
        mode="READ_ONLY",
    )[0][2:] == ("thinking", "Drafting output", None)
    assert ap.deltas == ["hi", "!"]
    assert ap.on_stdout_line(
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "?"}})
    ) == [("stdout", "?")]
    assert ap.deltas == ["hi", "!", "?"]
    assert ap.on_stdout_events(
        json.dumps({"event": "result", "result": {"status": "SUCCESS"}}),
        mode="READ_ONLY",
    )[0][2] == "done"
    ap_err = _AgyTurnParser()
    assert ap_err.on_stdout_events(
        json.dumps({"event": "result", "result": {"status": "ERROR", "error": "boom"}}),
        mode="READ_ONLY",
    )[0][2] == "error"

    cp = _CodexTurnParser(tmp_path / "c_raw.md")
    assert cp.on_stdout_events(
        json.dumps({"type": "thread.started", "thread_id": "t-99"}),
        mode="READ_ONLY",
    )[0][2:] == ("thinking", "Turn started", None)
    assert cp.thread_id == "t-99"
    assert cp.on_stdout_events(json.dumps({"type": "turn.started"}), mode="READ_ONLY")[0][2] == "thinking"
    assert cp.on_stdout_events(
        json.dumps({"type": "item.started", "item": {"type": "agent_message", "text": "draft"}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("coding", "Drafting output", None)
    assert cp.agent_messages == []
    assert cp.on_stdout_events(
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "final"}}),
        mode="READ_ONLY",
    )[0][2:] == ("thinking", "Drafting output", None)
    assert cp.agent_messages == ["final"]
    assert cp.on_stdout_events(
        json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}),
        mode="READ_ONLY",
    )[0][2:] == ("reading", "command_execution", "exec")
    assert cp.on_stdout_events(
        json.dumps({"type": "item.started", "item": {"type": "command_execution"}}),
        mode="WORKTREE_WRITE",
    )[0][2:] == ("testing", "command_execution", "exec")
    assert cp.on_stdout_events(
        json.dumps({"type": "item.completed", "item": {"type": "reasoning"}}),
        mode="READ_ONLY",
    )[0][2:] == ("reading", "reasoning", "reasoning")
    assert cp.on_stdout_events(json.dumps({"type": "turn.completed"}), mode="WORKTREE_WRITE")[0][2] == "done"
    assert cp.on_stdout_events(
        json.dumps({"type": "turn.failed", "message": "failed hard"}),
        mode="WORKTREE_WRITE",
    )[0][2] == "error"
    assert cp.has_error is True and cp.errors == ["failed hard"]

    clp = _ClaudeTurnParser()
    assert clp.on_stdout_events(
        json.dumps({"type": "assistant", "message": "hello", "session_id": "cs-1"}),
        mode="READ_ONLY",
    )[0][2] == "thinking"
    assert clp.session_id == "cs-1" and clp.assistant_chunks == ["hello"]
    assert clp.on_stdout_events(
        json.dumps({"type": "result", "is_error": True, "result": "fail"}),
        mode="READ_ONLY",
    )[0][2] == "error"
    clp_ok = _ClaudeTurnParser()
    assert clp_ok.on_stdout_events(
        json.dumps({"type": "result", "is_error": False, "result": "ok"}),
        mode="READ_ONLY",
    )[0][2] == "done"


def test_run_turn_legacy_two_tuple_parser_fallback_and_activity_preservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.adapters.base import ParsedTurnOutcome

    fake_agy = _write_fake_cli(
        tmp_path,
        "agy_legacy",
        "import sys\n"
        "print('   ', flush=True)\n"
        "print('LINE_ONE', flush=True)\n"
        "print('TOOL_CALL', flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    class _LegacyTwoTupleParser:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def on_stdout_line(self, line: str):
            self.lines.append(line)
            if "TOOL_CALL" in line:
                return [("tool", "legacy_tool")]
            return [("stdout", line)]

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            return ParsedTurnOutcome(
                cli_session_id="legacy-s1",
                is_error=False,
                response_text="\n".join(self.lines),
            )

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"))
    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _LegacyTwoTupleParser())
    events: list[StreamEvent] = []
    stream_log = tmp_path / "streams" / "legacy.ndjson"
    res = asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st",
            stream_log_path=stream_log,
            mode="READ_ONLY",
            on_event=events.append,
        )
    )
    assert res.status == "OK"
    assert res.cli_session_id == "legacy-s1"
    assert [(ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity) for ev in events] == [
        ("stdout", "LINE_ONE", None, None, None),
        ("tool", "legacy_tool", None, None, None),
    ]

    class _EmptyTextTelemetryParser:
        def on_stdout_line(self, line: str):
            return [("status", line)]

        def on_stdout_events(self, line: str, *, mode: str):
            del mode
            if "TOOL_CALL" in line:
                return [("status", "", "thinking", "Silent heartbeat", None)]
            return []

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(cli_session_id=None, is_error=False, response_text="done")

    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _EmptyTextTelemetryParser())
    tel_events: list[StreamEvent] = []
    res2 = asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st2",
            stream_log_path=tmp_path / "streams" / "tel.ndjson",
            mode="READ_ONLY",
            on_event=tel_events.append,
        )
    )
    assert res2.status == "OK"
    assert len(tel_events) == 1
    assert tel_events[0].activity == "thinking"
    assert tel_events[0].detail == "Silent heartbeat"


def test_long_fallback_tool_and_item_names_redact_before_truncation(
    tmp_path: Path,
) -> None:
    from rika.adapters import StreamEvent
    from rika.adapters.agy import _AgyTurnParser
    from rika.adapters.codex import _CodexTurnParser

    agy_tool = ("a" * 27) + " sk-secret1234"
    ap = _AgyTurnParser()
    agy_events = ap.on_stdout_events(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {"step_type": "tool", "tool_name": agy_tool},
            }
        ),
        mode="READ_ONLY",
    )
    assert len(agy_events) == 1
    kind, text, act, detail, sub_act = agy_events[0]
    ev_agy = StreamEvent(
        agent_name="agy",
        kind=kind,
        text=text,
        timestamp="2026-12-16T00:00:00Z",
        activity=act,
        detail=detail,
        sub_activity=sub_act,
    )
    assert ev_agy.detail == ("a" * 27) + " [REDACTED]"
    assert ev_agy.sub_activity is not None
    assert len(ev_agy.sub_activity) == 32
    assert "sk-" not in ev_agy.sub_activity
    assert ev_agy.sub_activity == ("a" * 27) + " [RED"

    codex_item = "custom_tool_" + ("b" * 15) + " sk-codex9876"
    cp = _CodexTurnParser(tmp_path / "codex_raw.md")
    codex_events = cp.on_stdout_events(
        json.dumps({"type": "item.completed", "item": {"type": codex_item}}),
        mode="READ_ONLY",
    )
    assert len(codex_events) == 1
    ckind, ctext, cact, cdetail, csub = codex_events[0]
    ev_codex = StreamEvent(
        agent_name="codex",
        kind=ckind,
        text=ctext,
        timestamp="2026-12-16T00:00:00Z",
        activity=cact,
        detail=cdetail,
        sub_activity=csub,
    )
    assert ev_codex.detail == "custom_tool_" + ("b" * 15) + " [REDACTED]"
    assert ev_codex.sub_activity is not None
    assert len(ev_codex.sub_activity) == 32
    assert "sk-" not in ev_codex.sub_activity
    assert ev_codex.sub_activity == "custom_tool_" + ("b" * 15) + " [RED"


def test_agy_print_timeout_returns_timeout_and_error_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy_print_timeout",
        """
import json, sys, time

args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.5.30")
    sys.exit(0)
if args == ["usage", "--json"]:
    print(json.dumps({"status": "SUCCESS", "command": {"data": {"groups": []}}}))
    sys.exit(0)

prompt = json.loads(sys.stdin.buffer.read().decode("utf-8"))["message"]["content"]

if prompt == "CASE_1_PRINT_TIMEOUT":
    print(json.dumps({"event": "init", "conversation_id": "c-pt1", "init": {"model": "gemini-4-neon"}}), flush=True)
    sys.stderr.write('AGY_ERROR: {"short_error":"print timeout after 30s","status":"DEADLINE_EXCEEDED","reason":"print_timeout"}\\n')
    sys.stderr.flush()
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt1", "status": "SUCCESS", "response": "", "finished_reason": "print_timeout"}}), flush=True)
    sys.exit(0)

if prompt == "CASE_2_MIXED_CASE_PARTIAL":
    print(json.dumps({"event": "init", "conversation_id": "c-pt2"}), flush=True)
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt2", "status": "SUCCESS", "response": "partial", "finished_reason": "PRINT_TIMEOUT"}}), flush=True)
    sys.exit(0)

if prompt == "CASE_3A_EMPTY_RESULT_STDERR":
    print(json.dumps({"event": "init", "conversation_id": "c-pt3a"}), flush=True)
    sys.stderr.write("AGY_ERROR: print timeout after 60s\\n")
    sys.stderr.flush()
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt3a", "status": "SUCCESS", "response": ""}}), flush=True)
    sys.exit(0)

if prompt == "CASE_3B_TRUNCATED_DELTA_STDERR":
    print(json.dumps({"event": "init", "conversation_id": "c-pt3b"}), flush=True)
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "partial"}}), flush=True)
    sys.stderr.write('AGY_ERROR: {"reason": "print_timeout"}\\n')
    sys.stderr.flush()
    sys.exit(0)

if prompt == "CASE_4A_COMPLETED_OK_WITH_NOTE":
    print(json.dumps({"event": "init", "conversation_id": "c-pt4a"}), flush=True)
    sys.stderr.write("note: print timeout after 5s\\n")
    sys.stderr.flush()
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt4a", "status": "SUCCESS", "response": "Explained print timeout after 5s."}}), flush=True)
    sys.exit(0)

if prompt == "CASE_4B_EXPLICIT_ERROR_RATE_LIMIT":
    print(json.dumps({"event": "init", "conversation_id": "c-pt4b"}), flush=True)
    sys.stderr.write("print timeout after\\n")
    sys.stderr.flush()
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt4b", "status": "ERROR", "error": "rate limit"}}), flush=True)
    sys.exit(1)

if prompt == "CASE_4C_OS_TIMEOUT":
    time.sleep(10)
    sys.exit(0)

if prompt == "CASE_4D_JETSKI_NO_OUTPUT":
    print(json.dumps({"event": "init", "conversation_id": "c-pt4d"}), flush=True)
    sys.stderr.write("jetski: no output produced\\n")
    sys.stderr.flush()
    print(json.dumps({"event": "result", "result": {"conversation_id": "c-pt4d", "status": "SUCCESS", "response": ""}}), flush=True)
    sys.exit(0)
""",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_agy})

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"), default_cooldown_sec=300)
    staging_dir = tmp_path / "staging"

    # 1. Explicit finished_reason="print_timeout" with empty response and exit_code=0
    events_1: list[StreamEvent] = []
    res1 = asyncio.run(
        adapter.run_turn(
            "CASE_1_PRINT_TIMEOUT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt1.ndjson",
            mode="READ_ONLY",
            on_event=events_1.append,
        )
    )
    assert res1.status == "TIMEOUT"
    assert res1.exit_code == 0
    assert res1.artifact_path is None
    assert res1.cooldown_sec is None
    assert res1.cli_session_id == "c-pt1"
    assert res1.reported_model == "gemini-4-neon"
    assert "print_timeout" in res1.stderr_snippet
    assert not (staging_dir / "agy_turn.md").exists()
    result_events_1 = [ev for ev in events_1 if ev.kind == "status" and ev.text.startswith("result ")]
    assert len(result_events_1) == 1
    assert result_events_1[0].activity == "error"
    assert result_events_1[0].detail == "agy print_timeout exceeded"

    # 2. Mixed-case PRINT_TIMEOUT with empty stderr and partial response
    res2 = asyncio.run(
        adapter.run_turn(
            "CASE_2_MIXED_CASE_PARTIAL",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt2.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res2.status == "TIMEOUT"
    assert res2.exit_code == 0
    assert res2.artifact_path is None
    assert res2.cooldown_sec is None
    assert res2.stderr_snippet == "agy print_timeout exceeded"
    assert not (staging_dir / "agy_turn.md").exists()

    # 3a. Empty result without finished_reason + print timeout stderr
    res3a = asyncio.run(
        adapter.run_turn(
            "CASE_3A_EMPTY_RESULT_STDERR",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt3a.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res3a.status == "TIMEOUT"
    assert res3a.exit_code == 0
    assert res3a.cooldown_sec is None
    assert res3a.artifact_path is None

    # 3b. Truncated mid-delta turn without result event + print_timeout reason in stderr
    res3b = asyncio.run(
        adapter.run_turn(
            "CASE_3B_TRUNCATED_DELTA_STDERR",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt3b.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res3b.status == "TIMEOUT"
    assert res3b.exit_code == 0
    assert res3b.artifact_path is None

    # 4a. Non-false-positive: completed result with non-empty response + stderr note
    res4a = asyncio.run(
        adapter.run_turn(
            "CASE_4A_COMPLETED_OK_WITH_NOTE",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt4a.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res4a.status == "OK"
    assert res4a.artifact_path == str(staging_dir / "agy_turn.md")
    (staging_dir / "agy_turn.md").unlink()

    # 4b. Non-false-positive: explicit ERROR rate limit is not overridden to TIMEOUT
    res4b = asyncio.run(
        adapter.run_turn(
            "CASE_4B_EXPLICIT_ERROR_RATE_LIMIT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt4b.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res4b.status == "RATE_LIMITED"
    assert res4b.artifact_path is None

    # 4c. Non-false-positive: OS timeout still yields exit_code=None
    res4c = asyncio.run(
        adapter.run_turn(
            "CASE_4C_OS_TIMEOUT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt4c.ndjson",
            mode="READ_ONLY",
            timeout_sec=1,
        )
    )
    assert res4c.status == "TIMEOUT"
    assert res4c.exit_code is None
    assert res4c.artifact_path is None

    # 4d. Non-false-positive: jetski no output produced still yields ERROR
    res4d = asyncio.run(
        adapter.run_turn(
            "CASE_4D_JETSKI_NO_OUTPUT",
            cwd=tmp_path,
            staging_dir=staging_dir,
            stream_log_path=tmp_path / "streams" / "pt4d.ndjson",
            mode="READ_ONLY",
        )
    )
    assert res4d.status == "ERROR"
    assert res4d.artifact_path is None

    # 4e. AgyAdapter.build_turn_argv unchanged
    argv = adapter.build_turn_argv(["agy"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    idx = argv.index("--print-timeout")
    assert argv[idx : idx + 2] == ["--print-timeout", "90s"]


def test_stream_event_supports_optional_swarm_task_id_and_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    from rika.adapters import CodexAdapter, StreamEvent
    from rika.config import AgentProfileConfig

    ev_default = StreamEvent(
        agent_name="agy",
        kind="status",
        text="hello",
        timestamp="2026-12-16T00:00:00Z",
    )
    assert ev_default.task_id is None
    assert ev_default.role is None

    ev_swarm = StreamEvent(
        agent_name="codex",
        kind="tool",
        text="checking",
        timestamp="2026-12-16T00:00:01Z",
        activity="validating",
        task_id=4,
        role="verifier",
    )
    assert ev_swarm.task_id == 4
    assert ev_swarm.role == "verifier"

    with pytest.raises(ValidationError):
        StreamEvent(
            agent_name="codex",
            kind="status",
            text="bad role",
            timestamp="2026-12-16T00:00:01Z",
            role="moderator",  # type: ignore[arg-type]
        )

    # Also verify CliAdapterBase.run_turn writes task_id and role into disk NDJSON events
    # BEFORE invoking on_event, across both stdout and stderr events.
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex_swarm_telemetry",
        """
import json, sys
print(json.dumps({"type": "thread.started", "thread_id": "t-1"}), flush=True)
print("stderr telemetry line", file=sys.stderr, flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}), flush=True)
print(json.dumps({"type": "turn.completed"}), flush=True)
""",
    )
    _patch_fake_binary(monkeypatch, {"codex": fake_codex})
    profile = AgentProfileConfig(adapter="codex", enabled=True, binary="")
    adapter = CodexAdapter("codex", profile, default_cooldown_sec=300)
    log_file = tmp_path / "streams" / "swarm_sw1_t4_a1_worker_codex.ndjson"
    observed_disk_lines_at_callback: list[int] = []
    emitted: list[StreamEvent] = []

    def _on_event(ev: StreamEvent) -> None:
        emitted.append(ev)
        disk_lines = [ln for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        observed_disk_lines_at_callback.append(len(disk_lines))
        last_on_disk = json.loads(disk_lines[-1])
        assert last_on_disk["task_id"] == 4
        assert last_on_disk["role"] == "worker"

    res = asyncio.run(
        adapter.run_turn(
            "prompt",
            cwd=tmp_path,
            staging_dir=tmp_path / "staging",
            stream_log_path=log_file,
            mode="WORKTREE_WRITE",
            on_event=_on_event,
            task_id=4,
            role="worker",
            timeout_sec=30,
        )
    )
    assert res.status == "OK"
    lines = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) >= 3
    assert all(item["task_id"] == 4 and item["role"] == "worker" for item in lines)
    assert any(item["kind"] == "stderr" for item in lines)
    assert observed_disk_lines_at_callback == list(range(1, len(lines) + 1))
    assert all(ev.task_id == 4 and ev.role == "worker" for ev in emitted)


def test_agy_6tuple_deltas_normalized_captions_and_preserved_result_text() -> None:
    from rika.adapters.agy import _AgyTurnParser

    p = _AgyTurnParser()
    ev_in = p.on_stdout_stream_events(
        '{"event":"step_update","step_update":{"step_type":"user_input","state":"DONE"}}',
        mode="READ_ONLY",
    )
    assert ev_in[0][3] == "Processing prompt" and ev_in[0][5] is False
    ev_th = p.on_stdout_stream_events(
        '{"event":"step_update","step_update":{"step_type":"thought","state":"DONE"}}',
        mode="READ_ONLY",
    )
    assert ev_th[0][3] == "Reasoning..." and ev_th[0][5] is False
    ev_td = p.on_stdout_stream_events(
        '{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"hello"}}',
        mode="READ_ONLY",
    )
    assert ev_td[0][0] == "stdout" and ev_td[0][3] == "Drafting output" and ev_td[0][5] is True
    ev_ok = p.on_stdout_stream_events(
        '{"event":"result","result":{"status":"SUCCESS"}}',
        mode="READ_ONLY",
    )
    assert ev_ok[0][1] == "result status=SUCCESS" and ev_ok[0][3] == "Turn completed" and ev_ok[0][5] is False
    ev_err = p.on_stdout_stream_events(
        '{"event":"result","result":{"status":"ERROR","error":"Quota hit"}}',
        mode="READ_ONLY",
    )
    assert ev_err[0][2] == "error" and "Quota hit" in (ev_err[0][3] or "")

    # Verify on_stdout_events delegates cleanly to on_stdout_stream_events slicing [:5]
    sample_lines = [
        '{"event":"init","conversation_id":"c-5tuple","init":{"model":"gemini-4"}}',
        '{"event":"step_update","step_update":{"step_type":"user_input","state":"DONE"}}',
        '{"event":"step_update","step_update":{"step_type":"thought","state":"DONE"}}',
        '{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"chunk"}}',
        '{"event":"step_update","step_update":{"step_type":"tool","tool_name":"read_file","state":"DONE"}}',
        '{"event":"result","result":{"status":"SUCCESS"}}',
        "plain non-json stdout",
    ]
    for mode_val in ("READ_ONLY", "WORKTREE_WRITE"):
        p_stream = _AgyTurnParser()
        p_5tup = _AgyTurnParser()
        for sample in sample_lines:
            expected_5 = [item[:5] for item in p_stream.on_stdout_stream_events(sample, mode=mode_val)]
            actual_5 = p_5tup.on_stdout_events(sample, mode=mode_val)
            assert actual_5 == expected_5
            assert all(len(t) == 5 for t in actual_5)


def test_run_turn_delta_redactor_flush_boundaries_and_tuple_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.adapters.base import ParsedTurnOutcome

    # 1) 6-tuple parser: stderr/status/tool do NOT flush buffered delta_redactor;
    #    whitespace deltas (" ", "\n") are preserved; non-delta stdout, terminal
    #    done/error, and EOF each flush with (activity=None, detail=None, sub_activity=None, delta=True).
    fake_stream_cli = _write_fake_cli(
        tmp_path,
        "agy_stream_flush",
        "import sys\n"
        "print('DELTA:Auth', flush=True)\n"
        "print('STDERR_NOTE', file=sys.stderr, flush=True)\n"
        "print('STATUS_NOTE', flush=True)\n"
        "print('TOOL_NOTE', flush=True)\n"
        "print('DELTA:orization: Bearer split_secret_99', flush=True)\n"
        "print('DELTA_SPACE', flush=True)\n"
        "print('DELTA_NL', flush=True)\n"
        "print('DELTA:pre_plain=sk-1234567890abcdef', flush=True)\n"
        "print('NON_DELTA_STDOUT', flush=True)\n"
        "print('DELTA:pre_done=sk-done1234567890', flush=True)\n"
        "print('DONE_NOTE', flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_stream_cli})

    class _SixTupleFlushParser:
        def on_stdout_stream_events(self, line: str, *, mode: str):
            del mode
            if line.startswith("DELTA:"):
                return [("stdout", line[len("DELTA:") :], "thinking", "Drafting output", None, True)]
            if line == "DELTA_SPACE":
                return [("stdout", " ", "thinking", "Drafting output", None, True)]
            if line == "DELTA_NL":
                return [("stdout", "\n", "thinking", "Drafting output", None, True)]
            if line == "STATUS_NOTE":
                return [("status", "thinking", "thinking", "Reasoning...", None, False)]
            if line == "TOOL_NOTE":
                return [("tool", "read_file", "reading", "read_file", "read_file", False)]
            if line == "NON_DELTA_STDOUT":
                return [("stdout", "PLAIN_STDOUT", None, None, None, False)]
            if line == "DONE_NOTE":
                return [("status", "result status=SUCCESS", "done", "Turn completed", None, False)]
            return []

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(cli_session_id="s-6t", is_error=False, response_text="ok")

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"))
    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _SixTupleFlushParser())
    events_1: list[StreamEvent] = []
    log_1 = tmp_path / "streams" / "six_tuple_done.ndjson"
    res_1 = asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_6t_1",
            stream_log_path=log_1,
            mode="READ_ONLY",
            on_event=events_1.append,
        )
    )
    assert res_1.status == "OK"
    stderr_tuples = [
        (ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta)
        for ev in events_1
        if ev.kind == "stderr"
    ]
    assert stderr_tuples == [("stderr", "STDERR_NOTE", None, None, None, False)]
    assert [
        (ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta)
        for ev in events_1
        if ev.kind != "stderr"
    ] == [
        ("stdout", "", "thinking", "Drafting output", None, True),
        ("status", "thinking", "thinking", "Reasoning...", None, False),
        ("tool", "read_file", "reading", "read_file", "read_file", False),
        ("stdout", "", "thinking", "Drafting output", None, True),
        ("stdout", "Authorization: Bearer [REDACTED] \n", "thinking", "Drafting output", None, True),
        ("stdout", "pre_plain=[REDACTED]", None, None, None, True),
        ("stdout", "PLAIN_STDOUT", None, None, None, False),
        ("stdout", "", "thinking", "Drafting output", None, True),
        ("stdout", "pre_done=[REDACTED]", None, None, None, True),
        ("status", "result status=SUCCESS", "done", "Turn completed", None, False),
    ]
    assert "split_secret_99" not in log_1.read_text(encoding="utf-8")

    # 2) Terminal error flushes buffered delta strictly before error, and EOF flushes
    #    non-empty whitespace delta ("   ") without dropping it (even with activity=None).
    fake_err_eof_cli = _write_fake_cli(
        tmp_path,
        "agy_err_eof",
        "print('DELTA:pre_err=sk-err1234567890', flush=True)\n"
        "print('ERROR_NOTE', flush=True)\n"
        "print('DELTA_WS', flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_err_eof_cli})

    class _ErrAndEofParser:
        def on_stdout_stream_events(self, line: str, *, mode: str):
            del mode
            if line.startswith("DELTA:"):
                return [("stdout", line[len("DELTA:") :], "thinking", "Drafting output", None, True)]
            if line == "ERROR_NOTE":
                return [("status", "result status=ERROR", "error", "Backend failure", None, False)]
            if line == "DELTA_WS":
                return [("stdout", "   ", None, None, None, True)]
            return []

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(
                cli_session_id="s-err",
                is_error=True,
                response_text=None,
                error_detail="Backend failure",
            )

    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _ErrAndEofParser())
    events_2: list[StreamEvent] = []
    res_2 = asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_6t_2",
            stream_log_path=tmp_path / "streams" / "six_tuple_err_eof.ndjson",
            mode="READ_ONLY",
            on_event=events_2.append,
        )
    )
    assert res_2.status == "ERROR"
    assert [
        (ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta)
        for ev in events_2
    ] == [
        ("stdout", "", "thinking", "Drafting output", None, True),
        ("stdout", "pre_err=[REDACTED]", None, None, None, True),
        ("status", "result status=ERROR", "error", "Backend failure", None, False),
        ("stdout", "   ", None, None, None, True),
    ]

    # 3) 5-tuple on_stdout_events and 2-tuple on_stdout_line parsers both emit delta=False.
    fake_legacy_cli = _write_fake_cli(
        tmp_path,
        "agy_tuple_fallback",
        "print('ONE', flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_legacy_cli})

    class _FiveTupleParser:
        def on_stdout_events(self, line: str, *, mode: str):
            del mode
            return [("stdout", line, "thinking", "Five tuple", "step")]

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(cli_session_id=None, is_error=False, response_text="ok")

    class _TwoTupleParser:
        def on_stdout_line(self, line: str):
            return [("stdout", line)]

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(cli_session_id=None, is_error=False, response_text="ok")

    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _FiveTupleParser())
    events_5t: list[StreamEvent] = []
    asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_5t",
            stream_log_path=tmp_path / "streams" / "five_tuple.ndjson",
            mode="READ_ONLY",
            on_event=events_5t.append,
        )
    )
    assert [(ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta) for ev in events_5t] == [
        ("stdout", "ONE", "thinking", "Five tuple", "step", False)
    ]

    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _TwoTupleParser())
    events_2t: list[StreamEvent] = []
    asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_2t",
            stream_log_path=tmp_path / "streams" / "two_tuple.ndjson",
            mode="READ_ONLY",
            on_event=events_2t.append,
        )
    )
    assert [(ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta) for ev in events_2t] == [
        ("stdout", "ONE", None, None, None, False)
    ]


def test_codex_file_change_emits_coding_in_worktree_write_and_reading_in_read_only(
    tmp_path: Path,
) -> None:
    parser = _CodexTurnParser(tmp_path / "codex_raw.md")
    started = json.dumps({"type": "item.started", "item": {"id": "fc1", "type": "file_change"}})
    completed = json.dumps({"type": "item.completed", "item": {"id": "fc1", "type": "file_change"}})

    assert parser.on_stdout_events(started, mode="WORKTREE_WRITE") == [
        ("tool", "item.started file_change", "coding", "file_change", "edit")
    ]
    assert parser.on_stdout_events(completed, mode="WORKTREE_WRITE") == [
        ("tool", "item.completed file_change", "coding", "file_change", "edit")
    ]
    assert parser.on_stdout_events(started, mode="READ_ONLY") == [
        ("tool", "item.started file_change", "reading", "file_change", "read")
    ]
    assert parser.on_stdout_events(completed, mode="READ_ONLY") == [
        ("tool", "item.completed file_change", "reading", "file_change", "read")
    ]


def test_base_adapter_suppresses_repeated_empty_delta_events_while_preserving_transitions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rika.adapters.base import ParsedTurnOutcome

    fake_cli = _write_fake_cli(
        tmp_path,
        "agy_empty_delta_dedup",
        "print('CHUNK:Hello ', flush=True)\n"
        "print('CHUNK:token ', flush=True)\n"
        "print('CHUNK:sk-secret123456', flush=True)\n"
        "print('CHUNK_NL', flush=True)\n"
        "print('STATUS_RESET', flush=True)\n"
        "print('PHASE1:part1', flush=True)\n"
        "print('PHASE1:part2', flush=True)\n"
        "print('PHASE2:part3', flush=True)\n"
        "print('DONE_NOTE', flush=True)\n",
    )
    _patch_fake_binary(monkeypatch, {"agy": fake_cli})

    class _EmptyDeltaDedupParser:
        def on_stdout_stream_events(self, line: str, *, mode: str):
            del mode
            if line.startswith("CHUNK:"):
                return [("stdout", line[len("CHUNK:") :], "coding", "Drafting output", None, True)]
            if line == "CHUNK_NL":
                return [("stdout", "\n", "coding", "Drafting output", None, True)]
            if line == "STATUS_RESET":
                return [("status", "step complete", "reading", "Inspecting", None, False)]
            if line.startswith("PHASE1:"):
                return [("stdout", line[len("PHASE1:") :], "coding", "Drafting output", None, True)]
            if line.startswith("PHASE2:"):
                return [("stdout", line[len("PHASE2:") :], "thinking", "Reviewing", None, True)]
            if line == "DONE_NOTE":
                return [("status", "result status=SUCCESS", "done", "Turn completed", None, False)]
            return []

        def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
            del output
            return ParsedTurnOutcome(cli_session_id="s-dedup", is_error=False, response_text="ok")

    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy"))
    monkeypatch.setattr(adapter, "new_turn_parser", lambda _st: _EmptyDeltaDedupParser())
    events: list[StreamEvent] = []
    res = asyncio.run(
        adapter.run_turn(
            "hi",
            cwd=tmp_path,
            staging_dir=tmp_path / "st_dedup",
            stream_log_path=tmp_path / "streams" / "empty_delta_dedup.ndjson",
            mode="READ_ONLY",
            on_event=events.append,
        )
    )
    assert res.status == "OK"
    tuples = [
        (ev.kind, ev.text, ev.activity, ev.detail, ev.sub_activity, ev.delta)
        for ev in events
    ]
    assert tuples == [
        ("stdout", "", "coding", "Drafting output", None, True),
        ("stdout", "Hello token [REDACTED]\n", "coding", "Drafting output", None, True),
        ("status", "step complete", "reading", "Inspecting", None, False),
        ("stdout", "", "coding", "Drafting output", None, True),
        ("stdout", "", "thinking", "Reviewing", None, True),
        ("stdout", "part1part2part3", None, None, None, True),
        ("status", "result status=SUCCESS", "done", "Turn completed", None, False),
    ]
    assert sum(1 for ev in events if ev.delta and ev.text == "" and ev.activity == "coding") == 2







