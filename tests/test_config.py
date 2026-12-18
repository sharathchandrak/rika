"""Tests for Rika configuration and binary discovery."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from rika.config import (
    AgentProfileConfig,
    RikaConfig,
    UiConfig,
    load_config,
    resolve_binary,
    write_default_config,
)


def test_ui_host_rejects_non_loopback() -> None:
    with pytest.raises(ValidationError):
        UiConfig(host="0.0.0.0")
    with pytest.raises(ValidationError):
        UiConfig(host="localhost")
    cfg = UiConfig(host="127.0.0.1")
    assert cfg.host == "127.0.0.1"


def test_default_config_roundtrip(tmp_path: Path) -> None:
    cfg_path = write_default_config(tmp_path)
    cfg = load_config(tmp_path)
    assert cfg_path == tmp_path / "config.toml"
    assert cfg.room.min_quorum == 2
    assert cfg.room.round_timeout_sec == 300
    assert cfg.room.straggler_grace_sec == 45
    assert cfg.room.default_cooldown_sec == 300
    assert cfg.room.session_cache_ttl_sec == 270
    assert cfg.room.max_session_turns == 6
    assert cfg.budgets.brief_max_chars == 2000
    assert cfg.budgets.decisions_max_chars == 4000
    assert cfg.budgets.manifest_max_chars == 1200
    assert cfg.budgets.delta_per_agent_max_chars == 1200
    assert cfg.bakeoff.test_parallel is False
    assert cfg.bakeoff.command_timeout_sec == 300
    assert cfg.ui.host == "127.0.0.1"
    assert cfg.ui.port == 0
    assert list(cfg.agents.keys()) == ["agy", "codex", "claude"]


def test_load_config_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path)


def test_load_config_merges_partial_agent_overrides(tmp_path: Path) -> None:
    config_toml = tmp_path / "config.toml"
    config_toml.write_text(
        """
[agents.codex]
enabled = false

