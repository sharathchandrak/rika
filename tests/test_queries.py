"""Tests for Rika shared Layer 1 read-only query engine and symlink containment."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rika.blackboard import atomic_write_text, init_blackboard
from rika.config import RikaConfig
from rika.db import Database
from rika.queries import (
    AGENT_NAME_RE,
    DEFAULT_SLICE_CHARS,
    MAX_READ_BYTES,
    MAX_SLICE_CHARS,
    SAFE_ID_RE,
    ArtifactNotFoundError,
    ForbiddenPathError,
    InvalidQueryParamError,
    QueryError,
    RepoScopeError,
    RoomNotInitializedError,
    collect_room_state,
    load_optional_config,
    read_contained_text,
    read_hot_context,
    read_registered_artifact,
    read_room_summary,
    read_round_delta,
    read_worktree_diff,
    resolve_repo_root,
    resolve_worktree_diff_path,
)


def _create_probe_symlinks_or_skip(tmp_path: Path) -> None:
    target_file = tmp_path / "_probe_target.txt"
    target_dir = tmp_path / "_probe_target_dir"
    target_file.write_text("ok", encoding="utf-8")
    target_dir.mkdir(exist_ok=True)
    file_link = tmp_path / "_probe_file_link"
    dir_link = tmp_path / "_probe_dir_link"
    try:
        os.symlink(target_file, file_link)
        os.symlink(target_dir, dir_link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not allow symlink creation")
    finally:
        if file_link.is_symlink():
            file_link.unlink()
        if dir_link.is_symlink():
            dir_link.unlink()
        target_file.unlink(missing_ok=True)
        if target_dir.exists():
            target_dir.rmdir()


def _setup_populated_room(
    repo: Path,
    *,
    run_id: str = "20261214T000000Z-abcdef",
    agent_name: str = "agy",
) -> int:
    init_blackboard(repo)
    atomic_write_text(repo / ".rika" / "BRIEF.md", "Build Rika cleanly.\n")
    atomic_write_text(repo / ".rika" / "MANIFEST.md", "# Manifest\n\n- .rika/artifacts/r1_agy.md\n")
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, agent_name, "TURN_OK", "ok", lease_token=tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "delta-r1", tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Use SQLite", "Canonical store.", None, tok)
        wt_id = db.create_worktree(
            run_id,
            agent_name,
            f"rika/{run_id}/{agent_name}",
            str(repo.parent / f"wt_{agent_name}"),
            "deadbeef",
            tok,
        )
    finally:
        db.release_lease(tok)
    atomic_write_text(repo / ".rika" / "artifacts" / f"r1_{agent_name}.md", f"Artifact from {agent_name}\n")
    atomic_write_text(
        repo / ".rika" / "artifacts" / f"bakeoff_{run_id}_{agent_name}.diff",
        "diff --git a/a.py b/a.py\n+ok = True\n",
    )
    return wt_id


def test_public_constants_and_exception_hierarchy() -> None:
    assert AGENT_NAME_RE.pattern == r"^[A-Za-z0-9_-]+$"
    assert SAFE_ID_RE.pattern == r"^[A-Za-z0-9._-]+$"
    assert MAX_READ_BYTES == 10_485_760
    assert DEFAULT_SLICE_CHARS == 50_000
    assert MAX_SLICE_CHARS == 100_000
    for exc_cls in (
        RoomNotInitializedError,
        RepoScopeError,
        InvalidQueryParamError,
        ArtifactNotFoundError,
        ForbiddenPathError,
    ):
        assert issubclass(exc_cls, QueryError)
        assert issubclass(exc_cls, RuntimeError)


def test_resolve_repo_root_pinned_allows_root_and_subdir_and_rejects_outside(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sub = repo / "pkg" / "sub"
    sub.mkdir(parents=True)
    init_blackboard(repo)
    outside = tmp_path / "other"
    outside.mkdir()
    init_blackboard(outside)

    resolved_root = resolve_repo_root(pinned_repo=repo)
    assert os.path.normcase(str(resolved_root)) == os.path.normcase(os.path.realpath(repo))
    assert str(resolved_root) == os.path.realpath(repo)
    assert os.path.normcase(str(resolve_repo_root("", pinned_repo=repo))) == os.path.normcase(
        os.path.realpath(repo)
    )
    assert os.path.normcase(str(resolve_repo_root(str(sub), pinned_repo=repo))) == os.path.normcase(
        os.path.realpath(repo)
    )

    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(outside), pinned_repo=repo)
    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(repo / "missing_subdir"), pinned_repo=repo)
    with pytest.raises(RepoScopeError):
        resolve_repo_root("bad\x00path", pinned_repo=repo)

    file_target = tmp_path / "plain_file.txt"
    file_target.write_text("hi", encoding="utf-8")
    with pytest.raises(RepoScopeError):
        resolve_repo_root(pinned_repo=file_target)
    with pytest.raises(RepoScopeError):
        resolve_repo_root(pinned_repo=tmp_path / "uncreated")

    uninit_pin = tmp_path / "uninit_pin"
    uninit_pin.mkdir()
    with pytest.raises(RoomNotInitializedError):
        resolve_repo_root(pinned_repo=uninit_pin)


def test_resolve_repo_root_unpinned_walks_up_and_wraps_nul_and_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    sub = repo / "src" / "deep"
    sub.mkdir(parents=True)
    init_blackboard(repo)
    monkeypatch.chdir(sub)

    assert os.path.normcase(str(resolve_repo_root())) == os.path.normcase(os.path.realpath(repo))
    assert os.path.normcase(str(resolve_repo_root(""))) == os.path.normcase(os.path.realpath(repo))
    assert os.path.normcase(str(resolve_repo_root("."))) == os.path.normcase(os.path.realpath(repo))

    with pytest.raises(RepoScopeError):
        resolve_repo_root("bad\x00path")
    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(tmp_path / "does_not_exist"))

    plain_file = tmp_path / "not_a_dir.txt"
    plain_file.write_text("file", encoding="utf-8")
    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(plain_file))


def test_resolve_repo_root_stops_at_git_boundary_directory_and_file(tmp_path: Path) -> None:
    parent = tmp_path / "outer"
    parent.mkdir()
    init_blackboard(parent)

    git_dir_repo = parent / "inner_git_dir"
    (git_dir_repo / ".git").mkdir(parents=True)
    nested1 = git_dir_repo / "a" / "b"
    nested1.mkdir(parents=True)
    with pytest.raises(RoomNotInitializedError):
        resolve_repo_root(str(nested1))

    wt_repo = parent / "inner_worktree"
    (wt_repo / "sub").mkdir(parents=True)
    (wt_repo / ".git").write_text("gitdir: /somewhere\n", encoding="utf-8")
    with pytest.raises(RoomNotInitializedError):
        resolve_repo_root(str(wt_repo / "sub"))

    # A directory that has BOTH .git and .rika/state.sqlite resolves cleanly.
    both_repo = parent / "inner_both"
    (both_repo / ".git").mkdir(parents=True)
    (both_repo / "sub").mkdir()
    init_blackboard(both_repo)
    assert os.path.normcase(str(resolve_repo_root(str(both_repo / "sub")))) == os.path.normcase(
        os.path.realpath(both_repo)
    )


def test_symlink_escapes_rejected_across_rika_dir_and_files(tmp_path: Path) -> None:
    _create_probe_symlinks_or_skip(tmp_path)

    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")

    outside_repo = tmp_path / "outside_repo"
    _setup_populated_room(outside_repo)

    # 1) Escaped .rika directory symlink
    repo_rika_sym = tmp_path / "repo_rika_sym"
    repo_rika_sym.mkdir()
    os.symlink(outside_repo / ".rika", repo_rika_sym / ".rika", target_is_directory=True)
    for call in (
        lambda: resolve_repo_root(str(repo_rika_sym)),
        lambda: read_room_summary(repo_rika_sym),
        lambda: read_hot_context(repo_rika_sym),
        lambda: collect_room_state(repo_rika_sym),
        lambda: read_round_delta(repo_rika_sym, 1),
        lambda: read_registered_artifact(repo_rika_sym, 1, "agy"),
        lambda: read_worktree_diff(repo_rika_sym, 1),
    ):
        with pytest.raises(ForbiddenPathError):
            call()

    # 2) Escaped .rika/artifacts directory symlink
    repo_art_dir_sym = tmp_path / "repo_art_dir_sym"
    wt_art = _setup_populated_room(repo_art_dir_sym)
    for child in (repo_art_dir_sym / ".rika" / "artifacts").iterdir():
        child.unlink()
    (repo_art_dir_sym / ".rika" / "artifacts").rmdir()
    os.symlink(
        outside_repo / ".rika" / "artifacts",
        repo_art_dir_sym / ".rika" / "artifacts",
        target_is_directory=True,
    )
    for call in (
        lambda: read_room_summary(repo_art_dir_sym),
        lambda: read_hot_context(repo_art_dir_sym),
        lambda: collect_room_state(repo_art_dir_sym),
        lambda: read_registered_artifact(repo_art_dir_sym, 1, "agy"),
        lambda: read_worktree_diff(repo_art_dir_sym, wt_art),
    ):
        with pytest.raises(ForbiddenPathError):
            call()

    # 3) Escaped state.sqlite symlink
    repo_db_sym = tmp_path / "repo_db_sym"
    wt_db = _setup_populated_room(repo_db_sym)
    (repo_db_sym / ".rika" / "state.sqlite").unlink()
    os.symlink(outside_repo / ".rika" / "state.sqlite", repo_db_sym / ".rika" / "state.sqlite")
    for call in (
        lambda: resolve_repo_root(str(repo_db_sym)),
        lambda: read_room_summary(repo_db_sym),
        lambda: read_hot_context(repo_db_sym),
        lambda: collect_room_state(repo_db_sym),
        lambda: read_round_delta(repo_db_sym, 1),
        lambda: read_registered_artifact(repo_db_sym, 1, "agy"),
        lambda: read_worktree_diff(repo_db_sym, wt_db),
    ):
        with pytest.raises(ForbiddenPathError):
            call()

    # 4) Escaped config.toml symlink
    repo_cfg_sym = tmp_path / "repo_cfg_sym"
    _setup_populated_room(repo_cfg_sym)
    (repo_cfg_sym / ".rika" / "config.toml").unlink()
    os.symlink(outside_repo / ".rika" / "config.toml", repo_cfg_sym / ".rika" / "config.toml")
    for call in (
        lambda: load_optional_config(repo_cfg_sym / ".rika"),
        lambda: read_room_summary(repo_cfg_sym),
        lambda: read_hot_context(repo_cfg_sym),
        lambda: collect_room_state(repo_cfg_sym),
        lambda: read_registered_artifact(repo_cfg_sym, 1, "agy"),
    ):
        with pytest.raises(ForbiddenPathError):
            call()

    # 5) Escaped BRIEF.md & MANIFEST.md symlinks (plus internal symlink rejection)
    repo_brief_sym = tmp_path / "repo_brief_sym"
    _setup_populated_room(repo_brief_sym)
    (repo_brief_sym / ".rika" / "BRIEF.md").unlink()
    os.symlink(outside_secret, repo_brief_sym / ".rika" / "BRIEF.md")
    with pytest.raises(ForbiddenPathError):
        read_hot_context(repo_brief_sym)
    with pytest.raises(ForbiddenPathError):
        collect_room_state(repo_brief_sym)

    (repo_brief_sym / ".rika" / "BRIEF.md").unlink()
    atomic_write_text(repo_brief_sym / ".rika" / "BRIEF.md", "restored\n")
    (repo_brief_sym / ".rika" / "MANIFEST.md").unlink()
    os.symlink(repo_brief_sym / ".rika" / "config.toml", repo_brief_sym / ".rika" / "MANIFEST.md")
    with pytest.raises(ForbiddenPathError):
        read_hot_context(repo_brief_sym)
    with pytest.raises(ForbiddenPathError):
        collect_room_state(repo_brief_sym)

    # 6) Escaped individual r1_agy.md symlink: read_registered_artifact -> ForbiddenPathError, collect_room_state omits it
    repo_art_file_sym = tmp_path / "repo_art_file_sym"
    _setup_populated_room(repo_art_file_sym)
    (repo_art_file_sym / ".rika" / "artifacts" / "r1_agy.md").unlink()
    os.symlink(outside_secret, repo_art_file_sym / ".rika" / "artifacts" / "r1_agy.md")
    with pytest.raises(ForbiddenPathError):
        read_registered_artifact(repo_art_file_sym, 1, "agy")
    state_art_omitted = collect_room_state(repo_art_file_sym)
    assert state_art_omitted["artifacts"] == []

    # 7) Escaped individual bakeoff diff symlink: read_worktree_diff -> ForbiddenPathError,
    #    collect_room_state & read_room_summary emit has_diff=False, diff_path=None
    repo_diff_sym = tmp_path / "repo_diff_sym"
    wt_diff = _setup_populated_room(repo_diff_sym)
    diff_path = repo_diff_sym / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-abcdef_agy.diff"
    diff_path.unlink()
    os.symlink(outside_secret, diff_path)
    with pytest.raises(ForbiddenPathError):
        read_worktree_diff(repo_diff_sym, wt_diff)
    summary_omitted = read_room_summary(repo_diff_sym)
    assert summary_omitted["active_worktrees"][0]["has_diff"] is False
    assert summary_omitted["active_worktrees"][0]["diff_path"] is None
    state_diff_omitted = collect_room_state(repo_diff_sym)
    assert state_diff_omitted["worktrees"][0]["has_diff"] is False
    assert state_diff_omitted["worktrees"][0]["diff_path"] is None


def test_read_hot_context_uses_canonical_sqlite_decisions_and_latest_compiled_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    atomic_write_text(repo / ".rika" / "BRIEF.md", "Brief BEARER_TOKEN=sk-proj-secret-brief\n")
    atomic_write_text(repo / ".rika" / "MANIFEST.md", "# Manifest\n\nGITHUB_TOKEN=ghp_1234567890abcd\n")
    db = Database(repo / ".rika" / "state.sqlite")
    past = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "delta-r1", tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Use SQLite", "Canonical store.", None, tok)
        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.set_agent_health("agy", "ERROR", last_error="Authorization: Bearer sk-secret-12345", lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, last_error="429", lease_token=tok)
    finally:
        db.release_lease(tok)

    (repo / ".rika" / "DECISIONS.md").write_text("# STALE JUNK", encoding="utf-8")

    # Verify single ReadOnlyDatabase snapshot connection and zero writes.
    connect_calls = 0
    executed_sql: list[str] = []
    orig_connect = sqlite3.connect

    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed_sql.append(sql)
            return super().execute(sql, parameters)

    def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect(*args, **{**kwargs, "factory": _SpyConn})

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)

    summary = read_room_summary(repo)
    assert connect_calls == 1
    assert "BEGIN DEFERRED" in executed_sql
    assert executed_sql[-1] == "ROLLBACK"
    assert not any("UPDATE" in s.upper() or "DELETE" in s.upper() or "JOURNAL_MODE" in s.upper() for s in executed_sql)
    assert set(summary) == {
        "repo_root",
        "room",
        "quorum",
        "decision_count",
        "latest_round",
        "agents",
        "active_worktrees",
    }
    assert summary["decision_count"] == 1
    assert summary["latest_round"] is not None and summary["latest_round"]["round_no"] == 2
    codex_summary = next(a for a in summary["agents"] if a["name"] == "codex")
    assert codex_summary["status"] == "READY" and codex_summary["cooldown_until"] is None

    connect_calls = 0
    executed_sql.clear()
    hot = read_hot_context(repo)
    assert connect_calls == 1
    assert "BEGIN DEFERRED" in executed_sql
    assert executed_sql[-1] == "ROLLBACK"
    assert set(hot) == {
        "repo_root",
        "room",
        "quorum",
        "decision_count",
        "latest_round",
        "agents",
        "active_worktrees",
        "brief_md",
        "decisions_md",
        "manifest_md",
        "latest_delta",
    }
    assert "### D-1: Use SQLite" in hot["decisions_md"]
    assert "STALE JUNK" not in hot["decisions_md"]
    assert not (repo / ".rika" / "archive" / "decisions_archive.md").exists()
    assert "sk-proj-secret-brief" not in hot["brief_md"]
    assert "ghp_1234567890abcd" not in hot["manifest_md"]
    assert hot["latest_delta"] is not None
    assert set(hot["latest_delta"]) == {"round_no", "attempt_no", "seq", "delta_path", "content_md", "created_at"}
    assert hot["latest_delta"]["round_no"] == 1
    assert hot["latest_delta"]["content_md"] == "delta-r1"
    agy_entry = next(a for a in hot["agents"] if a["name"] == "agy")
    assert "sk-secret-12345" not in (agy_entry["last_error"] or "")


def test_read_round_delta_returns_latest_attempt_and_validates_params(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "attempt-1", tok)
        db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "attempt-2", tok)
    finally:
        db.release_lease(tok)

    delta = read_round_delta(repo, 1)
    assert set(delta) == {"round_no", "attempt_no", "seq", "delta_path", "content_md", "created_at"}
    assert delta["round_no"] == 1
    assert delta["attempt_no"] == 2
    assert delta["content_md"] == "attempt-2"
    assert delta["delta_path"] == ".rika/deltas/r1_delta.md"

    for bad_round in (0, -1, True, False, "1"):
        with pytest.raises(InvalidQueryParamError):
            read_round_delta(repo, bad_round)  # type: ignore[arg-type]

    with pytest.raises(ArtifactNotFoundError):
        read_round_delta(repo, 99)


def test_read_registered_artifact_and_worktree_diff_pagination_bounds_and_max_bytes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("bakeoff", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "agy", "TURN_OK", "ok", lease_token=tok)
        db.finish_round(1, "COMPLETED", 1, tok, new_phase="COUNCIL", current_round=1)
        wt_ok = db.create_worktree("20261214T000000Z-abcdef", "agy", "rika/r/agy", "/wt/agy", "abc", tok)
        wt_cleaned = db.create_worktree("20261214T000000Z-abcdef", "codex", "rika/r/codex", "/wt/codex", "abc", tok)
        db.mark_worktree_cleaned(wt_cleaned, tok)
        wt_bad_id = db.create_worktree("../escape", "agy", "b", "/wt/bad", "abc", tok)
        wt_missing_diff = db.create_worktree("20261214T000000Z-missing", "claude", "rika/r/claude", "/wt/claude", "abc", tok)
    finally:
        db.release_lease(tok)

    art = repo / ".rika" / "artifacts" / "r1_agy.md"
    atomic_write_text(art, "0123456789 OPENAI_API_KEY=sk-live-secret999")
    diff = repo / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-abcdef_agy.diff"
    atomic_write_text(diff, "+diff line OPENAI_API_KEY=sk-proj-secret1234\n")

    s1 = read_registered_artifact(repo, 1, "agy", offset=2, max_chars=4)
    assert set(s1) == {
        "round_no",
        "agent_name",
        "path",
        "content",
        "offset",
        "total_chars",
        "truncated",
        "next_offset",
    }
    assert s1["path"] == ".rika/artifacts/r1_agy.md"
    assert s1["content"] == "2345"
    assert s1["truncated"] is True
    assert s1["next_offset"] == 6

    s_full = read_registered_artifact(repo, 1, "agy", max_chars=None)
    assert "sk-live-secret999" not in s_full["content"]
    assert "[REDACTED]" in s_full["content"]
    assert s_full["truncated"] is False
    assert s_full["next_offset"] is None

    # Exact end boundary: offset + max_chars == total_chars -> truncated=False, next_offset=None
    total_len = s_full["total_chars"]
    s_exact = read_registered_artifact(repo, 1, "agy", offset=total_len - 4, max_chars=4)
    assert len(s_exact["content"]) == 4
    assert s_exact["truncated"] is False
    assert s_exact["next_offset"] is None

    s_eof = read_registered_artifact(repo, 1, "agy", offset=9999)
    assert s_eof["content"] == ""
    assert s_eof["truncated"] is False
    assert s_eof["next_offset"] is None
    assert s_eof["total_chars"] == total_len

    d1 = read_worktree_diff(repo, wt_ok)
    assert set(d1) == {
        "worktree_id",
        "run_id",
        "agent_name",
        "status",
        "branch_name",
        "check_exit_code",
        "check_summary",
        "path",
        "content",
        "offset",
        "total_chars",
        "truncated",
        "next_offset",
    }
    assert d1["path"] == ".rika/artifacts/bakeoff_20261214T000000Z-abcdef_agy.diff"
    assert "sk-proj-secret1234" not in d1["content"]
    assert "[REDACTED]" in d1["content"]

    d_slice = read_worktree_diff(repo, wt_ok, offset=1, max_chars=4)
    assert d_slice["content"] == "diff"
    assert d_slice["truncated"] is True
    assert d_slice["next_offset"] == 5

    d_eof = read_worktree_diff(repo, wt_ok, offset=9999)
    assert d_eof["content"] == "" and d_eof["truncated"] is False and d_eof["next_offset"] is None

    for bad_max in (0, -1, 100_001, True, False, "10"):
        with pytest.raises(InvalidQueryParamError):
            read_registered_artifact(repo, 1, "agy", max_chars=bad_max)  # type: ignore[arg-type]
        with pytest.raises(InvalidQueryParamError):
            read_worktree_diff(repo, wt_ok, max_chars=bad_max)  # type: ignore[arg-type]

    for bad_offset in (-1, True, False, "0"):
        with pytest.raises(InvalidQueryParamError):
            read_registered_artifact(repo, 1, "agy", offset=bad_offset)  # type: ignore[arg-type]
        with pytest.raises(InvalidQueryParamError):
            read_worktree_diff(repo, wt_ok, offset=bad_offset)  # type: ignore[arg-type]

    for bad_agent in ("", "../evil", "bad name", "agy.md"):
        with pytest.raises(InvalidQueryParamError):
            read_registered_artifact(repo, 1, bad_agent)

    for bad_id in (0, -1, True, False, "1"):
        with pytest.raises(InvalidQueryParamError):
            read_worktree_diff(repo, bad_id)  # type: ignore[arg-type]

    with pytest.raises(ArtifactNotFoundError):
        read_registered_artifact(repo, 1, "rika")
    with pytest.raises(ArtifactNotFoundError):
        read_registered_artifact(repo, 99, "agy")
    with pytest.raises(ArtifactNotFoundError):
        read_registered_artifact(repo, 1, "unknown_agent")
    with pytest.raises(ArtifactNotFoundError):
        read_worktree_diff(repo, wt_cleaned)
    with pytest.raises(ArtifactNotFoundError):
        read_worktree_diff(repo, 9999)
    with pytest.raises(ArtifactNotFoundError):
        read_worktree_diff(repo, wt_missing_diff)
    with pytest.raises(ForbiddenPathError):
        read_worktree_diff(repo, wt_bad_id)

    # Guard > MAX_READ_BYTES before decoding
    with art.open("wb") as handle:
        handle.seek(MAX_READ_BYTES)
        handle.write(b"x")
    assert art.stat().st_size == MAX_READ_BYTES + 1
    with pytest.raises(InvalidQueryParamError):
        read_registered_artifact(repo, 1, "agy")

    with diff.open("wb") as handle:
        handle.seek(MAX_READ_BYTES)
        handle.write(b"x")
    with pytest.raises(InvalidQueryParamError):
        read_worktree_diff(repo, wt_ok)

    # Unicode character offsets and invalid UTF-8 byte replacement
    art_codex = repo / ".rika" / "artifacts" / "r1_codex.md"
    art_codex.write_bytes("héllo 🚀 ".encode("utf-8") + b"\xff" + "wörld".encode("utf-8"))
    u1 = read_registered_artifact(repo, 1, "codex", offset=6, max_chars=4)
    assert u1["content"] == "🚀 \ufffdw"
    assert u1["truncated"] is True and u1["next_offset"] == 10


def test_collect_room_state_matches_v010_schema_and_omits_individual_symlinked_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "legacy_bot", "TURN_OK", "ok", lease_token=tok)
        for i in range(205):
            db.log_event(1, "rika", "SCHEMA_WARNING", f"w{i}", lease_token=tok)
        db.finish_round(1, "COMPLETED", 1, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Canonical Title", "Canonical Body.", None, tok)
        wt_active = db.create_worktree("20261214T000000Z-run1", "agy", "rika/run1/agy", "/wt/agy", "abc", tok)
        wt_cleaned = db.create_worktree("20261214T000000Z-run0", "codex", "rika/run0/codex", "/wt/codex", "abc", tok)
        db.mark_worktree_cleaned(wt_cleaned, tok)
    finally:
        db.release_lease(tok)

    (repo / ".rika" / "DECISIONS.md").write_text("# STALE DECISIONS", encoding="utf-8")
    atomic_write_text(repo / ".rika" / "artifacts" / "r1_legacy_bot.md", "legacy")
    atomic_write_text(repo / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-run1_agy.diff", "+x\n")
    atomic_write_text(repo / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-run0_codex.diff", "+old\n")

    connect_calls = 0
    orig_connect = sqlite3.connect

    def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)
    state = collect_room_state(repo)
    assert connect_calls == 1
    assert set(state) == {
        "room",
        "quorum",
        "lease_active",
        "brief_md",
        "decisions_md",
        "manifest_md",
        "decisions",
        "agents",
        "rounds",
        "events",
        "artifacts",
        "worktrees",
    }
    assert "### D-1: Canonical Title" in state["decisions_md"]
    assert "STALE DECISIONS" not in state["decisions_md"]
    assert len(state["events"]) == 200
    assert any(a["path"] == ".rika/artifacts/r1_legacy_bot.md" for a in state["artifacts"])
    wt_by_id = {w["id"]: w for w in state["worktrees"]}
    assert wt_by_id[wt_active]["has_diff"] is True
    assert wt_by_id[wt_active]["diff_path"] == ".rika/artifacts/bakeoff_20261214T000000Z-run1_agy.diff"
    assert wt_by_id[wt_cleaned]["has_diff"] is False
    assert wt_by_id[wt_cleaned]["diff_path"] is None

    # Individual symlinked artifact is omitted from collect_room_state while keeping state=200-ready.
    sym_art = repo / ".rika" / "artifacts" / "r1_agy.md"
    outside = tmp_path / "leak.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        os.symlink(outside, sym_art)
    except (OSError, NotImplementedError):
        return
    state_after_sym = collect_room_state(repo)
    paths = [a["path"] for a in state_after_sym["artifacts"]]
    assert ".rika/artifacts/r1_legacy_bot.md" in paths
    assert ".rika/artifacts/r1_agy.md" not in paths


def test_resolve_worktree_diff_path_preserves_caller_prefix_and_validates_ids(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    # Remove artifacts dir to verify target path can be resolved before bakeoff writes it.
    (repo / ".rika" / "artifacts").rmdir()

    caller_prefix = Path(os.path.relpath(repo, Path.cwd())) if repo.drive == Path.cwd().drive else repo
    rel_path, abs_path = resolve_worktree_diff_path(caller_prefix, "20261214T000000Z-abc123", "agy")
    assert rel_path == ".rika/artifacts/bakeoff_20261214T000000Z-abc123_agy.diff"
    assert abs_path == caller_prefix / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-abc123_agy.diff"

    for bad_run, bad_agent in (
        ("", "agy"),
        ("run1", ""),
        ("../escape", "agy"),
        ("run..1", "agy"),
        ("run1", "../agy"),
        ("run1", "agy/evil"),
    ):
        with pytest.raises(ForbiddenPathError):
            resolve_worktree_diff_path(repo, bad_run, bad_agent)


def test_load_optional_config_and_read_contained_text_helpers(tmp_path: Path) -> None:
    missing_rika = tmp_path / "empty_repo" / ".rika"
    cfg = load_optional_config(missing_rika)
    assert isinstance(cfg, RikaConfig)
    assert "agy" in cfg.agents

    repo = tmp_path / "repo"
    init_blackboard(repo)
    rika_dir = repo / ".rika"
    (rika_dir / "config.toml").unlink()
    cfg2 = load_optional_config(rika_dir, real_rika=Path(os.path.realpath(rika_dir)))
    assert isinstance(cfg2, RikaConfig)

    brief = rika_dir / "BRIEF.md"
    brief.unlink()
    assert read_contained_text(brief, rika_dir, missing_is_ok=True) == ""
    with pytest.raises(ArtifactNotFoundError):
        read_contained_text(brief, rika_dir, missing_is_ok=False)

    atomic_write_text(brief, "Bearer sk-live-secret1234\n")
    assert "[REDACTED]" in read_contained_text(brief, rika_dir, redact=True)
    assert "sk-live-secret1234" in read_contained_text(brief, rika_dir, redact=False)


def test_queries_module_imports_no_heavy_frameworks() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import rika.queries, sys; "
                "bad = sorted({'typer', 'starlette', 'uvicorn', 'anyio'} & set(sys.modules)); "
                "print(','.join(bad))"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == ""


def test_forbidden_path_error_subclasses_symlink_escape_error() -> None:
    from rika.fs_safety import SymlinkEscapeError, assert_contained_dir, assert_contained_file
    from rika.queries import (
        ForbiddenPathError,
        _assert_contained_regular_file,
        _assert_contained_rika_dir,
        _is_link_or_junction,
        _is_within,
        _norm_path,
        _same_real,
        assert_contained_regular_file,
        assert_contained_rika_dir,
    )

    assert issubclass(ForbiddenPathError, QueryError)
    assert issubclass(ForbiddenPathError, SymlinkEscapeError)
    assert callable(assert_contained_rika_dir) and callable(assert_contained_regular_file)
    assert _assert_contained_rika_dir is assert_contained_rika_dir
    assert _assert_contained_regular_file is assert_contained_regular_file
    assert all(
        callable(fn)
        for fn in (_is_within, _same_real, _is_link_or_junction, _norm_path, assert_contained_dir, assert_contained_file)
    )


def test_fs_safety_case_preservation_and_domain_uninit_messages(tmp_path: Path) -> None:
    from rika.fs_safety import SymlinkEscapeError, assert_contained_dir, assert_contained_file
    from rika.queries import assert_contained_rika_dir

    mixed_repo = tmp_path / "MixedCaseRepo"
    (mixed_repo / ".git").mkdir(parents=True)
    with pytest.raises(RoomNotInitializedError, match="Rika domain is not initialized"):
        resolve_repo_root(str(mixed_repo))
    with pytest.raises(RoomNotInitializedError, match="Rika domain is not initialized"):
        assert_contained_rika_dir(mixed_repo)

    rika_dir = mixed_repo / ".rika"
    rika_dir.mkdir()
    real_rika = assert_contained_dir(rika_dir, mixed_repo)
    assert real_rika is not None
    assert "MixedCaseRepo" in str(real_rika)

    cfg_file = rika_dir / "ConfigCase.toml"
    cfg_file.write_text("", encoding="utf-8")
    real_cfg = assert_contained_file(cfg_file, rika_dir)
    assert real_cfg is not None
    assert real_cfg.name == "ConfigCase.toml"

    # assert_contained_dir rejects a regular file and assert_contained_file rejects a directory
    plain_file = mixed_repo / "plain.txt"
    plain_file.write_text("hi", encoding="utf-8")
    with pytest.raises(SymlinkEscapeError):
        assert_contained_dir(plain_file, mixed_repo)

    nested_dir = rika_dir / "nested_dir"
    nested_dir.mkdir()
    with pytest.raises(SymlinkEscapeError):
        assert_contained_file(nested_dir, rika_dir)

    # Symlinked anchor allowed for assert_contained_dir, rejected for assert_contained_file
    sym_root = tmp_path / "sym_root"
    try:
        os.symlink(mixed_repo, sym_root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable on this Windows configuration")
    assert assert_contained_dir(sym_root / ".rika", sym_root) is not None
    sym_rika = tmp_path / "sym_rika"
    os.symlink(rika_dir, sym_rika, target_is_directory=True)
    with pytest.raises(SymlinkEscapeError):
        assert_contained_file(sym_rika / "ConfigCase.toml", sym_rika)


def test_queries_project_none_reported_model_and_zero_turns_on_config_drift(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        db.upsert_session(
            "agy", "s1", 1, 3, 0, str(repo), "OK", "2026-12-15T00:00:00Z",
            lease_token=tok, model="gemini-4-carbon-low", effort="low",
        )
        db.set_agent_health(
            "legacy_only", "READY", lease_token=tok,
            reported_model="Authorization: Bearer sk-leak-1234",
        )
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.finish_round(2, "COMPLETED", 2, tok, new_phase="CRITIQUE", current_round=2)

    # Simulate manual config.toml change without touching SQLite (updating existing [agents.agy] table, never duplicating it)
    import tomllib
    import tomli_w

    cfg_raw = tomllib.loads((repo / ".rika" / "config.toml").read_text(encoding="utf-8"))
    cfg_raw["agents"]["agy"]["model"] = "other"
    cfg_raw["agents"]["agy"]["effort"] = "high"
    (repo / ".rika" / "config.toml").write_text(tomli_w.dumps(cfg_raw), encoding="utf-8")

    mtime_before = (repo / ".rika" / "state.sqlite").stat().st_mtime_ns
    summary = read_room_summary(repo)
    hot = read_hot_context(repo)
    state = collect_room_state(repo)

    expected_agent_keys = {
        "name",
        "adapter",
        "enabled",
        "status",
        "turns",
        "cooldown_until",
        "last_error",
        "configured_model",
        "configured_effort",
        "reported_model",
        "configurable",
        "effort_options",
    }
    for payload in (summary, hot):
        for agent in payload["agents"]:
            assert set(agent) == expected_agent_keys
    for agent in state["agents"]:
        assert set(agent) == expected_agent_keys | {"is_running", "active_command", "total_turns"}

    agy = next(a for a in summary["agents"] if a["name"] == "agy")
    assert agy["configured_model"] == "other" and agy["configured_effort"] == "high"
    assert agy["reported_model"] is None and agy["turns"] == 0
    assert agy["configurable"] is True and "minimal" not in agy["effort_options"]

    legacy = next(a for a in summary["agents"] if a["name"] == "legacy_only")
    assert legacy["configurable"] is False and legacy["effort_options"] == []
    assert legacy["configured_model"] is None and legacy["configured_effort"] is None
    assert "sk-leak-1234" not in (legacy["reported_model"] or "")

    assert state["lease_active"] is False
    assert [r["round_no"] for r in state["rounds"]] == [1, 2]
    assert (repo / ".rika" / "state.sqlite").stat().st_mtime_ns == mtime_before

    with db.lease_session("active_check", os.getpid(), None):
        assert collect_room_state(repo)["lease_active"] is True


def test_prepare_domain_config_shares_containment_and_loads_config(tmp_path: Path) -> None:
    from rika.queries import prepare_domain_config

    repo = tmp_path / "repo"
    init_blackboard(repo)
    resolved, rika_dir, real_rika, db_path, cfg = prepare_domain_config(repo)
    assert resolved == repo
    assert rika_dir == repo / ".rika"
    assert real_rika.is_dir()
    assert db_path.name == "state.sqlite"
    assert "agy" in cfg.agents


def test_collect_room_state_projects_live_active_processes_and_ignores_dead_pids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.queries as queries_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    live_pid = os.getpid()
    db.register_process(live_pid, None, None, "agy.exe", "agy", "council", round_no=1)
    db.register_process(999999, None, None, "codex.exe", "codex", "council", round_no=1)
    monkeypatch.setattr(queries_mod, "_is_process_alive", lambda pid, ct: pid == live_pid)

    state = collect_room_state(repo)
    by_name = {a["name"]: a for a in state["agents"]}
    assert by_name["agy"]["is_running"] is True
    assert by_name["agy"]["active_command"] == "council"
    assert by_name["codex"]["is_running"] is False
    assert by_name["codex"]["active_command"] is None
    assert all("is_running" not in a for a in read_room_summary(repo)["agents"])
    assert all("is_running" not in a for a in read_hot_context(repo)["agents"])

    # Multiple active_processes rows for the same agent: newest live entry wins; dead newer entry is skipped.
    older_live_pid = 888001 if live_pid != 888001 else 888011
    newer_live_pid = 888002 if live_pid != 888002 else 888012
    dead_newest_pid = 888003 if live_pid != 888003 else 888013
    db.register_process(older_live_pid, None, None, "claude.exe", "claude", "council", round_no=1)
    db.register_process(newer_live_pid, None, None, "claude.exe", "claude", "critique", round_no=2)
    db.register_process(dead_newest_pid, None, None, "claude.exe", "claude", "bakeoff", round_no=3)
    with db.connect() as conn:
        conn.execute(
            "UPDATE active_processes SET started_at = '2026-12-16T00:00:01Z' WHERE pid = ?",
            (older_live_pid,),
        )
        conn.execute(
            "UPDATE active_processes SET started_at = '2026-12-16T00:00:02Z' WHERE pid = ?",
            (newer_live_pid,),
        )
        conn.execute(
            "UPDATE active_processes SET started_at = '2026-12-16T00:00:03Z' WHERE pid = ?",
            (dead_newest_pid,),
        )

    alive_pids = {live_pid, older_live_pid, newer_live_pid}
    monkeypatch.setattr(queries_mod, "_is_process_alive", lambda pid, ct: pid in alive_pids)
    state2 = collect_room_state(repo)
    by_name2 = {a["name"]: a for a in state2["agents"]}
    assert by_name2["claude"]["is_running"] is True
    assert by_name2["claude"]["active_command"] == "critique"


def test_collect_room_state_projects_monotonic_total_turns_without_affecting_summary_or_hot(
    tmp_path: Path,
) -> None:
    import tomllib
    import tomli_w

    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")

    with db.lease_session("test", os.getpid(), None) as tok:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "agy", "TURN_OK", "round 1 ok", lease_token=tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)

        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.log_event(2, "agy", "TURN_OK", "round 2 ok", lease_token=tok)
        db.finish_round(2, "COMPLETED", 2, tok, new_phase="CRITIQUE", current_round=2)

        # Bake-off TURN_OK plus non-TURN_OK events for agy
        db.log_event(None, "agy", "TURN_OK", "bakeoff ok", lease_token=tok)
        db.log_event(None, "agy", "BAKEOFF_CHECK", "bakeoff check", lease_token=tok)
        db.log_event(None, "agy", "TURN_ERROR", "turn error", lease_token=tok)

        # Codex has 1 TURN_OK, 1 BAKEOFF_CHECK, and an active session with turn_count=2
        db.log_event(1, "codex", "TURN_OK", "codex ok", lease_token=tok)
        db.log_event(None, "codex", "BAKEOFF_CHECK", "codex check", lease_token=tok)
        db.upsert_session(
            "codex",
            "codex-s1",
            1,
            2,
            0,
            str(repo),
            "OK",
            "2026-12-16T00:00:00Z",
            lease_token=tok,
            model="",
            effort="",
        )

        # System/empty authors must be excluded from per-agent total_turns
        db.log_event(None, "rika", "TURN_OK", "system", lease_token=tok)
        db.log_event(None, "", "TURN_OK", "empty author", lease_token=tok)

        # Simulate rika lock archiving active agy session so agy["turns"] == 0
        db.upsert_session(
            "agy",
            "agy-s1",
            1,
            2,
            0,
            str(repo),
            "OK",
            "2026-12-16T00:00:00Z",
            lease_token=tok,
            model="",
            effort="",
        )
        db.archive_session("agy", lease_token=tok)

    db_path = repo / ".rika" / "state.sqlite"
    mtime_before = db_path.stat().st_mtime_ns
    summary = read_room_summary(repo)
    hot = read_hot_context(repo)
    state = collect_room_state(repo)
    assert db_path.stat().st_mtime_ns == mtime_before

    for payload in (summary, hot):
        for agent in payload["agents"]:
            assert "total_turns" not in agent
            assert len(agent) == 12

    by_name = {a["name"]: a for a in state["agents"]}
    assert by_name["agy"]["turns"] == 0
    assert by_name["agy"]["total_turns"] == 3
    assert by_name["codex"]["turns"] == 2
    assert by_name["codex"]["total_turns"] == 2
    assert by_name["claude"]["turns"] == 0
    assert by_name["claude"]["total_turns"] == 0

    # Simulate config drift for codex without touching SQLite
    cfg_path = repo / ".rika" / "config.toml"
    cfg_raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_raw["agents"]["codex"]["model"] = "drifted-model"
    cfg_path.write_text(tomli_w.dumps(cfg_raw), encoding="utf-8")

    state_drifted = collect_room_state(repo)
    assert db_path.stat().st_mtime_ns == mtime_before
    by_name_drifted = {a["name"]: a for a in state_drifted["agents"]}
    assert by_name_drifted["codex"]["turns"] == 0
    assert by_name_drifted["codex"]["total_turns"] == 1


def test_read_swarm_state_and_task_diff_containment(tmp_path: Path) -> None:
    from rika.queries import read_swarm_state, read_swarm_task_diff

    # 1. Unmigrated v0.4 DB (without swarm_* tables) returns empty swarm snapshot without mutating DB
    v04_repo = tmp_path / "v04_repo"
    init_blackboard(v04_repo)
    v04_db_path = v04_repo / ".rika" / "state.sqlite"
    conn = sqlite3.connect(v04_db_path)
    try:
        for tbl in ("swarm_controls", "swarm_task_attempts", "swarm_tasks", "swarm_runs"):
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")
        conn.commit()
    finally:
        conn.close()

    mtime_v04_before = v04_db_path.stat().st_mtime_ns
    v04_state = read_swarm_state(v04_repo)
    assert v04_state == {
        "run": None,
        "tasks": [],
        "controls": [],
        "attempts": [],
        "board_md": "",
    }
    assert v04_db_path.stat().st_mtime_ns == mtime_v04_before

    conn = sqlite3.connect(v04_db_path)
    try:
        has_swarm = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'swarm_runs'"
        ).fetchone()
        assert has_swarm is None
    finally:
        conn.close()

    # collect_room_state() must still return exact 12 keys
    room_state = collect_room_state(v04_repo)
    assert set(room_state) == {
        "room",
        "quorum",
        "lease_active",
        "brief_md",
        "decisions_md",
        "manifest_md",
        "decisions",
        "agents",
        "rounds",
        "events",
        "artifacts",
        "worktrees",
    }

    # 2. Populated swarm run with decoded task/control fields, SWARM_BOARD.md redaction & symlink guard
    repo = tmp_path / "swarm_repo"
    init_blackboard(repo)
    db_path = repo / ".rika" / "state.sqlite"
    db = Database(db_path)
    run_id = "20261216T000000Z-sw1234"
    diff1_rel = f".rika/artifacts/swarm_{run_id}_t1_a1.diff"
    diff1_abs = repo / diff1_rel
    atomic_write_text(
        diff1_abs,
        "diff --git a/app.py b/app.py\n+API_KEY=sk-proj-diffsecret999\n+print('ok')\n",
    )

    with db.lease_session("swarm", os.getpid(), None) as tok:
        db.create_swarm_run(
            run_id=run_id,
            goal_md="Build feature Authorization: Bearer sk-live-goalsecret1234",
            base_branch="main",
            base_commit="abc1234",
            integration_branch=f"rika/swarm/{run_id}/integration",
            integration_worktree="/tmp/wt/integration",
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=3,
            review_plan=True,
            lease_token=tok,
        )
        tasks = db.upsert_swarm_tasks(
            run_id,
            new_tasks=[
                {
                    "task_key": "t1-auth",
                    "title": "Implement auth Bearer sk-live-titlesecret1234",
                    "description": "Use OPENAI_API_KEY=sk-live-descsecret1234",
                    "acceptance_criteria": ["pytest passes", "no sk-live-acsecret1234"],
                    "allowed_paths": ["src/auth.py", "tests/test_auth.py"],
                    "depends_on": [],
                    "priority": 10,
                },
                {
                    "task_key": "t2-missing-file",
                    "title": "Task with missing diff on disk",
                    "allowed_paths": ["src/missing.py"],
                    "depends_on": ["t1-auth"],
                },
                {
                    "task_key": "t3-bad-path",
                    "title": "Task with tampered diff path",
                    "allowed_paths": ["src/bad.py"],
                },
                {
                    "task_key": "t4-no-diff",
                    "title": "Task with no diff yet",
                    "allowed_paths": ["src/nodiff.py"],
                },
            ],
            updates=[],
            lease_token=tok,
        )
        t1_id = int(tasks[0]["id"])
        t2_id = int(tasks[1]["id"])
        t3_id = int(tasks[2]["id"])
        t4_id = int(tasks[3]["id"])

        att1_id = db.create_swarm_attempt(
            t1_id, run_id, 1, "agy", "abc1234", "/tmp/wt/t1_a1", lease_token=tok
        )
        db.finish_swarm_attempt(
            att1_id,
            lease_token=tok,
            outcome="REDO",
            tier1_status="FAILED",
            tier1_summary="Failed with Bearer sk-live-tier1secret1234",
            diff_path=diff1_rel,
        )
        # Subsequent RATE_LIMITED attempt with diff_path=None; also clear task.last_diff_path
        # to prove read_swarm_task_diff falls back to the latest non-null attempt diff_path.
        att2_id = db.create_swarm_attempt(
            t1_id, run_id, 2, "codex", "abc1234", "/tmp/wt/t1_a2", lease_token=tok
        )
        db.finish_swarm_attempt(
            att2_id,
            lease_token=tok,
            outcome="RATE_LIMITED",
            tier1_status="SKIPPED",
            diff_path=None,
        )
        db.update_swarm_task(
            t1_id,
            status="QUEUED",
            last_diff_path=None,
            last_feedback="Retry after OPENAI_API_KEY=sk-live-fbsecret1234",
            lease_token=tok,
        )
        db.update_swarm_task(
            t2_id,
            last_diff_path=f".rika/artifacts/swarm_{run_id}_t{t2_id}_a1.diff",
            lease_token=tok,
        )
        db.update_swarm_task(
            t3_id,
            last_diff_path="../outside_secret.diff",
            lease_token=tok,
        )
        db.record_applied_swarm_control(
            run_id,
            "INJECT",
            task_id=t1_id,
            payload={"note": "Bearer sk-live-ctrlsecret1234", "task_key": "t1-auth"},
            lease_token=tok,
        )

    atomic_write_text(
        repo / ".rika" / "SWARM_BOARD.md",
        "# Swarm Board\n\nToken: Bearer sk-live-boardsecret1234\n",
    )

    mtime_before = db_path.stat().st_mtime_ns
    sw_state = read_swarm_state(repo)
    assert db_path.stat().st_mtime_ns == mtime_before
    assert set(sw_state) == {"run", "tasks", "controls", "attempts", "board_md"}
    assert sw_state["run"] is not None
    assert sw_state["run"]["id"] == run_id
    assert "sk-live-goalsecret1234" not in sw_state["run"]["goal_md"]
    assert "sk-live-boardsecret1234" not in sw_state["board_md"]
    assert "[REDACTED]" in sw_state["board_md"]

    t1_state = next(t for t in sw_state["tasks"] if t["id"] == t1_id)
    assert t1_state["acceptance_criteria"] == ["pytest passes", "no [REDACTED]"]
    assert t1_state["allowed_paths"] == ["src/auth.py", "tests/test_auth.py"]
    assert t1_state["depends_on"] == []
    assert "sk-live-titlesecret1234" not in t1_state["title"]
    assert "sk-live-descsecret1234" not in t1_state["description"]
    assert "sk-live-fbsecret1234" not in (t1_state["last_feedback"] or "")

    assert len(sw_state["controls"]) == 1
    assert sw_state["controls"][0]["payload"]["task_key"] == "t1-auth"
    assert "sk-live-ctrlsecret1234" not in sw_state["controls"][0]["payload"]["note"]
    assert len(sw_state["attempts"]) == 2
    assert "sk-live-tier1secret1234" not in (sw_state["attempts"][0]["tier1_summary"] or "")

    # 3. read_swarm_task_diff resolves latest valid non-null attempt diff even after RATE_LIMITED
    diff_res = read_swarm_task_diff(repo, t1_id)
    assert set(diff_res) == {
        "task_id",
        "path",
        "offset",
        "total_chars",
        "returned_chars",
        "truncated",
        "next_offset",
        "content",
    }
    assert diff_res["task_id"] == t1_id
    assert diff_res["path"] == diff1_rel
    assert "sk-proj-diffsecret999" not in diff_res["content"]
    assert "[REDACTED]" in diff_res["content"]
    assert diff_res["returned_chars"] == len(diff_res["content"])
    assert diff_res["truncated"] is False
    assert diff_res["next_offset"] is None

    diff_slice = read_swarm_task_diff(repo, t1_id, offset=5, max_chars=6)
    assert diff_slice["offset"] == 5
    assert diff_slice["returned_chars"] == 6
    assert diff_slice["truncated"] is True
    assert diff_slice["next_offset"] == 11

    # Validation & missing errors -> QueryError / ArtifactNotFoundError / ForbiddenPathError
    for bad_task_id in (0, -1, True, False, "1"):
        with pytest.raises(InvalidQueryParamError):
            read_swarm_task_diff(repo, bad_task_id)  # type: ignore[arg-type]

    with pytest.raises(ArtifactNotFoundError):
        read_swarm_task_diff(repo, 9999)
    with pytest.raises(ArtifactNotFoundError):
        read_swarm_task_diff(repo, t4_id)
    with pytest.raises(ArtifactNotFoundError):
        read_swarm_task_diff(repo, t2_id)
    with pytest.raises(ForbiddenPathError):
        read_swarm_task_diff(repo, t3_id)

    for bad_rel in (
        ".rika/artifacts/./swarm_run1_t1_a1.diff",
        ".rika/artifacts/../secret.diff",
        ".rika/artifacts/swarm_run..1_t1_a1.diff",
        "Xrika/artifacts/swarm_run1_t1_a1.diff",
        ".rika\\artifacts\\swarm_run1_t1_a1.diff",
    ):
        with db.lease_session("swarm", os.getpid(), None) as tok:
            db.update_swarm_task(t3_id, last_diff_path=bad_rel, lease_token=tok)
        with pytest.raises(ForbiddenPathError):
            read_swarm_task_diff(repo, t3_id)

    # Symlink containment for SWARM_BOARD.md and swarm diff files under .rika/artifacts/
    _create_probe_symlinks_or_skip(tmp_path)
    outside = tmp_path / "outside_leak.txt"
    outside.write_text("SECRET=leak\n", encoding="utf-8")

    board_path = repo / ".rika" / "SWARM_BOARD.md"
    board_path.unlink()
    os.symlink(outside, board_path)
    with pytest.raises(ForbiddenPathError):
        read_swarm_state(repo)
    board_path.unlink()
    atomic_write_text(board_path, "# Swarm Board\n")

    diff1_abs.unlink()
    os.symlink(outside, diff1_abs)
    with pytest.raises(ForbiddenPathError):
        read_swarm_task_diff(repo, t1_id)


def test_consistent_ui_bundle_and_read_memory_state(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.proc import get_process_create_time
    from rika.queries import _read_consistent_ui_bundle, collect_room_state, read_memory_state, read_swarm_state

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(kind="convention", title="C1", body="B1", path_prefixes=["*"], lease_token=token)
    db.release_lease(token)

    assert len(collect_room_state(tmp_path)) == 12
    assert len(read_swarm_state(tmp_path)) == 5
    mem_state = read_memory_state(tmp_path)
    assert mem_state["count"] == 1 and mem_state["enabled"] is True
    room, swarm = _read_consistent_ui_bundle(tmp_path)
    assert len(room) == 12 and len(swarm) == 5


def test_check_swarm_phase_compatibility_checks_running_rounds_without_swarm_runs_table(
    tmp_path: Path,
) -> None:
    from rika.db import Database
    from rika.proc import get_process_create_time
    from rika.queries import QueryError, check_swarm_phase_compatibility

    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("council", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        db.create_round(1, 1, "COUNCIL", quorum_required=2, lease_token=token)
        with db.connect() as conn:
            conn.execute("DROP TABLE IF EXISTS swarm_runs")
            conn.commit()
        with pytest.raises(QueryError, match="RUNNING"):
            check_swarm_phase_compatibility(db, command="swarm")
    finally:
        db.release_lease(token)

    # Verify swarm command also blocked by RUNNING and uncleaned PAUSED swarm_runs
    db2 = Database(tmp_path / "state2.sqlite")
    db2.init_schema()
    db2.ensure_default_room()
    tok2 = db2.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        db2.create_swarm_run(
            run_id="r_blk",
            goal_md="g",
            base_branch="main",
            base_commit="c0",
            integration_branch="rika/swarm/r_blk/integration",
            integration_worktree=str(tmp_path),
            orchestrator_agent="agy",
            verifier_agent="codex",
            max_total_workers=1,
            review_plan=False,
            lease_token=tok2,
        )
        with pytest.raises(QueryError, match="RUNNING"):
            check_swarm_phase_compatibility(db2, command="swarm")
        db2.update_swarm_run("r_blk", status="PAUSED", lease_token=tok2)
        with pytest.raises(QueryError, match="PAUSED"):
            check_swarm_phase_compatibility(db2, command="swarm")
        db2.update_swarm_run("r_blk", cleaned_at="2026-12-17T00:00:00Z", lease_token=tok2)
        check_swarm_phase_compatibility(db2, command="swarm")
    finally:
        db2.release_lease(tok2)


def test_read_swarm_config_and_preserved_contract_keys(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.queries import collect_room_state, read_swarm_config, read_swarm_state

    init_blackboard(tmp_path)
    cfg = read_swarm_config(tmp_path)
    assert cfg["orchestrator_agent"] == "agy"
    assert cfg["verifier_agent"] == "codex"
    assert cfg["max_concurrent_per_cli"] == 1
    assert cfg["max_total_workers"] == 3
    assert cfg["test_parallel"] is False
    assert len(collect_room_state(tmp_path)) == 12
    assert len(read_swarm_state(tmp_path)) == 5



