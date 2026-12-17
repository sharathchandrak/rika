"""Tests for empirical domain memory engine, .rika/MEMORY.md sync, harvesting, and handoffs."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def test_channel_a_and_b_harvesting_containment_and_selection(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.config import load_config
    from rika.db import Database, ReadOnlyDatabase
    from rika.memory import (
        compile_task_handoff_md,
        extract_diff_summary_and_symbols,
        harvest_merge_memories,
        load_prompt_memory,
        sync_memory_md,
    )
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    cfg = load_config(rika_dir)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r1",
        goal_md="g",
        base_branch="main",
        base_commit="c0",
        integration_branch="rika/swarm/r1/integration",
        integration_worktree=str(tmp_path),
        orchestrator_agent="agy",
        verifier_agent="codex",
        max_total_workers=1,
        review_plan=False,
        lease_token=token,
    )
    run_id = str(run["id"])
    t1 = db.upsert_swarm_tasks(
        run_id,
        new_tasks=[
            {
                "task_key": "t1",
                "title": "Fix tests",
                "description": "",
                "acceptance_criteria": [],
                "allowed_paths": ["tests"],
                "depends_on": [],
                "preferred_agent": None,
                "priority": 100,
            }
        ],
        updates=[],
        lease_token=token,
    )[0]
    att_id = db.create_swarm_attempt(int(t1["id"]), run_id, 1, "codex", start_commit="c0", lease_token=token)
    db.finish_swarm_attempt(
        att_id,
        lease_token=token,
        outcome="REDO",
        tier1_status="FAILED",
        tier1_summary="ModuleNotFoundError: No module named 'app'",
    )

    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "lexer.py").write_text("class LexerError(Exception): pass\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("import sys\n", encoding="utf-8")
    (tmp_path / "tests" / "test_lexer.py").write_text("from app.lexer import LexerError\n", encoding="utf-8")

    outside = tmp_path.parent / "evil_outside.py"
    outside.write_text("from app.lexer import LexerError\n", encoding="utf-8")
    merge_paths = [("A", "tests/conftest.py"), ("M", "src/app/lexer.py"), ("M", "tests/test_lexer.py")]
    try:
        (tmp_path / "tests" / "test_symlink.py").symlink_to(outside)
        merge_paths.append(("A", "tests/test_symlink.py"))
    except OSError:
        pass

    diff_text = (
        'diff --git "a/src/app/lexer.py" "b/src/app/lexer.py"\n'
        "--- a/src/app/lexer.py\n"
        "+++ b/src/app/lexer.py\n"
        "+def tokenize(expr: str) -> list[str]:\n"
    )
    added = harvest_merge_memories(
        repo_root=tmp_path,
        integration_wt=tmp_path,
        db=db,
        cfg=cfg,
        run_id=run_id,
        task=t1,
        attempt_no=2,
        base_commit="c0",
        head_commit="c1",
        diff_text=diff_text,
        merge_paths=merge_paths,
        lease_token=token,
    )
    assert added >= 2
    assert sync_memory_md(tmp_path, db, lease_token=token) is True
    mem_md = (rika_dir / "MEMORY.md").read_text(encoding="utf-8")
    assert "conftest" in mem_md or "sys.path" in mem_md
    assert "test_symlink.py" not in mem_md

    cfg.memory.enabled = False
    assert load_prompt_memory(tmp_path, cfg, db=ReadOnlyDatabase(rika_dir / "state.sqlite")) == ""
    cfg.memory.enabled = True
    scoped = load_prompt_memory(tmp_path, cfg, target_paths=["src/app/lexer.py"])
    assert "src/app/lexer.py" in scoped
    assert "hit_count" not in scoped

    files, syms = extract_diff_summary_and_symbols(diff_text)
    assert files == ["src/app/lexer.py"]
    assert "def tokenize" in syms[0]
    assert "src/app/lexer.py" in compile_task_handoff_md(t1, diff_text, verifier_summary="Looks solid")
    db.release_lease(token)


def test_memory_scoping_ranking_caps_and_sync_empty_behavior(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.memory import (
        MAX_PROMPT_BULLETS,
        project_memory_md,
        select_prompt_memories,
        sync_memory_md,
    )
    from rika.proc import get_process_create_time

    entries = [
        {
            "id": 1,
            "kind": "convention",
            "title": "Global rule",
            "body": "Always check globally",
            "path_prefixes": ["*"],
            "hit_count": 3,
            "last_confirmed_at": "2026-12-17T10:00:00Z",
        },
        {
            "id": 2,
            "kind": "invariant",
            "title": "Dir prefix rule",
            "body": "Prefix match",
            "path_prefixes": ["src/app"],
            "hit_count": 1,
            "last_confirmed_at": "2026-12-17T11:00:00Z",
        },
        {
            "id": 3,
            "kind": "invariant",
            "title": "Exact file rule",
            "body": "Exact match",
            "path_prefixes": ["src/app/lexer.py", "tests/test_lexer.py"],
            "hit_count": 2,
            "last_confirmed_at": "2026-12-17T09:00:00Z",
        },
        {
            "id": 4,
            "kind": "invariant",
            "title": "Disjoint rule",
            "body": "Should be excluded",
            "path_prefixes": ["src/other/foo.py"],
            "hit_count": 9,
            "last_confirmed_at": "2026-12-17T12:00:00Z",
        },
    ]

    # Uniform tier 0 interleaves convention and invariant by last_confirmed_at DESC, id DESC
    uniform = select_prompt_memories(entries, target_paths=None)
    assert uniform.index("Disjoint rule") < uniform.index("Dir prefix rule") < uniform.index("Global rule") < uniform.index("Exact file rule")

    # Scoped excludes disjoint and ranks exact -> dir prefix -> ["*"]
    scoped = select_prompt_memories(entries, target_paths=["src/app/lexer.py"])
    assert "Disjoint rule" not in scoped
    assert scoped.index("Exact file rule") < scoped.index("Dir prefix rule") < scoped.index("Global rule")

    # Max bullets cap enforced
    many = [
        {
            "id": i,
            "kind": "convention",
            "title": f"Rule {i:02d}",
            "body": f"Body {i}",
            "path_prefixes": ["*"],
            "last_confirmed_at": f"2026-12-17T12:{i:02d}:00Z",
        }
        for i in range(20)
    ]
    capped = select_prompt_memories(many, max_bullets=MAX_PROMPT_BULLETS)
    assert len(capped.splitlines()) == MAX_PROMPT_BULLETS

    # Empty sync does not create MEMORY.md when absent, writes "(none)" when existing
    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    tok = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    assert sync_memory_md(tmp_path, db, lease_token=tok) is False
    assert not (rika_dir / "MEMORY.md").exists()

    (rika_dir / "MEMORY.md").write_text("stale", encoding="utf-8")
    assert sync_memory_md(tmp_path, db, lease_token=tok, write_if_empty_existing=False) is False
    assert sync_memory_md(tmp_path, db, lease_token=tok, write_if_empty_existing=True) is True
    assert (rika_dir / "MEMORY.md").read_text(encoding="utf-8") == "# Domain Memory\n\n(none)\n"
    assert project_memory_md([]) == "# Domain Memory\n\n(none)\n"
    db.release_lease(tok)


def test_channel_a_exclusion_and_channel_b_split_task_depends_on(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.config import load_config
    from rika.db import Database
    from rika.memory import harvest_merge_memories
    from rika.proc import get_process_create_time

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "README.md").write_text("# R\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    c0 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "parser.py").write_text("def parse():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "t1 impl"], cwd=tmp_path, check=True, capture_output=True)
    c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_parser.py").write_text("from src.parser import parse\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "t2 tests"], cwd=tmp_path, check=True, capture_output=True)
    c2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    rika_dir = init_blackboard(tmp_path)
    cfg = load_config(rika_dir)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r2",
        goal_md="g",
        base_branch="main",
        base_commit=c0,
        integration_branch="rika/swarm/r2/integration",
        integration_worktree=str(tmp_path),
        orchestrator_agent="agy",
        verifier_agent="codex",
        max_total_workers=1,
        review_plan=False,
        lease_token=token,
    )
    run_id = str(run["id"])
    t1, t2 = db.upsert_swarm_tasks(
        run_id,
        new_tasks=[
            {
                "task_key": "t1",
                "title": "Impl parser",
                "description": "",
                "acceptance_criteria": [],
                "allowed_paths": ["src"],
                "depends_on": [],
                "preferred_agent": None,
                "priority": 100,
            },
            {
                "task_key": "t2",
                "title": "Test parser",
                "description": "",
                "acceptance_criteria": [],
                "allowed_paths": ["tests"],
                "depends_on": ["t1"],
                "preferred_agent": None,
                "priority": 200,
            },
        ],
        updates=[],
        lease_token=token,
    )
    att1 = db.create_swarm_attempt(int(t1["id"]), run_id, 1, "codex", start_commit=c0, lease_token=token)
    db.finish_swarm_attempt(att1, lease_token=token, outcome="OK", tier1_status="PASSED")
    db.update_swarm_task(int(t1["id"]), status="FINISHED", merged_commit=c1, lease_token=token)

    # ImportError: cannot import name ... must NOT trigger Channel A
    att2 = db.create_swarm_attempt(int(t2["id"]), run_id, 1, "codex", start_commit=c1, lease_token=token)
    db.finish_swarm_attempt(
        att2,
        lease_token=token,
        outcome="REDO",
        tier1_status="FAILED",
        tier1_summary="ImportError: cannot import name 'missing' from 'src.parser'",
    )
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    added = harvest_merge_memories(
        repo_root=tmp_path,
        integration_wt=tmp_path,
        db=db,
        cfg=cfg,
        run_id=run_id,
        task=t2,
        attempt_no=2,
        base_commit=c1,
        head_commit=c2,
        diff_text="+++ b/tests/test_parser.py\n+from src.parser import parse\n",
        merge_paths=[("A", "tests/test_parser.py"), ("M", "pyproject.toml")],
        lease_token=token,
    )
    assert added == 1
    rows = db.list_domain_memories()
    assert len(rows) == 1
    assert rows[0]["kind"] == "invariant"
    assert rows[0]["path_prefixes"] == ["src/parser.py", "tests/test_parser.py"]
    assert "__init__.py" not in rows[0]["title"]
    db.release_lease(token)