[agents.codex_alt]
adapter = "codex"
enabled = true
binary = "/custom/codex"
""".strip()
        + "\n",
        encoding="utf-8",
    )

    cfg = load_config(tmp_path)
    assert list(cfg.agents.keys()) == ["agy", "codex", "claude", "codex_alt"]
    assert cfg.agents["codex"].adapter == "codex"
    assert cfg.agents["codex"].enabled is False
    assert cfg.agents["codex"].binary == ""
    assert cfg.agents["agy"].enabled is True
    assert cfg.agents["claude"].enabled is True
    assert cfg.agents["codex_alt"].adapter == "codex"
    assert cfg.agents["codex_alt"].binary == "/custom/codex"


def test_resolve_codex_picks_newest_numeric_vscode_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    ext_root = tmp_path / ".vscode" / "extensions"
    if sys.platform == "win32":
        rel_bin = Path("bin") / "windows-x86_64" / "codex.exe"
        older_ext = ext_root / "openai.chatgpt-26.900.1-win32-x64"
        newer_ext = ext_root / "openai.chatgpt-26.1209.41427-win32-x64"
    else:
        rel_bin = Path("bin") / "linux-x86_64" / "codex"
        older_ext = ext_root / "openai.chatgpt-26.900.1-linux-x64"
        newer_ext = ext_root / "openai.chatgpt-26.1209.41427-linux-x64"

    older_codex = older_ext / rel_bin
    newer_codex = newer_ext / rel_bin
    older_codex.parent.mkdir(parents=True)
    newer_codex.parent.mkdir(parents=True)
    older_codex.write_text("old", encoding="utf-8")
    newer_codex.write_text("new", encoding="utf-8")

    profile = AgentProfileConfig(adapter="codex", enabled=True, binary="")
    resolved = resolve_binary(profile)
    assert resolved == [str(newer_codex)]


def test_resolve_windows_cmd_shim_extracts_node_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npm_dir = tmp_path / "npm"
    npm_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    node_exe = npm_dir / "node.exe"
    node_exe.write_text("node", encoding="utf-8")
    other_node = other_dir / "node.exe"
    other_node.write_text("other-node", encoding="utf-8")

    cli_js = npm_dir / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    cli_js.parent.mkdir(parents=True)
    cli_js.write_text("console.log('claude');", encoding="utf-8")

    claude_cmd = npm_dir / "claude.cmd"
    claude_cmd.write_text(
        '@ECHO off\n"%_prog%" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("PATH", f"{other_dir};{npm_dir}")
    monkeypatch.setenv("PATHEXT", ".CMD;.EXE")

    profile = AgentProfileConfig(
        adapter="claude",
        enabled=True,
        binary=str(claude_cmd) if sys.platform != "win32" else "",
    )
    resolved = resolve_binary(profile)
    assert resolved == [str(node_exe), str(cli_js)]


def test_resolve_windows_ps1_shim_extracts_node_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npm_dir = tmp_path / "npm"
    npm_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    node_exe = npm_dir / "node.exe"
    node_exe.write_text("node", encoding="utf-8")
    other_node = other_dir / "node.exe"
    other_node.write_text("other-node", encoding="utf-8")

    cli_js = npm_dir / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    cli_js.parent.mkdir(parents=True)
    cli_js.write_text("console.log('claude');", encoding="utf-8")

    claude_ps1 = npm_dir / "claude.ps1"
    claude_ps1.write_text(
        '$basedir=Split-Path $MyInvocation.MyCommand.Definition -Parent\n'
        '& "$basedir/node$exe" "$basedir/node_modules/@anthropic-ai/claude-code/cli.js" $args\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("PATH", f"{other_dir};{npm_dir}")
    monkeypatch.setenv("PATHEXT", ".PS1;.EXE")

    profile = AgentProfileConfig(
        adapter="claude",
        enabled=True,
        binary=str(claude_ps1) if sys.platform != "win32" else "",
    )
    resolved = resolve_binary(profile)
    assert resolved == [str(node_exe), str(cli_js)]

    # Also support $PSScriptRoot references in .ps1 shims
    ps_script_root_shim = npm_dir / "claude_root.ps1"
    ps_script_root_shim.write_text(
        '& "$PSScriptRoot\\node_modules\\@anthropic-ai\\claude-code\\cli.js" $args\n',
        encoding="utf-8",
    )
    resolved_root = resolve_binary(
        AgentProfileConfig(adapter="claude", enabled=True, binary=str(ps_script_root_shim))
    )
    assert resolved_root == [str(node_exe), str(cli_js)]


def test_resolve_agy_platform_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    if sys.platform == "win32":
        agy_bin = tmp_path / ".gemini" / "bin" / "agy.exe"
    else:
        agy_bin = tmp_path / ".local" / "bin" / "agy"
    agy_bin.parent.mkdir(parents=True)
    agy_bin.write_text("agy", encoding="utf-8")

    profile = AgentProfileConfig(adapter="agy", enabled=True, binary="")
    assert resolve_binary(profile) == [str(agy_bin)]


def test_resolve_explicit_override_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))

    explicit = tmp_path / "custom-agent.exe"
    explicit.write_text("bin", encoding="utf-8")
    assert resolve_binary(AgentProfileConfig(adapter="agy", binary=str(explicit))) == [
        str(explicit)
    ]

    assert (
        resolve_binary(AgentProfileConfig(adapter="agy", binary=str(tmp_path / "missing.exe")))
        is None
    )
    assert resolve_binary(AgentProfileConfig(adapter="unknown_cli", binary="")) is None


def test_agent_profile_names_reject_traversal_and_reserved_rika() -> None:
    ok_cfg = RikaConfig(agents={"codex_alt-1": AgentProfileConfig(adapter="codex")})
    assert "codex_alt-1" in ok_cfg.agents
    for bad_name in ("../../evil", "bad name", "", "rika", "RIKA", "a/b"):
        with pytest.raises(ValidationError):
            RikaConfig(agents={bad_name: AgentProfileConfig(adapter="codex")})


def test_wave5_config_defaults_and_model_effort_validation(tmp_path: Path) -> None:
    cfg = RikaConfig()
    assert cfg.room.smoke_timeout_sec == 90
    with pytest.raises(ValidationError):
        RikaConfig(room={"smoke_timeout_sec": 0})

    ok_agent = AgentProfileConfig(
        adapter="claude",
        model="  anthropic/claude-opus-4-6  ",
        effort="  HIGH ",
    )
    assert ok_agent.model == "anthropic/claude-opus-4-6"
    assert ok_agent.effort == "high"
    assert AgentProfileConfig(adapter="codex", effort="minimal").effort == "minimal"
    assert AgentProfileConfig(adapter="unknown_cli", effort="").effort == ""

    for bad_model in ("/abs/model", "bad\\model", "a..b", "-flag", "has space", "line\n", "a" * 129):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter="agy", model=bad_model)

    for bad_adapter, bad_effort in (("agy", "minimal"), ("claude", "minimal"), ("claude", "none"), ("unknown_cli", "low")):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter=bad_adapter, effort=bad_effort)

    # Control characters rejected BEFORE .strip()
    for ctrl_val in ("\tclaude", "claude\n", "claude\r", "claude\x00", "claude\x7f"):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter="claude", model=ctrl_val)
    for ctrl_effort in ("\thigh", "high\n", "high\r", "high\x00", "high\x7f"):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter="claude", effort=ctrl_effort)

    # Legacy config without Wave 5 fields still loads cleanly with defaults.
    legacy_dir = tmp_path / ".rika"
    legacy_dir.mkdir()
    (legacy_dir / "config.toml").write_text("[room]\nmin_quorum = 3\n", encoding="utf-8")
    loaded = load_config(legacy_dir)
    assert loaded.room.min_quorum == 3
    assert loaded.room.smoke_timeout_sec == 90
    assert loaded.agents["agy"].model == "" and loaded.agents["agy"].effort == ""


def test_save_config_load_config_roundtrip_non_default_wave5_fields(tmp_path: Path) -> None:
    from rika.config import save_config

    rika_dir = tmp_path / ".rika"
    cfg = RikaConfig(
        room={"smoke_timeout_sec": 150},
        agents={
            "agy": AgentProfileConfig(
                adapter="agy",
                enabled=True,
                model="gemini-4-carbon-low",
                effort="low",
            ),
            "codex": AgentProfileConfig(
                adapter="codex",
                enabled=True,
                model="gpt-6.3-astra",
                effort="minimal",
            ),
            "claude": AgentProfileConfig(
                adapter="claude",
                enabled=False,
                model="opus",
                effort="xhigh",
            ),
        },
    )
    cfg_path = save_config(rika_dir, cfg)
    assert cfg_path == rika_dir / "config.toml"

    loaded = load_config(rika_dir)
    assert loaded == cfg
    assert loaded.room.smoke_timeout_sec == 150
    assert loaded.agents["agy"].model == "gemini-4-carbon-low"
    assert loaded.agents["agy"].effort == "low"
    assert loaded.agents["codex"].model == "gpt-6.3-astra"
    assert loaded.agents["codex"].effort == "minimal"
    assert loaded.agents["claude"].enabled is False
    assert loaded.agents["claude"].model == "opus"
    assert loaded.agents["claude"].effort == "xhigh"


def test_save_config_rejects_dangling_symlink_and_symlink_dir(tmp_path: Path) -> None:
    from rika.config import save_config
    from rika.fs_safety import SymlinkEscapeError

    fresh_dir = tmp_path / "fresh" / ".rika"
    written = save_config(fresh_dir, RikaConfig())
    assert written == fresh_dir / "config.toml" and written.is_file()

    # Dangling symlink at config.toml rejected even before file creation.
    dangling_dir = tmp_path / "dangling" / ".rika"
    dangling_dir.mkdir(parents=True)
    try:
        os.symlink(tmp_path / "outside.toml", dangling_dir / "config.toml")
    except OSError:
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises(SymlinkEscapeError):
        save_config(dangling_dir, RikaConfig())

    sym_dir = tmp_path / "sym" / ".rika"
    sym_dir.parent.mkdir(parents=True)
    os.symlink(dangling_dir, sym_dir, target_is_directory=True)
    with pytest.raises(SymlinkEscapeError):
        save_config(sym_dir, RikaConfig())


def test_extract_agy_model_effort_suffix_parses_known_tiers() -> None:
    from rika.config import extract_agy_model_effort_suffix

    assert extract_agy_model_effort_suffix("gemini-4-neon-XHIGH") == ("gemini-4-neon", "xhigh")
    assert extract_agy_model_effort_suffix("gemini-4-carbon-low") == ("gemini-4-carbon", "low")
    assert extract_agy_model_effort_suffix("gemini-pro-orchestrator-neon") is None
    assert extract_agy_model_effort_suffix("-low") is None
    assert extract_agy_model_effort_suffix("--low") is None
    assert extract_agy_model_effort_suffix("") is None
    assert extract_agy_model_effort_suffix("  gemini-4-neon-medium  ") == ("gemini-4-neon", "medium")
    assert extract_agy_model_effort_suffix("gemini-4-neon-none") == ("gemini-4-neon", "none")
    assert extract_agy_model_effort_suffix("gemini-4-neon-max") == ("gemini-4-neon", "max")


def test_swarm_config_defaults_budget_fields_and_legacy_toml_tolerance(tmp_path: Path) -> None:
    from rika.config import BudgetConfig, RikaConfig, SwarmConfig, load_config, save_config

    cfg = RikaConfig()
    assert cfg.swarm.orchestrator_agent == "agy"
    assert cfg.swarm.verifier_agent == "codex"
    assert cfg.swarm.orchestrator_failover is True
    assert cfg.swarm.max_concurrent_per_cli == 1
    assert cfg.swarm.max_total_workers == 3
    assert cfg.swarm.max_total_tasks == 24
    assert cfg.swarm.max_retries_per_task == 2
    assert cfg.swarm.max_rate_limit_retries_per_task == 6
    assert cfg.swarm.max_cooldown_wait_sec == 120
    assert cfg.swarm.max_cycles == 12
    assert cfg.swarm.max_total_llm_turns == 60
    assert cfg.swarm.max_wall_time_sec == 3600
    assert cfg.swarm.no_progress_cycle_limit == 2
    assert cfg.swarm.task_timeout_sec == 300
    assert cfg.swarm.verify_timeout_sec == 180
    assert cfg.budgets.swarm_board_max_chars == 6000
    assert cfg.budgets.swarm_diff_max_chars == 16000
    assert cfg.budgets.swarm_tier1_max_chars == 2000
    assert cfg.budgets.swarm_feedback_max_chars == 1500

    # Legacy v0.4 config.toml without [swarm] or swarm_* budgets loads cleanly.
    rika_dir = tmp_path / ".rika"
    rika_dir.mkdir(parents=True)
    (rika_dir / "config.toml").write_text("[room]\nmin_quorum = 2\n", encoding="utf-8")
    legacy_cfg = load_config(rika_dir)
    assert legacy_cfg.swarm.max_total_workers == 3
    assert legacy_cfg.budgets.swarm_diff_max_chars == 16000

    with pytest.raises(ValueError):
        RikaConfig.model_validate({"swarm": {"orchestrator_agent": "rika"}})
    for bad_name in ("RIKA", "../evil", "bad name", ""):
        with pytest.raises(ValidationError):
            SwarmConfig(orchestrator_agent=bad_name)
        with pytest.raises(ValidationError):
            SwarmConfig(verifier_agent=bad_name)

    # Single-CLI rooms may set orchestrator_agent == verifier_agent (SELF_VERIFIED at Tier 2).
    same_cli = SwarmConfig(orchestrator_agent="codex", verifier_agent="codex")
    assert same_cli.orchestrator_agent == "codex"
    assert same_cli.verifier_agent == "codex"

    # Zero is valid for retries/cooldown wait, rejected for positive bounds.
    zero_ok = SwarmConfig(
        max_retries_per_task=0,
        max_rate_limit_retries_per_task=0,
        max_cooldown_wait_sec=0,
    )
    assert zero_ok.max_retries_per_task == 0
    with pytest.raises(ValidationError):
        SwarmConfig(max_concurrent_per_cli=0)
    with pytest.raises(ValidationError):
        SwarmConfig(max_total_llm_turns=0)
    with pytest.raises(ValidationError):
        BudgetConfig(swarm_feedback_max_chars=0)

    # Save/load roundtrip preserves non-default [swarm] and swarm_* budget settings.
    custom_dir = tmp_path / "custom" / ".rika"
    custom_cfg = RikaConfig(
        swarm=SwarmConfig(
            orchestrator_agent="claude",
            verifier_agent="agy",
            orchestrator_failover=False,
            max_concurrent_per_cli=2,
            max_total_workers=4,
            max_cycles=6,
        ),
        budgets=BudgetConfig(
            swarm_board_max_chars=3000,
            swarm_diff_max_chars=8000,
            swarm_tier1_max_chars=1000,
            swarm_feedback_max_chars=500,
        ),
    )
    save_config(custom_dir, custom_cfg)
    reloaded = load_config(custom_dir)
    assert reloaded == custom_cfg


def test_memory_config_defaults_and_backward_compatible_toml(tmp_path: Path) -> None:
    from rika.config import MemoryConfig, RikaConfig, load_config, write_default_config

    cfg = RikaConfig()
    assert cfg.memory.enabled is True
    assert cfg.budgets.memory_max_chars == 3500
    assert cfg.budgets.handoff_total_max_chars == 3000

    with pytest.raises(ValidationError):
        MemoryConfig(enabled=True, unknown_key=1)  # type: ignore[call-arg]

    rika_dir = tmp_path / ".rika"
    rika_dir.mkdir()
    write_default_config(rika_dir)
    loaded = load_config(rika_dir)
    assert loaded.memory.enabled is True
    assert loaded.budgets.memory_max_chars == 3500
    assert loaded.budgets.handoff_total_max_chars == 3000

    # Legacy config.toml without [memory] or new budget keys still loads cleanly
    (rika_dir / "config.toml").write_text("[room]\nmin_quorum = 2\n", encoding="utf-8")
    legacy = load_config(rika_dir)
    assert legacy.memory.enabled is True
    assert legacy.budgets.memory_max_chars == 3500
    assert legacy.budgets.handoff_total_max_chars == 3000


def test_legacy_swarm_caps_and_health_check_name_load_cleanly(tmp_path: Path) -> None:
    from rika.config import (
        MAX_CONCURRENT_PER_CLI_CAP,
        MAX_TOTAL_WORKERS_CAP,
        load_config,
        write_default_config,
    )

    assert MAX_CONCURRENT_PER_CLI_CAP == 4
    assert MAX_TOTAL_WORKERS_CAP == 6

    rika_dir = tmp_path / ".rika"
    rika_dir.mkdir()
    write_default_config(rika_dir)
    (rika_dir / "config.toml").write_text(
        "[swarm]\nmax_concurrent_per_cli = 8\nmax_total_workers = 12\n\n"
        '[agents.health-check]\nadapter = "codex"\nenabled = true\n',
        encoding="utf-8",
    )
    loaded = load_config(rika_dir)
    assert loaded.swarm.max_concurrent_per_cli == 8
    assert loaded.swarm.max_total_workers == 12
    assert "health-check" in loaded.agents


