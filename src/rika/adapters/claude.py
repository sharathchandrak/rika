"""Verified CLI adapter for `claude` (Claude Code CLI)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from rika.adapters.base import (
    ActivityState,
    AgentDiscoveryResult,
    CliAdapterBase,
    ModelOption,
    ParsedTurnOutcome,
    TurnOutputParser,
)
from rika.blackboard import redact_secrets
from rika.config import get_supported_efforts
from rika.proc import RunOutput


class _ClaudeTurnParser:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.is_error = False
        self.result_text: str | None = None
        self.assistant_chunks: list[str] = []

    def on_stdout_events(
        self,
        line: str,
        *,
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
    ) -> list[
        tuple[
            Literal["stdout", "stderr", "status", "tool"],
            str,
            ActivityState | None,
            str | None,
            str | None,
        ]
    ]:
        del mode
        stripped = line.strip()
        if not stripped:
            return []
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return [("stdout", line, None, None, None)]

        if not isinstance(obj, dict):
            return [("stdout", line, None, None, None)]

        sid = obj.get("session_id")
        if isinstance(sid, str) and sid:
            self.session_id = sid

        ev_type = obj.get("type")
        if ev_type == "result":
            self.is_error = bool(obj.get("is_error", False))
            res_act: ActivityState = "error" if self.is_error else "done"
            res_val = obj.get("result")
            if res_val is not None:
                res_str = res_val if isinstance(res_val, str) else json.dumps(res_val)
                self.result_text = res_str
                kind: Literal["stderr", "stdout"] = (
                    "stderr" if self.is_error else "stdout"
                )
                detail = res_str if self.is_error else "Turn completed"
                return [(kind, res_str, res_act, detail, None)]
            status_text = f"result is_error={self.is_error}"
            detail = status_text if self.is_error else "Turn completed"
            return [("status", status_text, res_act, detail, None)]

        if ev_type == "assistant":
            msg = obj.get("message")
            if isinstance(msg, str) and msg:
                self.assistant_chunks.append(msg)
                return [("stdout", msg, "thinking", "Drafting output", None)]
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, list):
                    texts = [
                        block.get("text", "")
                        for block in content
                        if isinstance(block, dict) and isinstance(block.get("text"), str)
                    ]
                    joined = "".join(texts)
                    if joined:
                        self.assistant_chunks.append(joined)
                        return [("stdout", joined, "thinking", "Drafting output", None)]
            return [("status", stripped, "thinking", "assistant", None)]

        return [("status", stripped, None, None, None)]

    def on_stdout_line(
        self, line: str
    ) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str]]:
        return [
            (kind, text)
            for kind, text, _, _, _ in self.on_stdout_events(line, mode="READ_ONLY")
        ]

    def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
        if self.result_text is None:
            raw_stdout = output.stdout.strip()
            parsed_whole = False
            if raw_stdout:
                try:
                    obj = json.loads(raw_stdout)
                except json.JSONDecodeError:
                    obj = None
                if isinstance(obj, dict) and (
                    "result" in obj or "is_error" in obj or "session_id" in obj
                ):
                    parsed_whole = True
                    sid = obj.get("session_id")
                    if isinstance(sid, str) and sid:
                        self.session_id = sid
                    self.is_error = bool(obj.get("is_error", False))
                    res_val = obj.get("result")
                    self.result_text = (
                        ""
                        if res_val is None
                        else (res_val if isinstance(res_val, str) else json.dumps(res_val))
                    )
            if not parsed_whole:
                self.result_text = (
                    "".join(self.assistant_chunks) if self.assistant_chunks else raw_stdout
                )

        text = self.result_text or ""
        return ParsedTurnOutcome(
            cli_session_id=self.session_id,
            is_error=self.is_error,
            response_text=text,
            error_detail=text if self.is_error else "",
        )


class ClaudeAdapter(CliAdapterBase):
    """Adapter for `claude` using `--output-format json` and strict tool controls."""

    def auth_check_argv(self) -> list[str]:
        return ["auth", "status"]

    def parse_auth_status(self, output: RunOutput) -> tuple[bool | None, str]:
        if output.timed_out:
            return (None, "auth status timed out")
        try:
            data = json.loads(output.stdout)
        except json.JSONDecodeError:
            combined = "\n".join(
                part for part in (output.stdout.strip(), output.stderr.strip()) if part
            )
            if output.exit_code == 0 and "not logged in" not in combined.lower():
                return (True, redact_secrets(combined or "authenticated"))
            return (False, redact_secrets(combined or f"exit={output.exit_code}"))

        if isinstance(data, dict) and "loggedIn" in data:
            logged_in = bool(data["loggedIn"])
            method = data.get("authMethod", "unknown")
            return (logged_in, f"loggedIn={logged_in} authMethod={method}")

        return (output.exit_code == 0, redact_secrets(output.stdout.strip()))

    def build_turn_argv(
        self,
        prefix: list[str],
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
        cwd: Path,
        staging_dir: Path,
        session_id: str | None,
        timeout_sec: int,
    ) -> list[str]:
        del cwd, staging_dir, timeout_sec
        argv = [*prefix, "-p", "--output-format", "json"]
        if mode == "READ_ONLY":
            argv.extend(
                [
                    "--permission-mode",
                    "dontAsk",
                    "--tools",
                    "Read,Glob,Grep",
                    "--disable-slash-commands",
                    "--strict-mcp-config",
                ]
            )
        else:
            argv.extend(
                [
                    "--permission-mode",
                    "acceptEdits",
                    "--allowedTools",
                    "Bash,Edit,Write,Read,Glob,Grep",
                    "--disable-slash-commands",
                    "--strict-mcp-config",
                ]
            )
        if session_id:
            argv.extend(["-r", session_id])
        if self.profile.model:
            argv.extend(["--model", self.profile.model])
        if self.profile.effort:
            argv.extend(["--effort", self.profile.effort])
        return argv

    async def _discover_models_with_prefix(
        self, prefix: list[str]
    ) -> AgentDiscoveryResult:
        del prefix
        supported_efforts = list(get_supported_efforts("claude"))
        return AgentDiscoveryResult(
            agent_name=self.agent_name,
            adapter=self.profile.adapter,
            available=True,
            models=[
                ModelOption(
                    id="sonnet",
                    label="sonnet (Claude alias)",
                    supported_efforts=list(supported_efforts),
                ),
                ModelOption(
                    id="opus",
                    label="opus (Claude alias)",
                    supported_efforts=list(supported_efforts),
                ),
                ModelOption(
                    id="fable",
                    label="fable (Claude alias)",
                    supported_efforts=list(supported_efforts),
                ),
            ],
        )

    def new_turn_parser(self, staging_dir: Path) -> TurnOutputParser:
        del staging_dir
        return _ClaudeTurnParser()
