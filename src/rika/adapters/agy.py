"""Verified CLI adapter for `agy` (Antigravity CLI)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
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
from rika.config import extract_agy_model_effort_suffix
from rika.proc import RunOutput

_AGY_EFFORT_ORDER: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")
_AGY_READ_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "view_file",
        "list_dir",
        "grep_search",
        "find_by_name",
        "read_url_content",
    }
)
_AGY_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "write_to_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
_AGY_EXEC_TOOLS: frozenset[str] = frozenset(
    {"run_command", "command_status", "send_command_input"}
)
_BENIGN_DISCOVERY_STDERR_RE = re.compile(
    r"^fetching available models(?:\.{1,3}|…)?$", re.IGNORECASE
)
_PRINT_TIMEOUT_RE = re.compile(
    r'(?i)"reason"\s*:\s*"print_timeout"|print timeout after\b'
)


@dataclass(slots=True)
class _AgyFamilyEntry:
    label: str
    tiers: set[str]


def _filter_agy_discovery_stderr(stderr: str) -> str:
    """Strip benign progress lines across CR/LF boundaries, then redact and bound."""
    kept: list[str] = []
    for raw_line in re.split(r"[\r\n]+", stderr):
        stripped = raw_line.strip()
        if not stripped or _BENIGN_DISCOVERY_STDERR_RE.match(stripped):
            continue
        kept.append(stripped)
    if not kept:
        return ""
    return redact_secrets("\n".join(kept))[:200]


def _parse_agy_model_rows(stdout: str) -> list[ModelOption]:
    """Parse `agy models` stdout, collapsing suffixed effort variants into families."""
    families_by_id: dict[str, _AgyFamilyEntry] = {}
    for line in stdout.splitlines():
        if not line.strip() or "\t" not in line:
            continue
        raw_id, _, raw_label = line.partition("\t")
        model_id = _validate_discovered_model_id(raw_id)
        if model_id is None:
            continue

        stripped_label = raw_label.strip()
        target_id = model_id
        collapsed_tier: str | None = None
        candidate_label = stripped_label

        suffix = extract_agy_model_effort_suffix(model_id)
        if suffix is not None:
            raw_base_id, tier = suffix
            tier_tag = f"({tier})"
            if stripped_label.lower().endswith(tier_tag):
                base_id = _validate_discovered_model_id(raw_base_id)
                if base_id is not None:
                    target_id = base_id
                    collapsed_tier = tier
                    candidate_label = stripped_label[: -len(tier_tag)].strip()

        entry = families_by_id.get(target_id)
        if entry is None:
            label = redact_secrets(candidate_label)[:200] or target_id
            tiers = {collapsed_tier} if collapsed_tier is not None else set()
            families_by_id[target_id] = _AgyFamilyEntry(label=label, tiers=tiers)
        elif collapsed_tier is not None:
            entry.tiers.add(collapsed_tier)

    models: list[ModelOption] = []
    for model_id, entry in families_by_id.items():
        if entry.tiers:
            supported_efforts: list[str] | None = [
                tier for tier in _AGY_EFFORT_ORDER if tier in entry.tiers
            ]
        elif "orchestrator" in model_id.lower() or "orchestrator" in entry.label.lower():
            supported_efforts = []
        else:
            supported_efforts = None
        models.append(
            ModelOption(
                id=model_id,
                label=entry.label,
                supported_efforts=supported_efforts,
            )
        )
    return models


class _AgyTurnParser:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.deltas: list[str] = []
        self.result_status: str | None = None
        self.result_response: str | None = None
        self.result_error: str | None = None
        self.finished_reason: str | None = None
        self.reported_model: str | None = None
        self._saw_structured_event: bool = False

    def on_stdout_stream_events(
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
            bool,
        ]
    ]:
        stripped = line.strip()
        if not stripped:
            return []
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return [("stdout", line, None, None, None, False)]

        if not isinstance(obj, dict):
            return [("stdout", line, None, None, None, False)]

        self._saw_structured_event = True

        ev = obj.get("event")
        if ev == "init":
            conv_id = obj.get("conversation_id")
            if isinstance(conv_id, str) and conv_id:
                self.session_id = conv_id
            init_obj = obj.get("init")
            if isinstance(init_obj, dict):
                raw_model = init_obj.get("model")
                if isinstance(raw_model, str) and raw_model.strip():
                    self.reported_model = raw_model.strip()
            return [
                (
                    "status",
                    f"init conversation_id={self.session_id or ''}".strip(),
                    "thinking",
                    "Session initialized",
                    "init",
                    False,
                )
            ]

        if ev == "step_update":
            su = obj.get("step_update")
            if isinstance(su, dict):
                step_type = str(su.get("step_type") or "step")
                delta = su.get("text_delta")
                if isinstance(delta, str) and delta:
                    self.deltas.append(delta)
                    resp_act: ActivityState = (
                        "coding" if mode == "WORKTREE_WRITE" else "thinking"
                    )
                    return [("stdout", delta, resp_act, "Drafting output", None, True)]

                state = str(su.get("state") or "")
                if step_type == "tool" or "tool" in step_type.lower():
                    raw_tool = su.get("tool_name")
                    if not isinstance(raw_tool, str) or not raw_tool.strip():
                        tool_info = su.get("tool_info")
                        raw_tool = (
                            tool_info.get("name")
                            if isinstance(tool_info, dict)
                            else None
                        )
                    tool_name = raw_tool.strip() if isinstance(raw_tool, str) else ""
                    if tool_name in _AGY_READ_TOOLS:
                        tool_act: ActivityState = "reading"
                        tool_detail = tool_name
                        sub_act: str | None = tool_name
                    elif tool_name in _AGY_WRITE_TOOLS:
                        tool_act = "coding"
                        tool_detail = tool_name
                        sub_act = "edit"
                    elif tool_name in _AGY_EXEC_TOOLS:
                        tool_act = "testing"
                        tool_detail = tool_name
                        sub_act = "cmd"
                    else:
                        tool_act = "thinking"
                        tool_detail = tool_name or step_type
                        sub_act = tool_name or None
                    text = (
                        f"{step_type} {tool_name} {state}".strip()
                        if tool_name
                        else f"{step_type} {state}".strip()
                    )
                    return [("tool", text, tool_act, tool_detail, sub_act, False)]

                step_text = f"{step_type} {state}".strip()
                if step_type == "user_input":
                    step_detail = "Processing prompt"
                elif step_type == "thought":
                    step_detail = "Reasoning..."
                else:
                    step_detail = step_text
                step_act: ActivityState = (
                    "coding"
                    if step_type == "agent_response" and mode == "WORKTREE_WRITE"
                    else "thinking"
                )
                return [("status", step_text, step_act, step_detail, None, False)]
            return [("status", stripped, None, None, None, False)]

        if ev == "result":
            res = obj.get("result")
            if isinstance(res, dict):
                conv_id = res.get("conversation_id")
                if isinstance(conv_id, str) and conv_id:
                    self.session_id = conv_id
                status = res.get("status")
                if isinstance(status, str):
                    self.result_status = status
                resp = res.get("response")
                if isinstance(resp, str):
                    self.result_response = resp
                err = res.get("error")
                if isinstance(err, str) and err:
                    self.result_error = err
                fr = res.get("finished_reason")
                if isinstance(fr, str) and fr.strip():
                    self.finished_reason = fr.strip().lower()
                is_print_timeout = self.finished_reason == "print_timeout"
                is_ok = (
                    isinstance(status, str)
                    and status.upper() == "SUCCESS"
                    and not self.result_error
                    and not is_print_timeout
                )
                res_act: ActivityState = "done" if is_ok else "error"
                if is_print_timeout:
                    res_detail = self.result_error or "agy print_timeout exceeded"
                elif is_ok:
                    res_detail = "Turn completed"
                else:
                    res_detail = self.result_error or f"result status={status or 'UNKNOWN'}"
                return [
                    (
                        "status",
                        f"result status={status or 'UNKNOWN'}",
                        res_act,
                        res_detail,
                        None,
                        False,
                    )
                ]
            return [("status", stripped, None, None, None, False)]

        return [("status", stripped, None, None, None, False)]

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
        return [
            (kind, text, activity, detail, sub_activity)
            for kind, text, activity, detail, sub_activity, _ in self.on_stdout_stream_events(
                line, mode=mode
            )
        ]

    def on_stdout_line(
        self, line: str
    ) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str]]:
        return [
            (kind, text)
            for kind, text, _, _, _ in self.on_stdout_events(line, mode="READ_ONLY")
        ]

    def finalize(self, output: RunOutput) -> ParsedTurnOutcome:
        is_error = (
            self.result_status is not None and self.result_status.upper() != "SUCCESS"
        ) or bool(self.result_error)
        response_text = (
            self.result_response
            if self.result_response is not None
            else "".join(self.deltas)
        )
        if (
            not self._saw_structured_event
            and self.result_response is None
            and not self.deltas
            and not is_error
            and output.exit_code == 0
        ):
            response_text = output.stdout.strip()
        error_detail = self.result_error or ""
        timed_out = self.finished_reason == "print_timeout"
        if (
            not timed_out
            and (self.result_response is None or not self.result_response.strip())
            and (self.result_status is None or self.result_status.upper() == "SUCCESS")
            and _PRINT_TIMEOUT_RE.search(output.stderr) is not None
        ):
            timed_out = True
        if timed_out:
            is_error = True
            error_detail = error_detail or "agy print_timeout exceeded"
        elif not response_text.strip() and "no output produced" in output.stderr.lower():
            is_error = True
            error_detail = error_detail or output.stderr.strip()
        return ParsedTurnOutcome(
            cli_session_id=self.session_id,
            is_error=is_error,
            response_text=response_text,
            error_detail=error_detail,
            reported_model=self.reported_model,
            timed_out=timed_out,
        )


class AgyAdapter(CliAdapterBase):
    """Adapter for `agy` using stream-json stdin/stdout and `--mode plan`."""

    def auth_check_argv(self) -> list[str]:
        return ["usage", "--json"]

    def parse_auth_status(self, output: RunOutput) -> tuple[bool | None, str]:
        if output.timed_out:
            return (None, "usage check timed out")
        try:
            data = json.loads(output.stdout)
        except json.JSONDecodeError:
            combined = (output.stderr or output.stdout).strip()
            if output.exit_code == 0:
                return (True, redact_secrets(combined or "usage OK"))
            return (False, redact_secrets(combined or f"exit={output.exit_code}"))

        if isinstance(data, dict):
            status = str(data.get("status") or "").upper()
            if status == "SUCCESS":
                cmd = data.get("command")
                cmd_data = cmd.get("data") if isinstance(cmd, dict) else None
                raw_groups = cmd_data.get("groups") if isinstance(cmd_data, dict) else None
                groups = raw_groups if isinstance(raw_groups, list) else []
                return (True, f"usage status=SUCCESS ({len(groups)} groups)")
            err = data.get("error") or output.stderr or output.stdout
            return (False, redact_secrets(str(err).strip() or f"status={status}"))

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
        del cwd, staging_dir
        mode_flags = (
            ["--mode", "plan", "--sandbox"]
            if mode == "READ_ONLY"
            else ["--mode", "accept-edits", "--sandbox"]
        )
        argv = [
            *prefix,
            "--print=",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            *mode_flags,
            "--print-timeout",
            f"{max(1, int(timeout_sec))}s",
        ]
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
        try:
            out = await self._run_probe([*prefix, "models"])
        except OSError as exc:
            return AgentDiscoveryResult(
                agent_name=self.agent_name,
                adapter=self.profile.adapter,
                available=False,
                detail=redact_secrets(str(exc))[:200],
            )

        if out.timed_out or out.exit_code != 0:
            detail_src = out.stderr.strip() or out.stdout.strip() or (
                "models probe timed out"
                if out.timed_out
                else f"models probe failed (exit={out.exit_code})"
            )
            return AgentDiscoveryResult(
                agent_name=self.agent_name,
                adapter=self.profile.adapter,
                available=False,
                detail=redact_secrets(detail_src)[:200],
            )

        models = _parse_agy_model_rows(out.stdout)
        detail = _filter_agy_discovery_stderr(out.stderr)
        return AgentDiscoveryResult(
            agent_name=self.agent_name,
            adapter=self.profile.adapter,
            available=True,
            models=models,
            detail=detail,
        )

    def format_stdin(self, prompt: str) -> str:
        payload = {"event": "user", "message": {"role": "user", "content": prompt}}
        return json.dumps(payload, ensure_ascii=False) + "\n"

    def new_turn_parser(self, staging_dir: Path) -> TurnOutputParser:
        del staging_dir
        return _AgyTurnParser()
