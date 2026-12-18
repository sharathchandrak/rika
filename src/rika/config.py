"""Configuration models, TOML persistence, and CLI binary discovery for Rika."""

from __future__ import annotations

import os
import platform
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rika.fs_safety import assert_contained_dir, assert_contained_file, atomic_write_text

AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MODEL_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")
MAX_CONCURRENT_PER_CLI_CAP = 4
MAX_TOTAL_WORKERS_CAP = 6
SUPPORTED_EFFORTS_BY_ADAPTER: dict[str, tuple[str, ...]] = {
    "agy": ("none", "low", "medium", "high", "xhigh", "max"),
    "codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
    "claude": ("low", "medium", "high", "xhigh", "max"),
}
_AGY_SUFFIX_RE = re.compile(r"^(.+)-(none|low|medium|high|xhigh|max)$", re.IGNORECASE)


def get_supported_efforts(adapter: str) -> tuple[str, ...]:
    """Return supported reasoning-effort levels for the given adapter name."""
    return SUPPORTED_EFFORTS_BY_ADAPTER.get(adapter.strip().lower(), ())


def extract_agy_model_effort_suffix(model: str) -> tuple[str, str] | None:
    """Extract `(base_id, tier)` when `model` ends with an `agy` effort suffix."""
    stripped = model.strip()
    match = _AGY_SUFFIX_RE.match(stripped)
    if match is None:
        return None
    base_id = match.group(1)
    if not base_id.strip("-"):
        return None
    return (base_id, match.group(2).lower())


_CODEX_EXT_RE = re.compile(r"^openai\.chatgpt-(\d+(?:\.\d+)*)(?:-|$)")
_SHIM_VAR_PAT = r"(?:%~?dp0%?|\$\{?(?:basedir|psscriptroot)\}?)"
_SHIM_JS_RE = re.compile(
    rf'(?i)(?:"([^"]*{_SHIM_VAR_PAT}[^"]*\.(?:[cm]?js))"|([^\s"\']*{_SHIM_VAR_PAT}[^\s"\']*\.(?:[cm]?js)))'
)
_SHIM_PREFIX_RE = re.compile(rf"(?i){_SHIM_VAR_PAT}[\\/]*")


def _validate_agent_identifier(name: Any, *, context: str) -> str:
    if (
        not isinstance(name, str)
        or AGENT_NAME_RE.fullmatch(name) is None
        or name.lower() == "rika"
    ):
        raise ValueError(
            f"Invalid agent name '{name}' in {context}: "
            "must match ^[A-Za-z0-9_-]+$ and not equal 'rika'."
        )
    return name


class RoomConfig(BaseModel):
    """Room execution, quorum, timeout, and session-cache settings."""

    min_quorum: int = Field(default=2, ge=1)
    round_timeout_sec: int = Field(default=300, ge=1)
    straggler_grace_sec: int = Field(default=45, ge=0)
    default_cooldown_sec: int = Field(default=300, ge=0)
    session_cache_ttl_sec: int = Field(default=270, ge=0)
    max_session_turns: int = Field(default=6, ge=1)
    smoke_timeout_sec: int = Field(default=90, ge=1)


class BudgetConfig(BaseModel):
    """Deterministic character budgets for hot blackboard sections."""

    brief_max_chars: int = Field(default=2000, ge=1)
    decisions_max_chars: int = Field(default=4000, ge=1)
    manifest_max_chars: int = Field(default=1200, ge=1)
    delta_per_agent_max_chars: int = Field(default=1200, ge=1)
    swarm_board_max_chars: int = Field(default=6000, ge=1)
    swarm_diff_max_chars: int = Field(default=16000, ge=1)
    swarm_tier1_max_chars: int = Field(default=2000, ge=1)
    swarm_feedback_max_chars: int = Field(default=1500, ge=1)
    memory_max_chars: int = Field(default=3500, ge=1)
    handoff_total_max_chars: int = Field(default=3000, ge=1)


