"""Subprocess and unit tests for Rika's zero-dependency tool-only stdio MCP server."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from rika import __version__
from rika.blackboard import atomic_write_text, init_blackboard
from rika.db import Database
from rika.mcp_server import (
    MAX_LINE_BYTES,
    SUPPORTED_PROTOCOL_VERSIONS,
    McpStdioServer,
    build_mcp_config,
    is_nested_session,
    main as mcp_main,
    run_stdio_server,
)


def _setup_mcp_test_repo(repo: Path, *, agent_name: str = "agy") -> int:
    """Create a git-bounded initialized Rika room with Unicode artifacts, delta, decision, and diff."""
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    init_blackboard(repo)
    atomic_write_text(repo / ".rika" / "BRIEF.md", "Build Rika cleanly — 日本語テスト.\n")
    atomic_write_text(
        repo / ".rika" / "MANIFEST.md",
        f"# Manifest\n\n- .rika/artifacts/r1_{agent_name}.md\n",
    )
    run_id = "20261214T000000Z-abcdef"
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, agent_name, "TURN_OK", "ok", lease_token=tok)
        db.record_round_delta(
            1,
            1,
            ".rika/deltas/r1_delta.md",
            "## Delta R1\nConsensus reached on café & naïve handling.\n",
            tok,
        )
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Use SQLite WAL", "Canonical store — 安全第一.", None, tok)
        wt_id = db.create_worktree(
            run_id,
            agent_name,
            f"rika/{run_id}/{agent_name}",
            str(repo.parent / f"wt_{agent_name}"),
            "deadbeef",
            tok,
        )
    finally:
        db.release_lease(tok)

    atomic_write_text(
        repo / ".rika" / "artifacts" / f"r1_{agent_name}.md",
        f"Artifact from {agent_name}: αβγδ 🚀 " + ("Z" * 100) + " — tail.\n",
    )
    atomic_write_text(
        repo / ".rika" / "artifacts" / f"bakeoff_{run_id}_{agent_name}.diff",
        "diff --git a/a.py b/a.py\n+# UTF-8 diff: こんにちは\n+ok = True\n",
    )
    return wt_id


async def _send_json_line(proc: asyncio.subprocess.Process, payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    proc.stdin.write(raw)
    await proc.stdin.drain()


async def _read_json_line(proc: asyncio.subprocess.Process) -> dict[str, Any]:
    assert proc.stdout is not None
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=10.0)
    assert line.endswith(b"\n"), f"Expected LF-terminated JSON line, got {line!r}"
    return json.loads(line.decode("utf-8"))


def test_mcp_server_imports_no_heavy_cli_or_web_frameworks() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import rika.mcp_server, sys; "
                "mods = set(sys.modules); "
                "print(','.join(sorted({'typer','starlette','uvicorn','anyio'} & mods)))"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == ""


def test_is_nested_session_and_build_mcp_config(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("RIKA_NESTED", raising=False)
    assert is_nested_session() is False
    monkeypatch.setenv("RIKA_NESTED", "0")
    assert is_nested_session() is False
    monkeypatch.setenv("RIKA_NESTED", " 1 ")
    assert is_nested_session() is True

    global_cfg = build_mcp_config()
    assert global_cfg == {
        "mcpServers": {
            "rika": {
                "command": sys.executable,
                "args": ["-m", "rika.mcp_server"],
            }
        }
    }


def test_print_config_global_and_pinned_without_requiring_initialized_room(tmp_path: Path) -> None:
    buf_global = io.StringIO()
    with contextlib.redirect_stdout(buf_global):
        rc_global = run_stdio_server(print_config=True)
    assert rc_global == 0
    cfg_global = json.loads(buf_global.getvalue())
    assert cfg_global["mcpServers"]["rika"]["command"] == sys.executable
    assert cfg_global["mcpServers"]["rika"]["args"] == ["-m", "rika.mcp_server"]

    buf_pinned = io.StringIO()
    with contextlib.redirect_stdout(buf_pinned):
        rc_pinned = run_stdio_server(repo=tmp_path, print_config=True)
    assert rc_pinned == 0
    cfg_pinned = json.loads(buf_pinned.getvalue())
    args = cfg_pinned["mcpServers"]["rika"]["args"]
    assert cfg_pinned["mcpServers"]["rika"]["command"] == sys.executable
    assert args[:3] == ["-m", "rika.mcp_server", "--repo"]
    assert args[3] == str(Path(os.path.realpath(tmp_path)))

    err_buf = io.StringIO()
    out_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf):
        rc_bad = run_stdio_server(repo=Path("bad\x00path"), print_config=True, stderr=err_buf)
    assert rc_bad == 1
    assert err_buf.getvalue().strip()


def test_subprocess_mcp_full_lifecycle_all_five_tools_and_unicode(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sub = repo / "pkg" / "nested"
    sub.mkdir(parents=True)
    wt_id = _setup_mcp_test_repo(repo)
    uninit = tmp_path / "uninit"
    uninit.mkdir()

    async def _exercise() -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rika.mcp_server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(repo),
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        # 1) initialize (2025-06-18)
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
        )
        init_resp = await _read_json_line(proc)
        assert init_resp["id"] == 1
        assert init_resp["result"]["protocolVersion"] == "2025-06-18"
        assert init_resp["result"]["serverInfo"] == {"name": "rika", "version": __version__}
        assert init_resp["result"]["capabilities"] == {"tools": {"listChanged": False}}
        assert init_resp["result"].get("instructions")

        # 2) notifications/initialized emits zero bytes before ping -> 3) ping == {}
        await _send_json_line(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        await _send_json_line(proc, {"jsonrpc": "2.0", "id": 2, "method": "ping"})
        ping_resp = await _read_json_line(proc)
        assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

        # 4) tools/list
        await _send_json_line(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        list_resp = await _read_json_line(proc)
        tools = list_resp["result"]["tools"]
        assert len(tools) == 5
        tools_by_name = {tool["name"]: tool for tool in tools}
        assert set(tools_by_name) == {
            "rika_status",
            "rika_hot_context",
            "rika_get_delta",
            "rika_get_artifact",
            "rika_get_worktree_diff",
        }
        expected_annotations = {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }
        for name, tool in tools_by_name.items():
            assert tool["annotations"] == expected_annotations, f"Bad annotations on {name}"
            desc_lower = tool["description"].lower()
            assert "untrusted" in desc_lower, f"Missing untrusted-data note on {name}"
            assert "repo_path" in tool["description"] and "absolute" in desc_lower
            schema_json = json.dumps(tool["inputSchema"])
            assert "anyOf" not in schema_json, f"Schema for {name} still contains anyOf"
            assert "$defs" not in tool["inputSchema"]

        # 5a) rika_status with omitted arguments (uses cwd)
        await _send_json_line(
            proc,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rika_status"}},
        )
        status_resp = await _read_json_line(proc)
        status_res = status_resp["result"]
        assert status_res["isError"] is False
        assert "structuredContent" in status_res
        assert json.loads(status_res["content"][0]["text"]) == status_res["structuredContent"]
        assert status_res["structuredContent"]["decision_count"] == 1
        assert os.path.normcase(status_res["structuredContent"]["repo_root"]) == os.path.normcase(
            os.path.realpath(repo)
        )

        # 5b) rika_status with explicit repo_path pointing to subdirectory
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "rika_status", "arguments": {"repo_path": str(sub)}},
            },
        )
        status_sub_resp = await _read_json_line(proc)
        assert status_sub_resp["result"]["isError"] is False
        assert os.path.normcase(
            status_sub_resp["result"]["structuredContent"]["repo_root"]
        ) == os.path.normcase(os.path.realpath(repo))

        # 5c) rika_hot_context
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "rika_hot_context", "arguments": {"repo_path": str(repo)}},
            },
        )
        hot_resp = await _read_json_line(proc)
        hot_res = hot_resp["result"]
        assert hot_res["isError"] is False
        assert "structuredContent" in hot_res
        hot_data = hot_res["structuredContent"]
        assert "日本語テスト" in hot_data["brief_md"]
        assert "安全第一" in hot_data["decisions_md"]
        assert hot_data["latest_delta"]["round_no"] == 1

        # 5d) rika_get_delta
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "rika_get_delta", "arguments": {"round_no": 1}},
            },
        )
        delta_resp = await _read_json_line(proc)
        delta_res = delta_resp["result"]
        assert delta_res["isError"] is False
        assert "structuredContent" in delta_res
        assert "café & naïve" in delta_res["structuredContent"]["content_md"]

        # 5e) rika_get_artifact (Unicode + offset/max_chars pagination)
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "rika_get_artifact",
                    "arguments": {
                        "round_no": 1,
                        "agent_name": "agy",
                        "offset": 0,
                        "max_chars": 30,
                    },
                },
            },
        )
        art1_resp = await _read_json_line(proc)
        art1_res = art1_resp["result"]
        assert art1_res["isError"] is False
        assert "structuredContent" in art1_res
        art1_data = art1_res["structuredContent"]
        assert art1_data["truncated"] is True
        assert art1_data["next_offset"] == 30
        assert "αβγδ 🚀" in art1_data["content"]

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "rika_get_artifact",
                    "arguments": {
                        "round_no": 1,
                        "agent_name": "agy",
                        "offset": art1_data["next_offset"],
                        "max_chars": 500,
                    },
                },
            },
        )
        art2_resp = await _read_json_line(proc)
        art2_res = art2_resp["result"]
        assert art2_res["isError"] is False
        assert art2_res["structuredContent"]["truncated"] is False
        assert art2_res["structuredContent"]["content"].endswith("— tail.\n")

        # 5f) rika_get_worktree_diff
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "rika_get_worktree_diff",
                    "arguments": {"worktree_id": wt_id},
                },
            },
        )
        diff_resp = await _read_json_line(proc)
        diff_res = diff_resp["result"]
        assert diff_res["isError"] is False
        assert "structuredContent" in diff_res
        assert "こんにちは" in diff_res["structuredContent"]["content"]

        # 5g) uninitialized path -> isError=True WITHOUT structuredContent
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "rika_status", "arguments": {"repo_path": str(uninit)}},
            },
        )
        err_resp = await _read_json_line(proc)
        err_res = err_resp["result"]
        assert err_res["isError"] is True
        assert "structuredContent" not in err_res
        assert err_res["content"][0]["text"].startswith("Error:")

        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0
        stderr_bytes = await proc.stderr.read()
        assert stderr_bytes == b""

    asyncio.run(_exercise())


def test_subprocess_mcp_protocol_version_negotiation_and_structured_content_gating(
    tmp_path: Path,
) -> None:
    assert SUPPORTED_PROTOCOL_VERSIONS == ("2025-06-18", "2025-03-26", "2024-11-05")
    repo = tmp_path / "repo"
    _setup_mcp_test_repo(repo)

    async def _run_case(client_version: str | None, expected_version: str, expect_structured: bool) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rika.mcp_server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(repo),
        )
        assert proc.stdin is not None and proc.stdout is not None
        init_params: dict[str, Any] = {} if client_version is None else {"protocolVersion": client_version}
        await _send_json_line(
            proc,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init_params},
        )
        init_resp = await _read_json_line(proc)
        assert init_resp["result"]["protocolVersion"] == expected_version

        await _send_json_line(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rika_status"}},
        )
        call_resp = await _read_json_line(proc)
        call_res = call_resp["result"]
        assert call_res["isError"] is False
        if expect_structured:
            assert "structuredContent" in call_res
            assert json.loads(call_res["content"][0]["text"]) == call_res["structuredContent"]
        else:
            assert "structuredContent" not in call_res

        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0

    async def _exercise_all() -> None:
        await _run_case("2025-03-26", "2025-03-26", False)
        await _run_case("2024-11-05", "2024-11-05", False)
        await _run_case("2099-01-01", "2025-06-18", True)
        await _run_case(None, "2025-06-18", True)

    asyncio.run(_exercise_all())


def test_subprocess_mcp_framing_resilience_crlf_bom_ids_batch_and_oversized_line(
    tmp_path: Path,
) -> None:
    assert MAX_LINE_BYTES == 1_048_576
    repo = tmp_path / "repo"
    _setup_mcp_test_repo(repo)

    async def _exercise() -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rika.mcp_server",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(repo),
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        # CRLF + id=0 preserved verbatim (int, not bool)
        proc.stdin.write(b'{"jsonrpc":"2.0","id":0,"method":"ping"}\r\n')
        await proc.stdin.drain()
        r_id0 = await _read_json_line(proc)
        assert r_id0 == {"jsonrpc": "2.0", "id": 0, "result": {}}
        assert type(r_id0["id"]) is int

        # UTF-8 BOM + CRLF + id="" preserved verbatim
        proc.stdin.write(b'\xef\xbb\xbf{"jsonrpc":"2.0","id":"","method":"ping"}\r\n')
        await proc.stdin.drain()
        r_empty_id = await _read_json_line(proc)
        assert r_empty_id == {"jsonrpc": "2.0", "id": "", "result": {}}

        # id=True and id=None -> -32600 with id=None
        proc.stdin.write(b'{"jsonrpc":"2.0","id":true,"method":"ping"}\n')
        await proc.stdin.drain()
        r_bool_id = await _read_json_line(proc)
        assert r_bool_id["id"] is None and r_bool_id["error"]["code"] == -32600

        proc.stdin.write(b'{"jsonrpc":"2.0","id":null,"method":"ping"}\n')
        await proc.stdin.drain()
        r_null_id = await _read_json_line(proc)
        assert r_null_id["id"] is None and r_null_id["error"]["code"] == -32600

        # Batch array -> -32600 with id=None
        proc.stdin.write(b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]\n')
        await proc.stdin.drain()
        r_batch = await _read_json_line(proc)
        assert r_batch["id"] is None and r_batch["error"]["code"] == -32600

        # Invalid UTF-8 and malformed JSON -> -32700 with id=None
        proc.stdin.write(b"\xff\xfe\xfd\n")
        await proc.stdin.drain()
        r_bad_utf8 = await _read_json_line(proc)
        assert r_bad_utf8["id"] is None and r_bad_utf8["error"]["code"] == -32700

        proc.stdin.write(b"{not valid json\n")
        await proc.stdin.drain()
        r_bad_json = await _read_json_line(proc)
        assert r_bad_json["id"] is None and r_bad_json["error"]["code"] == -32700

        # Blank line and unknown notification emit zero bytes; unknown request -> -32601
        proc.stdin.write(b"\r\n")
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/unknown","params":{"x":1}}\n')
        proc.stdin.write(b'{"jsonrpc":"2.0","id":10,"method":"resources/list"}\n')
        await proc.stdin.drain()
        r_unknown_method = await _read_json_line(proc)
        assert r_unknown_method["id"] == 10 and r_unknown_method["error"]["code"] == -32601

        # tools/call with arguments=None AND omitted arguments treats args as {}
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "rika_status", "arguments": None},
            },
        )
        r_null_args = await _read_json_line(proc)
        assert r_null_args["id"] == 11 and r_null_args["result"]["isError"] is False

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "rika_status"},
            },
        )
        r_omitted_args = await _read_json_line(proc)
        assert r_omitted_args["id"] == 12 and r_omitted_args["result"]["isError"] is False

        # round_no=True, round_no="1", and unknown tool -> -32602
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "rika_get_delta", "arguments": {"round_no": True}},
            },
        )
        r_bool_round = await _read_json_line(proc)
        assert r_bool_round["id"] == 13 and r_bool_round["error"]["code"] == -32602

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "rika_get_delta", "arguments": {"round_no": "1"}},
            },
        )
        r_str_round = await _read_json_line(proc)
        assert r_str_round["id"] == 14 and r_str_round["error"]["code"] == -32602

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {"name": "rika_unknown_tool", "arguments": {}},
            },
        )
        r_unknown_tool = await _read_json_line(proc)
        assert r_unknown_tool["id"] == 15 and r_unknown_tool["error"]["code"] == -32602

        # Non-dict params on request -> -32602
        await _send_json_line(
            proc,
            {"jsonrpc": "2.0", "id": 16, "method": "ping", "params": ["bad"]},  # type: ignore[dict-item]
        )
        r_bad_params = await _read_json_line(proc)
        assert r_bad_params["id"] == 16 and r_bad_params["error"]["code"] == -32602

        # Oversized line (> 1 MiB) emits -32600, drains tail cleanly, and next ping succeeds!
        proc.stdin.write(b"x" * 1_048_600 + b"\n")
        proc.stdin.write(b'{"jsonrpc":"2.0","id":17,"method":"ping"}\n')
        await proc.stdin.drain()
        r_oversized = await _read_json_line(proc)
        assert r_oversized["id"] is None and r_oversized["error"]["code"] == -32600
        r_after_oversized = await _read_json_line(proc)
        assert r_after_oversized == {"jsonrpc": "2.0", "id": 17, "result": {}}

        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0
        assert await proc.stderr.read() == b""

    asyncio.run(_exercise())


def test_subprocess_mcp_pinned_repo_startup_and_scope_enforcement(tmp_path: Path) -> None:
    uninit = tmp_path / "uninit"
    uninit.mkdir()
    uninit_proc = subprocess.run(
        [sys.executable, "-m", "rika.mcp_server", "--repo", str(uninit)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert uninit_proc.returncode == 1
    assert uninit_proc.stderr.strip()
    assert uninit_proc.stdout == ""

    missing_proc = subprocess.run(
        [sys.executable, "-m", "rika.mcp_server", "--repo", str(tmp_path / "nonexistent")],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert missing_proc.returncode == 1
    assert missing_proc.stderr.strip()

    pinned = tmp_path / "pinned"
    pinned_sub = pinned / "src"
    pinned_sub.mkdir(parents=True)
    _setup_mcp_test_repo(pinned)

    outside = tmp_path / "outside"
    outside.mkdir()
    _setup_mcp_test_repo(outside)

    async def _exercise_pinned() -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rika.mcp_server",
            "--repo",
            str(pinned),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(outside),
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
        )
        init_resp = await _read_json_line(proc)
        assert init_resp["result"]["protocolVersion"] == "2025-06-18"

        # Omitted repo_path uses pinned repo even when cwd is outside
        await _send_json_line(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rika_status"}},
        )
        ok_default = await _read_json_line(proc)
        assert ok_default["result"]["isError"] is False
        assert os.path.normcase(
            ok_default["result"]["structuredContent"]["repo_root"]
        ) == os.path.normcase(os.path.realpath(pinned))

        # Subdir inside pinned repo succeeds
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "rika_status", "arguments": {"repo_path": str(pinned_sub)}},
            },
        )
        ok_sub = await _read_json_line(proc)
        assert ok_sub["result"]["isError"] is False
        assert os.path.normcase(
            ok_sub["result"]["structuredContent"]["repo_root"]
        ) == os.path.normcase(os.path.realpath(pinned))

        # Outside repo_path rejected via isError=True and structuredContent omitted
        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "rika_status", "arguments": {"repo_path": str(outside)}},
            },
        )
        rejected = await _read_json_line(proc)
        assert rejected["id"] == 4
        assert rejected["result"]["isError"] is True
        assert "structuredContent" not in rejected["result"]
        assert "outside" in rejected["result"]["content"][0]["text"].lower()

        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0
        assert await proc.stderr.read() == b""

    asyncio.run(_exercise_pinned())


def test_subprocess_mcp_nested_empty_handshake_precedes_repo_validation(tmp_path: Path) -> None:
    env = {**os.environ, "RIKA_NESTED": "1"}
    payload = (
        b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
        b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
        b'{"jsonrpc":"2.0","id":3,"method":"tools/list"}\n'
        b'{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"rika_status"}}\n'
        b'{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"nonexistent_in_nested"}}\n'
    )
    proc = subprocess.run(
        [sys.executable, "-m", "rika.mcp_server", "--repo", str(tmp_path / "does_not_exist")],
        input=payload,
        capture_output=True,
        env=env,
    )
    assert proc.returncode == 0
    assert proc.stderr == b""
    lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines()]
    assert len(lines) == 5
    assert "RIKA_NESTED" in lines[0]["result"]["instructions"]
    assert lines[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}
    assert lines[2]["result"] == {"tools": []}
    assert lines[3]["result"]["isError"] is True
    assert "structuredContent" not in lines[3]["result"]
    assert "RIKA_NESTED=1" in lines[3]["result"]["content"][0]["text"]
    assert lines[4]["result"]["isError"] is True
    assert "structuredContent" not in lines[4]["result"]


def test_mcp_server_exact_line_boundary_and_stdout_redirect_protection(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    repo = tmp_path / "repo"
    _setup_mcp_test_repo(repo)

    # Exact MAX_LINE_BYTES payload + 3-byte BOM + 2-byte CRLF succeeds
    base_ping = b'{"jsonrpc":"2.0","id":42,"method":"ping"}'
    pad_len = MAX_LINE_BYTES - len(base_ping)
    exact_line = b"\xef\xbb\xbf" + base_ping + (b" " * pad_len) + b"\r\n"
    # MAX_LINE_BYTES + 1 payload + BOM + CRLF overflows -> -32600, then next ping works
    over_line = b"\xef\xbb\xbf" + (b" " * (MAX_LINE_BYTES + 1)) + b"\r\n"
    follow_ping = b'{"jsonrpc":"2.0","id":43,"method":"ping"}\n'

    in_buf = io.BytesIO(exact_line + over_line + follow_ping)
    out_buf = io.BytesIO()
    err_buf = io.StringIO()
    rc = run_stdio_server(repo=repo, stdin=in_buf, stdout=out_buf, stderr=err_buf)
    assert rc == 0
    assert err_buf.getvalue() == ""
    out_lines = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines()]
    assert out_lines[0] == {"jsonrpc": "2.0", "id": 42, "result": {}}
    assert out_lines[1]["id"] is None and out_lines[1]["error"]["code"] == -32600
    assert out_lines[2] == {"jsonrpc": "2.0", "id": 43, "result": {}}

    # Stray print() during dispatch must redirect to stderr and never corrupt JSON stdout
    import rika.mcp_server as mcp_mod

    def _noisy_summary(_root: Path) -> dict[str, Any]:
        print("STRAY STDOUT NOISE")
        return {"ok": True}

    monkeypatch.setattr(mcp_mod, "read_room_summary", _noisy_summary)
    noisy_in = io.BytesIO(
        b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"rika_status"}}\n'
    )
    noisy_out = io.BytesIO()
    noisy_err = io.StringIO()
    server = McpStdioServer(pinned_repo=repo, nested=False, stderr=noisy_err)
    assert server.serve(noisy_in, noisy_out) == 0
    assert "STRAY STDOUT NOISE" in noisy_err.getvalue()
    resp = json.loads(noisy_out.getvalue().decode("utf-8"))
    assert resp["id"] == 7 and resp["result"]["structuredContent"] == {"ok": True}


def test_mcp_server_tool_validation_bounds_query_errors_and_main_print_config(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _setup_mcp_test_repo(repo)
    server = McpStdioServer(pinned_repo=repo, nested=False)

    invalid_calls = [
        {"name": "rika_get_delta", "arguments": {"round_no": 0}},
        {"name": "rika_get_worktree_diff", "arguments": {"worktree_id": 0}},
        {"name": "rika_get_artifact", "arguments": {"round_no": 1, "agent_name": ""}},
        {"name": "rika_get_artifact", "arguments": {"round_no": 1, "agent_name": "agy", "offset": -1}},
        {"name": "rika_get_artifact", "arguments": {"round_no": 1, "agent_name": "agy", "max_chars": 0}},
        {
            "name": "rika_get_artifact",
            "arguments": {"round_no": 1, "agent_name": "agy", "max_chars": 100_001},
        },
        {"name": "rika_status", "arguments": {"bogus": 1}},
        {"name": "rika_status", "arguments": ["not-a-dict"]},
    ]
    for idx, params in enumerate(invalid_calls, start=100):
        frame = json.dumps(
            {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": params}
        ).encode("utf-8") + b"\n"
        raw_out = server.handle_line(frame)
        assert raw_out is not None
        resp = json.loads(raw_out.decode("utf-8"))
        assert resp["id"] == idx
        assert resp["error"]["code"] == -32602

    # Traversal-like agent_name and missing artifact/worktree -> isError=True (no structuredContent)
    for idx, params in enumerate(
        [
            {"name": "rika_get_artifact", "arguments": {"round_no": 1, "agent_name": "../evil"}},
            {"name": "rika_get_delta", "arguments": {"round_no": 99}},
            {"name": "rika_get_worktree_diff", "arguments": {"worktree_id": 999}},
        ],
        start=200,
    ):
        frame = json.dumps(
            {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": params}
        ).encode("utf-8") + b"\n"
        raw_out = server.handle_line(frame)
        assert raw_out is not None
        resp = json.loads(raw_out.decode("utf-8"))
        assert resp["id"] == idx
        assert resp["result"]["isError"] is True
        assert "structuredContent" not in resp["result"]

    # main(["--print-config"]) CLI entrypoint works cleanly
    cli_buf = io.StringIO()
    with contextlib.redirect_stdout(cli_buf):
        assert mcp_main(["--print-config"]) == 0
    cli_cfg = json.loads(cli_buf.getvalue())
    assert cli_cfg["mcpServers"]["rika"]["args"] == ["-m", "rika.mcp_server"]


def test_subprocess_mcp_malformed_config_or_timestamp_returns_is_error_and_stays_alive(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "bad_cfg_repo"
    _setup_mcp_test_repo(repo)
    (repo / ".rika" / "config.toml").write_text('agents = "bad"\n', encoding="utf-8")

    async def _exercise_bad_config() -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rika.mcp_server",
            "--repo",
            str(repo),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
        )
        init_resp = await _read_json_line(proc)
        assert init_resp["id"] == 1

        await _send_json_line(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "rika_status"},
            },
        )
        err_resp = await _read_json_line(proc)
        assert err_resp["id"] == 2
        assert err_resp["result"]["isError"] is True
        assert "structuredContent" not in err_resp["result"]
        assert "[agents]" in err_resp["result"]["content"][0]["text"]

        await _send_json_line(proc, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        ping_resp = await _read_json_line(proc)
        assert ping_resp == {"jsonrpc": "2.0", "id": 3, "result": {}}

        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0
        assert await proc.stderr.read() == b""

    asyncio.run(_exercise_bad_config())

    # Malformed cooldown_until timestamp in state.sqlite (plain ValueError) also returns isError=True.
    bad_ts_repo = tmp_path / "bad_ts_repo"
    _setup_mcp_test_repo(bad_ts_repo)
    db = Database(bad_ts_repo / ".rika" / "state.sqlite")
    db.set_agent_health(
        "codex",
        "RATE_LIMITED",
        cooldown_until="not-a-timestamp",
        last_error="429",
    )
    server = McpStdioServer(pinned_repo=bad_ts_repo, nested=False)
    status_raw = server.handle_line(
        b'{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"rika_status"}}\n'
    )
    assert status_raw is not None
    status_resp = json.loads(status_raw.decode("utf-8"))
    assert status_resp["id"] == 10
    assert status_resp["result"]["isError"] is True
    assert "structuredContent" not in status_resp["result"]

    ping_raw = server.handle_line(b'{"jsonrpc":"2.0","id":11,"method":"ping"}\n')
    assert ping_raw is not None
    assert json.loads(ping_raw.decode("utf-8")) == {"jsonrpc": "2.0", "id": 11, "result": {}}


def test_mcp_domain_branding_and_agent_model_effort_fields(tmp_path: Path) -> None:
    repo = tmp_path / "domain_repo"
    _setup_mcp_test_repo(repo)

    from rika.config import load_config, save_config

    rika_dir = repo / ".rika"
    cfg = load_config(rika_dir)
    cfg = cfg.model_copy(
        update={
            "agents": {
                **cfg.agents,
                "agy": cfg.agents["agy"].model_copy(
                    update={"model": "gemini-4-carbon-low", "effort": "low"}
                ),
            }
        }
    )
    save_config(rika_dir, cfg)

    db = Database(repo / ".rika" / "state.sqlite")
    db.set_agent_health(
        "agy",
        "READY",
        reported_model="gemini-4-carbon-high",
        configured_model="gemini-4-carbon-low",
        configured_effort="low",
    )

    server = McpStdioServer(pinned_repo=repo, nested=False)
    init_raw = server.handle_line(
        b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
    )
    assert init_raw is not None
    init_resp = json.loads(init_raw.decode("utf-8"))
    instructions = init_resp["result"]["instructions"]
    assert "Rika orchestration domain inspector" in instructions
    assert "domain content" in instructions
    assert "room" not in instructions.lower()

    list_raw = server.handle_line(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
    assert list_raw is not None
    tools = json.loads(list_raw.decode("utf-8"))["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "rika_status",
        "rika_hot_context",
        "rika_get_delta",
        "rika_get_artifact",
        "rika_get_worktree_diff",
    ]
    for tool in tools:
        assert "room" not in tool["description"].lower(), tool["name"]
        assert "domain data" in tool["description"], tool["name"]
    tools_by_name = {t["name"]: t for t in tools}
    assert "Rika domain status" in tools_by_name["rika_status"]["description"]
    assert "Rika domain status" in tools_by_name["rika_hot_context"]["description"]

    for req_id, tool_name in ((3, "rika_status"), (4, "rika_hot_context")):
        call_raw = server.handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name},
                }
            ).encode("utf-8")
            + b"\n"
        )
        assert call_raw is not None
        payload = json.loads(call_raw.decode("utf-8"))["result"]["structuredContent"]
        assert "room" in payload
        agents = {a["name"]: a for a in payload["agents"]}
        agy = agents["agy"]
        assert agy["configured_model"] == "gemini-4-carbon-low"
        assert agy["configured_effort"] == "low"
        assert agy["reported_model"] == "gemini-4-carbon-high"
        assert agy["configurable"] is True
        assert agy["effort_options"] == ["none", "low", "medium", "high", "xhigh", "max"]
        codex = agents["codex"]
        assert codex["configured_model"] is None
        assert codex["configured_effort"] is None
        assert codex["reported_model"] is None
        assert codex["configurable"] is True
        assert "minimal" in codex["effort_options"]

