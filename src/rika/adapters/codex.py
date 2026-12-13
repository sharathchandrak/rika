"""Verified CLI adapter for `codex` (OpenAI Codex CLI)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from rika.adapters.base import CliAdapterBase, ParsedTurnOutcome, TurnOutputParser
from rika.blackboard import redact_secrets
from rika.proc import RunOutput


class _CodexTurnParser:
    def __init__(self, raw_out_path: Path) -> None:
        self.raw_out_path = raw_out_path
        self.raw_out_path.unlink(missing_ok=True)
        self.thread_id: str | None = None
        self.agent_messages: list[str] = []
        self.errors: list[str] = []
        self.has_error = False

    def on_stdout_line(
        self, line: str
    ) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str]]:
        stripped = line.strip()
        if not stripped:
            return []
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return [("stdout", line)]

        if not isinstance(obj, dict):
            return [("stdout", line)]

        ev_type = obj.get("type")
        if ev_type == "thread.started":
            tid = obj.get("thread_id")
            if isinstance(tid, str) and tid:
                self.thread_id = tid
            return [("status", f"thread.started thread_id={self.thread_id or ''}".strip())]

        if ev_type == "item.completed":
            item = obj.get("item")
            if isinstance(item, dict):
                itype = str(item.get("type") or "item")
                if itype == "agent_message" and isinstance(item.get("text"), str):
                    text = item["text"]
                    self.agent_messages.append(text)
                    return [("stdout", text)]
                kind: Literal["tool", "status"] = (
                    "tool"
                    if any(tok in itype for tok in ("command", "tool", "file", "mcp"))
                    else "status"
                )
                return [(kind, f"item.completed {itype}")]
            return [("status", stripped)]

        if ev_type == "turn.completed":
            return [("status", "turn.completed")]

        if ev_type in ("error", "turn.failed"):
            self.has_error = True
            err = obj.get("error")
            err_msg = (
                err.get("message")
                if isinstance(err, dict)
                else (obj.get("message") or err or stripped)
            )
            msg_str = str(err_msg)
            self.errors.append(msg_str)
            return [("stderr", msg_str)]

        return [("status", stripped)]

    def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
        raw_text = ""
        try:
            if (
                not output.timed_out
                and output.exit_code == 0
                and not self.has_error
                and self.raw_out_path.is_file()
            ):
                raw_text = self.raw_out_path.read_text(encoding="utf-8", errors="replace")
        finally:
            self.raw_out_path.unlink(missing_ok=True)

        response_text = raw_text if raw_text.strip() else "\n".join(self.agent_messages)
        return ParsedTurnOutcome(
            cli_session_id=self.thread_id,
            is_error=self.has_error,
            response_text=response_text,
            error_detail="\n".join(self.errors),
        )


class CodexAdapter(CliAdapterBase):
    """Adapter for `codex` using JSONL output and out-of-tree `-o` raw staging."""

    def auth_check_argv(self) -> list[str]:
        return ["login", "status"]

    def parse_auth_status(self, output: RunOutput) -> tuple[bool | None, str]:
        if output.timed_out:
            return (None, "login status timed out")
        combined = "\n".join(
            part for part in (output.stdout.strip(), output.stderr.strip()) if part
        )
        lower = combined.lower()
        if (
            output.exit_code == 0
            and "not logged in" not in lower
            and "unauthorized" not in lower
            and "authentication" not in lower
        ):
            return (True, redact_secrets(output.stdout.strip() or "Logged in"))
        return (False, redact_secrets(combined or f"exit={output.exit_code}"))

    def build_turn_argv(
        self,
        prefix: list[str],
        mode: Literal["READ_ONLY", "WORKTREE_WRITE"],
        cwd: Path,
        staging_dir: Path,
        session_id: str | None,
        timeout_sec: int,
    ) -> list[str]:
        del timeout_sec
        raw_out = staging_dir / f"{self.agent_name}_raw.md"
        sandbox_mode = "read-only" if mode == "READ_ONLY" else "workspace-write"
        if session_id:
            return [
                *prefix,
                "exec",
                "resume",
                session_id,
                "--config",
                'approval_policy="never"',
                "--config",
                f'sandbox_mode="{sandbox_mode}"',
                "--skip-git-repo-check",
                "--json",
                "-o",
                str(raw_out),
                "-",
            ]
        return [
            *prefix,
            "-a",
            "never",
            "exec",
            "-s",
            sandbox_mode,
            "--config",
            'approval_policy="never"',
            "--config",
            f'sandbox_mode="{sandbox_mode}"',
            "-C",
            str(cwd),
            "--color",
            "never",
            "--skip-git-repo-check",
            "--json",
            "-o",
            str(raw_out),
            "-",
        ]

    def new_turn_parser(self, staging_dir: Path) -> TurnOutputParser:
        return _CodexTurnParser(staging_dir / f"{self.agent_name}_raw.md")
