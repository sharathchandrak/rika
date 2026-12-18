"""Tests for v0.1.0 release packaging metadata, docs, license, archive, and CI workflow."""

from __future__ import annotations

import tomllib
from pathlib import Path

import rika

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
    "swarm",
    "ui",
    "mcp",
    "skill",
)


def test_pyproject_metadata_and_dependencies() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data["project"]

    assert project["name"] == "rika"
    assert project["version"] == rika.__version__
    assert project["readme"] == "README.md"
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert "anyio>=4.16.0" in project["dependencies"]
    assert project["urls"] == {
        "Homepage": "https://github.com/sharathchandrak/rika",
        "Repository": "https://github.com/sharathchandrak/rika",
        "Issues": "https://github.com/sharathchandrak/rika/issues",
    }
    assert data["build-system"]["requires"] == ["hatchling>=1.27.0"]


def test_readme_exists_and_documents_all_commands() -> None:
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.is_file()
    content = readme_path.read_text(encoding="utf-8")
    assert content.strip()
    assert "pip install rika" not in content
    assert "$VISUAL" in content and "$EDITOR" in content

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


def test_bundled_skill_exists_and_has_valid_frontmatter() -> None:
    skill_path = REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md"
    assert skill_path.is_file()
    lines = skill_path.read_text(encoding="utf-8").splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must start with '---'"
    end_idx = next(
        (idx for idx, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
        None,
    )
    assert end_idx is not None, "SKILL.md frontmatter missing closing '---'"

    frontmatter: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if not line.strip():
            continue
        assert ":" in line, f"Expected single-line 'key: value' frontmatter entry, got {line!r}"
        key, raw_val = line.split(":", 1)
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        frontmatter[key.strip()] = val

    assert frontmatter.get("name") == "rika"
    description = frontmatter.get("description", "")
    assert description.startswith("Use when"), (
        f"SKILL.md description must start with 'Use when', got {description!r}"
    )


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
        "rika/skills/rika/SKILL.md",
        "dist-info/",
    )
    for snippet in required_snippets:
        assert snippet in content, f".github/workflows/ci.yml missing {snippet!r}"
    assert "rika-0.1.0.dist-info" not in content, (
        ".github/workflows/ci.yml must discover *.dist-info/ dynamically instead of hardcoding version"
    )


def test_wave5_domain_branding_docs_and_package_modules() -> None:
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Rika Domain" in readme_text or "Rika domain" in readme_text
    assert "rika domain" in readme_text.lower()
    assert "--smoke-timeout" in readme_text
    assert "smoke_timeout_sec" in readme_text
    assert "model" in readme_text and "effort" in readme_text
    assert "rika ui" in readme_text

    skill_text = (REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert ".rika domain" in skill_text.splitlines()[2]
    assert "--smoke-timeout" in skill_text
    assert "model/effort" in skill_text or ("model" in skill_text and "effort" in skill_text)

    assert (REPO_ROOT / "src" / "rika" / "fs_safety.py").is_file()
    assert (REPO_ROOT / "src" / "rika" / "settings.py").is_file()
    pyproject_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject_data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/rika"
    ]


def test_wave7_swarm_docs_and_modules_present() -> None:
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "3-column" not in readme_text
    assert "rika swarm" in readme_text
    assert "Option C" in readme_text or "Hybrid Split Cockpit" in readme_text
    assert "[swarm]" in readme_text

    skill_text = (REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "rika swarm" in skill_text
    assert "SWARM_BOARD.md" in skill_text
    assert "rika swarm promote" in skill_text

    for mod_name in ("worktrees.py", "swarm_schemas.py", "swarm.py"):
        assert (REPO_ROOT / "src" / "rika" / mod_name).is_file()


def test_wave9_docs_and_version() -> None:
    import rika

    assert rika.__version__ == "0.8.0"
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    skill_text = (REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "rika swarm config" in readme_text and "--reset-health" in readme_text
    assert "rika swarm config" in skill_text and "--reset-health" in skill_text


def test_wave10_docs_and_version() -> None:
    import rika

    assert rika.__version__ == "0.8.0"
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "5 purely additive tables" in readme_text
    assert "POST`/`PUT`/`PATCH`/`DELETE" in readme_text
    assert "GET /api/stream" in readme_text

    skill_path = REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md"
    skill_lines = skill_path.read_text(encoding="utf-8").splitlines()
    assert len(skill_lines) < 500
    skill_text = "\n".join(skill_lines)
    assert "`config`," in skill_text or "config," in skill_text
    assert "[--edit]" in skill_text
    assert "[--description" in skill_text
    assert "[--task-key" in skill_text

    spec_text = (REPO_ROOT / "docs" / "designs" / "RIKA_ARCHITECTURE_SPEC.md").read_text(
        encoding="utf-8"
    )
    assert "Rev 1.8" in spec_text
    assert "error_detail" in spec_text
    assert "worktree_lock" in spec_text