class MemoryConfig(BaseModel):
    """Scoped empirical domain memory configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


class SwarmConfig(BaseModel):
    """Autonomous multi-CLI swarm orchestration and safety-bound settings."""

    orchestrator_agent: str = "agy"
    verifier_agent: str = "codex"
    orchestrator_failover: bool = True
    max_concurrent_per_cli: int = Field(default=1, ge=1)
    max_total_workers: int = Field(default=3, ge=1)
    max_total_tasks: int = Field(default=24, ge=1)
    max_retries_per_task: int = Field(default=2, ge=0)
    max_rate_limit_retries_per_task: int = Field(default=6, ge=0)
    max_cooldown_wait_sec: int = Field(default=120, ge=0)
    max_cycles: int = Field(default=12, ge=1)
    max_total_llm_turns: int = Field(default=60, ge=1)
    max_wall_time_sec: int = Field(default=3600, ge=1)
    no_progress_cycle_limit: int = Field(default=2, ge=1)
    task_timeout_sec: int = Field(default=300, ge=1)
    verify_timeout_sec: int = Field(default=180, ge=1)

    @field_validator("orchestrator_agent", "verifier_agent")
    @classmethod
    def _validate_role_agent(cls, value: str) -> str:
        return _validate_agent_identifier(value, context="[swarm]")


class BakeoffConfig(BaseModel):
    """Parallel git-worktree bake-off configuration."""

    worktree_root: str = ""
    bootstrap_cmd: list[str] = Field(default_factory=list)
    lint_cmd: list[str] = Field(default_factory=list)
    test_cmd: list[str] = Field(default_factory=list)
    test_parallel: bool = False
    command_timeout_sec: int = Field(default=300, ge=1)


class UiConfig(BaseModel):
    """Localhost-only web UI binding configuration."""

    host: str = "127.0.0.1"
    port: int = Field(default=0, ge=0, le=65535)

    @field_validator("host")
    @classmethod
    def _validate_loopback_host(cls, value: str) -> str:
        if value != "127.0.0.1":
            raise ValueError("ui.host must be '127.0.0.1' (non-loopback hosts are rejected)")
        return value


class AgentProfileConfig(BaseModel):
    """Configuration for a single CLI agent profile."""

    adapter: str
    enabled: bool = True
    binary: str = ""
    model: str = ""
    effort: str = ""

    @model_validator(mode="after")
    def _validate_model_and_effort(self) -> AgentProfileConfig:
        for field_name, raw in (("model", self.model), ("effort", self.effort)):
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
                raise ValueError(
                    f"Agent '{field_name}' must not contain control characters"
                )

        model = self.model.strip()
        if model:
            if ".." in model or MODEL_ID_RE.fullmatch(model) is None:
                raise ValueError(
                    f"Invalid model identifier '{model}': must match "
                    f"{MODEL_ID_RE.pattern} and not contain '..'."
                )
        self.model = model

        effort = self.effort.strip().lower()
        if effort:
            supported = get_supported_efforts(self.adapter)
            if effort not in supported:
                raise ValueError(
                    f"Unsupported effort '{effort}' for adapter '{self.adapter}'. "
                    f"Supported: {', '.join(supported) if supported else 'none'}."
                )
        self.effort = effort
        return self


def _default_agents() -> dict[str, AgentProfileConfig]:
    return {
        "agy": AgentProfileConfig(adapter="agy", enabled=True, binary=""),
        "codex": AgentProfileConfig(adapter="codex", enabled=True, binary=""),
        "claude": AgentProfileConfig(adapter="claude", enabled=True, binary=""),
    }


class RikaConfig(BaseModel):
    """Top-level `.rika/config.toml` schema."""

    room: RoomConfig = Field(default_factory=RoomConfig)
    budgets: BudgetConfig = Field(default_factory=BudgetConfig)
    bakeoff: BakeoffConfig = Field(default_factory=BakeoffConfig)
    swarm: SwarmConfig = Field(default_factory=SwarmConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    agents: dict[str, AgentProfileConfig] = Field(default_factory=_default_agents)

    @field_validator("agents")
    @classmethod
    def _validate_agent_names(
        cls, value: dict[str, AgentProfileConfig]
    ) -> dict[str, AgentProfileConfig]:
        for name in value:
            _validate_agent_identifier(name, context="config.toml")
        return value


def save_config(rika_dir: Path, cfg: RikaConfig) -> Path:
    """Validate containment and atomically write `cfg` to `rika_dir / 'config.toml'`."""
    rika_dir = Path(rika_dir)
    assert_contained_dir(rika_dir, rika_dir.parent, missing_is_ok=True)
    config_path = rika_dir / "config.toml"
    assert_contained_file(config_path, rika_dir, missing_is_ok=True)
    serialized = tomli_w.dumps(cfg.model_dump())
    atomic_write_text(config_path, serialized)
    return config_path


def write_default_config(rika_dir: Path) -> Path:
    """Write the default `config.toml` into `rika_dir` and return its path."""
    return save_config(rika_dir, RikaConfig())


def load_config(rika_dir: Path) -> RikaConfig:
    """Load `config.toml` from `rika_dir`, deep-merging `[agents.*]` onto defaults."""
    config_path = rika_dir / "config.toml"
    if not config_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    raw_data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    merged_data: dict[str, Any] = dict(raw_data)

    raw_agents = raw_data.get("agents")
    if raw_agents is not None:
        if not isinstance(raw_agents, dict):
            raise ValueError("[agents] section in config.toml must be a table")
        merged_agents: dict[str, Any] = {
            name: profile.model_dump() for name, profile in _default_agents().items()
        }
        for name, override in raw_agents.items():
            if name in merged_agents and isinstance(override, dict):
                merged_agents[name] = {**merged_agents[name], **override}
            else:
                merged_agents[name] = override
        merged_data["agents"] = merged_agents

    return RikaConfig.model_validate(merged_data)


def _home_dir() -> Path:
    if sys.platform == "win32":
        userprofile = os.environ.get("USERPROFILE")
        if userprofile:
            return Path(userprofile)
    else:
        home = os.environ.get("HOME")
        if home:
            return Path(home)
    return Path.home()


def _resolve_cmd_shim(shim_path: Path) -> list[str] | None:
    """Extract `[node_exe, cli_js]` from a Windows npm `.cmd` or `.ps1` shim."""
    try:
        text = shim_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    match = _SHIM_JS_RE.search(text)
    if not match:
        return None

    raw_entry = match.group(1) or match.group(2)
    rel_entry = _SHIM_PREFIX_RE.sub("", raw_entry)
    parts = [part for part in rel_entry.replace("\\", "/").split("/") if part]
    if not parts:
        return None

    cli_js = Path(os.path.normpath(shim_path.parent.joinpath(*parts)))
    if not cli_js.is_file():
        return None

    local_node = shim_path.parent / "node.exe"
    if local_node.is_file():
        node_exe = str(local_node)
    else:
        found_node = shutil.which("node")
        if not found_node:
            return None
        node_exe = found_node

    return [node_exe, str(cli_js)]


def _finalize_binary_path(candidate: Path) -> list[str] | None:
    if candidate.suffix.lower() in {".cmd", ".ps1"}:
        return _resolve_cmd_shim(candidate)
    return [str(candidate)]


def _resolve_agy_fallback() -> Path | None:
    home = _home_dir()
    candidate = (
        home / ".gemini" / "bin" / "agy.exe"
        if sys.platform == "win32"
        else home / ".local" / "bin" / "agy"
    )
    return candidate if candidate.is_file() else None


def _resolve_codex_fallback() -> Path | None:
    ext_root = _home_dir() / ".vscode" / "extensions"
    if not ext_root.is_dir():
        return None

    candidates: list[tuple[tuple[int, ...], Path]] = []
    for entry in ext_root.iterdir():
        if not entry.is_dir():
            continue
        match = _CODEX_EXT_RE.match(entry.name)
        if not match:
            continue
        version_tuple = tuple(int(part) for part in match.group(1).split("."))
        candidates.append((version_tuple, entry))

    candidates.sort(key=lambda item: item[0], reverse=True)

    if sys.platform == "win32":
        machine = platform.machine().lower()
        arch_dirs = (
            ("windows-arm64", "windows-x86_64")
            if machine in ("arm64", "aarch64")
            else ("windows-x86_64", "windows-arm64")
        )
        for _, ext_dir in candidates:
            for arch_dir in arch_dirs:
                bin_path = ext_dir / "bin" / arch_dir / "codex.exe"
                if bin_path.is_file():
                    return bin_path
    else:
        for _, ext_dir in candidates:
            bin_root = ext_dir / "bin"
            if not bin_root.is_dir():
                continue
            for bin_path in sorted(bin_root.glob("*/codex")):
                if bin_path.is_file():
                    return bin_path
    return None


def resolve_binary(profile: AgentProfileConfig) -> list[str] | None:
    """Resolve an agent executable argv prefix, bypassing Windows `.cmd`/`.ps1` shims."""
    explicit = profile.binary.strip()
    if explicit:
        expanded = Path(os.path.expanduser(explicit))
        if expanded.is_file():
            return _finalize_binary_path(expanded)
        which_explicit = shutil.which(explicit)
        if which_explicit:
            return _finalize_binary_path(Path(which_explicit))
        return None

    which_adapter = shutil.which(profile.adapter)
    if which_adapter:
        return _finalize_binary_path(Path(which_adapter))

    fallback: Path | None = None
    if profile.adapter == "agy":
        fallback = _resolve_agy_fallback()
    elif profile.adapter == "codex":
        fallback = _resolve_codex_fallback()

    if fallback is not None:
        return _finalize_binary_path(fallback)
    return None
