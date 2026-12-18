"""Verified CLI adapter for `codex` (OpenAI Codex CLI)."""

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
    _validate_discovered_model_id,
)
from rika.blackboard import redact_secrets
from rika.config import get_supported_efforts
from rika.proc import RunOutput


class _CodexTurnParser:
    def __init__(self, raw_out_path: Path) -> None:
        self.raw_out_path = raw_out_path
        self.raw_out_path.unlink(missing_ok=True)
        self.thread_id: str | None = None
        self.agent_messages: list[str] = []
        self.errors: list[str] = []
        self.has_error = False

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
        stripped = line.strip()
        if not stripped:
            return []
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return [("stdout", line, None, None, None)]

        if not isinstance(obj, dict):
            return [("stdout", line, None, None, None)]

        ev_type = obj.get("type")
        if ev_type == "thread.started":
            tid = obj.get("thread_id")
            if isinstance(tid, str) and tid:
                self.thread_id = tid
            return [
                (
                    "status",
                    f"thread.started thread_id={self.thread_id or ''}".strip(),
                    "thinking",
                    "Turn started",
                    None,
                )
            ]

        if ev_type == "turn.started":
            return [("status", "turn.started", "thinking", "Turn started", None)]

        if ev_type in ("item.started", "item.completed"):
            item = obj.get("item")
            if isinstance(item, dict):
                itype = str(item.get("type") or "item")
                if itype == "agent_message":
                    msg_act: ActivityState = (
                        "coding" if mode == "WORKTREE_WRITE" else "thinking"
                    )
                    if ev_type == "item.completed" and isinstance(item.get("text"), str):
                        text = item["text"]
                        self.agent_messages.append(text)
                        return [("stdout", text, msg_act, "Drafting output", None)]
                    return [
                        ("status", f"{ev_type} {itype}", msg_act, "Drafting output", None)
                    ]
                if itype == "command_execution":
                    cmd_act: ActivityState = (
                        "reading" if mode == "READ_ONLY" else "testing"
                    )
                    return [
                        (
                            "tool",
                            f"{ev_type} {itype}",
                            cmd_act,
                            "command_execution",
                            "exec",
                        )
                    ]
                if itype == "file_change":
                    file_act: ActivityState = (
                        "coding" if mode == "WORKTREE_WRITE" else "reading"
                    )
                    return [
                        (
                            "tool",
                            f"{ev_type} {itype}",
                            file_act,
                            "file_change",
                            "edit" if mode == "WORKTREE_WRITE" else "read",
                        )
                    ]
                kind: Literal["tool", "status"] = (
                    "tool"
                    if any(tok in itype for tok in ("command", "tool", "file", "mcp"))
                    else "status"
                )
                return [(kind, f"{ev_type} {itype}", "reading", itype, itype)]
            return [("status", stripped, None, None, None)]

        if ev_type == "turn.completed":
            return [("status", "turn.completed", "done", "Turn completed", None)]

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
            return [("stderr", msg_str, "error", msg_str, None)]

        return [("status", stripped, None, None, None)]

    def on_stdout_line(
        self, line: str
    ) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str]]:
        return [
            (kind, text)
            for kind, text, _, _, _ in self.on_stdout_events(line, mode="READ_ONLY")
        ]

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
        extra_flags: list[str] = []
        if self.profile.model:
            extra_flags.extend(["-m", self.profile.model])
        if self.profile.effort:
            extra_flags.extend(
                ["--config", f'model_reasoning_effort="{self.profile.effort}"']
            )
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
                *extra_flags,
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
            *extra_flags,
            "-",
        ]

    async def _probe_codex_default_model(
        self, prefix: list[str]
    ) -> tuple[bool, str | None, str]:
        try:
            out = await self._run_probe([*prefix, "doctor", "--json"])
        except OSError as exc:
            return (False, None, redact_secrets(str(exc))[:200])

        if out.timed_out or out.exit_code != 0:
            detail_src = out.stderr.strip() or out.stdout.strip() or (
                "doctor probe timed out"
                if out.timed_out
                else f"doctor probe failed (exit={out.exit_code})"
            )
            return (False, None, redact_secrets(detail_src)[:200])

        try:
            data = json.loads(out.stdout)
        except json.JSONDecodeError as exc:
            return (False, None, redact_secrets(f"invalid doctor JSON: {exc}")[:200])

        if not isinstance(data, dict):
            return (False, None, "invalid doctor JSON payload")

        checks = data.get("checks")
        config_load = checks.get("config.load") if isinstance(checks, dict) else None
        details = config_load.get("details") if isinstance(config_load, dict) else None
        raw_model = details.get("model") if isinstance(details, dict) else None
        model_id = _validate_discovered_model_id(raw_model)
        return (True, model_id, "")

    async def detect_default_model(self, prefix: list[str]) -> str | None:
        _, model_id, _ = await self._probe_codex_default_model(prefix)
        return model_id

    async def _discover_models_with_prefix(
        self, prefix: list[str]
    ) -> AgentDiscoveryResult:
        available, default_model, detail = await self._probe_codex_default_model(prefix)
        supported_efforts = list(get_supported_efforts("codex"))
        models = (
            [
                ModelOption(
                    id=default_model,
                    label=f"{default_model} (CLI default)",
                    supported_efforts=supported_efforts,
                )
            ]
            if default_model
            else []
        )
        return AgentDiscoveryResult(
            agent_name=self.agent_name,
            adapter=self.profile.adapter,
            available=available,
            default_model=default_model,
            models=models,
            detail=detail,
        )

    def new_turn_parser(self, staging_dir: Path) -> TurnOutputParser:
        return _CodexTurnParser(staging_dir / f"{self.agent_name}_raw.md")
