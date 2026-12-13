"""Tests for v0.1.0 release packaging metadata, docs, license, archive, and CI workflow."""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

CLI_COMMANDS = (
    "init",
    "doctor",
    "status",
    "council",
    "critique",
    "retry",
    "lock",
    "bakeoff",
    "clean",
    "ui",
)


def test_pyproject_metadata_and_dependencies() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data["project"]

    assert project["name"] == "rika"
    assert project["version"] == "0.1.0"
    assert project["readme"] == "README.md"
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert "anyio>=4.16.0" in project["dependencies"]


def test_readme_exists_and_documents_all_commands() -> None:
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.is_file()
    content = readme_path.read_text(encoding="utf-8")
    assert content.strip()
    assert "pip install rika" not in content

    for cmd in CLI_COMMANDS:
        assert f"rika {cmd}" in content, f"README.md must document 'rika {cmd}'"


def test_mit_license_present() -> None:
    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file()
    content = license_path.read_text(encoding="utf-8")
    assert "MIT License" in content
    assert "Copyright (c) 2026 Sharath Chandra Rushi Kudikala" in content
    assert "Permission is hereby granted, free of charge" in content


def test_kickoff_prompt_archived_and_removed_from_root() -> None:
    archived_path = REPO_ROOT / "docs" / "archive" / "antigravity_ide_kickoff_prompt.md"
    root_path = REPO_ROOT / "antigravity_ide_kickoff_prompt.md"

    assert archived_path.is_file()
    assert archived_path.read_text(encoding="utf-8").strip()
    assert not root_path.exists()


def test_ci_workflow_present_with_required_matrix_and_steps() -> None:
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file()
    content = ci_path.read_text(encoding="utf-8")

    required_snippets = (
        "permissions:",
        "contents: read",
        "ubuntu-latest",
        "windows-latest",
        "astral-sh/setup-uv",
        'python-version: "3.14"',
        "uv lock --check",
        "pytest -v -W error",
        "uv build --wheel",
    )
    for snippet in required_snippets:
        assert snippet in content, f".github/workflows/ci.yml missing {snippet!r}"
