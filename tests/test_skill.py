"""Tests for `rika skill` and `rika mcp` CLI commands and bundled `SKILL.md`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import rika.cli as rika_cli
from rika.cli import app

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def test_skill_stdout_writes_utf8_bytes_and_has_valid_frontmatter() -> None:
    res = CliRunner().invoke(app, ["skill"])
    assert res.exit_code == 0, res.output
    assert res.output.startswith("---\n")
    lines = res.output.splitlines()
    end_idx = lines.index("---", 1)
    frontmatter = "\n".join(lines[1:end_idx])
    assert "name: rika" in frontmatter
    desc_line = next(line for line in lines[1:end_idx] if line.startswith("description:"))
    assert "Use when" in desc_line and len(desc_line) <= 1040
    assert len(lines) < 500


def test_skill_install_symmetric_project_and_global_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    home.mkdir()
    proj.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(proj)
    runner = CliRunner()
    expected = [
        (["skill", "--install", "project"], proj / ".agents" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "project", "--target", "gemini"], proj / ".gemini" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "project", "--target", "claude"], proj / ".claude" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "agents"], home / ".agents" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "gemini"], home / ".gemini" / "config" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "claude"], home / ".claude" / "skills" / "rika" / "SKILL.md"),
    ]
    for args, dest in expected:
        res = runner.invoke(app, args)
        assert res.exit_code == 0, res.output
        assert dest.is_file() and dest.read_text(encoding="utf-8").startswith("---\n")

    # Global without --target defaults to agents and refuses overwrite without --force.
    res_dup = runner.invoke(app, ["skill", "--install", "global"])
    assert res_dup.exit_code == 1
    res_force = runner.invoke(app, ["skill", "--install", "global", "--force"])
    assert res_force.exit_code == 0, res_force.output


def test_skill_output_mutual_exclusion_target_requires_install_and_force_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["skill", "--target", "claude"]).exit_code == 2
    assert runner.invoke(app, ["skill", "--install", "project", "--output", "out.md"]).exit_code == 2
    assert runner.invoke(app, ["skill", "--target", "agents", "--output", "out.md"]).exit_code == 2
    assert runner.invoke(app, ["skill", "--install", "invalid"]).exit_code == 2
    assert runner.invoke(app, ["skill", "--install", "project", "--target", "invalid"]).exit_code == 2

    out_file = tmp_path / "custom" / "SKILL.md"
    assert runner.invoke(app, ["skill", "--output", str(out_file)]).exit_code == 0
    assert out_file.is_file()
    assert runner.invoke(app, ["skill", "--output", str(out_file)]).exit_code == 1
    assert runner.invoke(app, ["skill", "--output", str(out_file), "--force"]).exit_code == 0


def test_skill_and_mcp_help_have_no_inverse_boolean_flags_and_print_config(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    mcp_out = _strip_ansi(runner.invoke(app, ["mcp", "--help"]).output)
    assert "--print-config" in mcp_out and "--no-print-config" not in mcp_out
    assert runner.invoke(app, ["mcp", "--no-print-config"]).exit_code != 0

    skill_out = _strip_ansi(runner.invoke(app, ["skill", "--help"]).output)
    assert "--force" in skill_out and "--no-force" not in skill_out
    assert runner.invoke(app, ["skill", "--no-force"]).exit_code != 0

    cfg_res = runner.invoke(app, ["mcp", "--print-config", "--repo", str(tmp_path)])
    assert cfg_res.exit_code == 0, cfg_res.output
    cfg = json.loads(cfg_res.output)
    assert cfg["mcpServers"]["rika"]["args"][:3] == ["-m", "rika.mcp_server", "--repo"]


def test_skill_stdout_cp1252_subprocess_and_stringio_fallback() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "rika", "skill"],
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
    )
    assert proc.returncode == 0
    decoded = proc.stdout.decode("utf-8")
    assert decoded.startswith("---\n")
    assert "RIKA_NESTED=1" in decoded

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rika_cli.skill()
    assert buf.getvalue() == decoded


def test_skill_documents_swarm_rules_and_commands() -> None:
    res = CliRunner().invoke(app, ["skill"])
    assert res.exit_code == 0, res.output
    text = res.output

    assert "### 1. Non-Recursion Inside Child Turns (`RIKA_NESTED=1`)" in text
    rule1_body = text.split("### 1. Non-Recursion Inside Child Turns (`RIKA_NESTED=1`)", 1)[1].split(
        "### 2.", 1
    )[0]
    assert "swarm" in rule1_body.lower()

    rule2_body = text.split("### 2. Strict `.rika/` Single-Writer Ownership", 1)[1].split(
        "### 3.", 1
    )[0]
    assert "SWARM_BOARD.md" in rule2_body
    assert "rika swarm" in rule2_body

    rule5_body = text.split("### 5.", 1)[1].split("## Workflow & CLI Reference", 1)[0]
    assert "rika swarm promote" in rule5_body

    for subcmd in (
        "rika swarm start",
        "rika swarm status",
        "rika swarm pause",
        "rika swarm resume",
        "rika swarm cancel",
        "rika swarm inject",
        "rika swarm override",
        "rika swarm promote",
        "rika swarm clean",
    ):
        assert subcmd in text, f"SKILL.md must document '{subcmd}'"
