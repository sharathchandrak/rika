"""Tests for Rika pre/post READ_ONLY workspace cleanliness snapshot & guard."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from rika.cleanliness import (
    CleanlinessError,
    capture_cleanliness_snapshot,
    verify_cleanliness_unchanged,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return proc.stdout


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Rika Test")
    _git(repo, "config", "user.email", "rika-test@example.com")


def test_cleanliness_detects_modified_already_dirty_file_hash(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    tracked = repo / "tracked.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    other = repo / "other.py"
    other.write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", "tracked.py", "other.py")
    _git(repo, "commit", "-m", "init")

    # Make tracked.py dirty in working tree (first status line begins with " M ")
    # and add an untracked file.
    tracked.write_text("x = 10\n", encoding="utf-8")
    untracked = repo / "untracked.txt"
    untracked.write_text("hello\n", encoding="utf-8")

    before = capture_cleanliness_snapshot(repo)
    assert before.is_git_repo is True
    assert " M tracked.py" in before.git_status_lines
    assert "?? untracked.txt" in before.git_status_lines
    assert "tracked.py" in before.worktree_hashes
    assert "untracked.txt" in before.worktree_hashes
    assert verify_cleanliness_unchanged(before, repo) == []

    # Mutate already-dirty tracked.py while keeping porcelain status line identical
    tracked.write_text("x = 999\n", encoding="utf-8")
    drift = verify_cleanliness_unchanged(before, repo)
    assert drift
    assert any("tracked.py" in item for item in drift)

    # Restore tracked.py, then mutate untracked.txt -> still detected
    tracked.write_text("x = 10\n", encoding="utf-8")
    assert verify_cleanliness_unchanged(before, repo) == []

    untracked.write_text("tampered\n", encoding="utf-8")
    drift_untracked = verify_cleanliness_unchanged(before, repo)
    assert drift_untracked
    assert any("untracked.txt" in item for item in drift_untracked)


def test_cleanliness_detects_rika_mutation_ignores_sqlite_and_handles_non_git_dir(
    tmp_path: Path,
) -> None:
    # 1) Git repo with .rika/BRIEF.md and .rika/state.sqlite*
    repo = tmp_path / "git_repo"
    _init_git_repo(repo)
    (repo / "README.md").write_text("# Rika\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")

    rika_dir = repo / ".rika"
    rika_dir.mkdir()
    (rika_dir / "BRIEF.md").write_text("# Brief\n", encoding="utf-8")
    (rika_dir / "state.sqlite").write_bytes(b"sqlite-main-v1")
    (rika_dir / "state.sqlite-wal").write_bytes(b"sqlite-wal-v1")
    (rika_dir / "state.sqlite-shm").write_bytes(b"sqlite-shm-v1")

    before = capture_cleanliness_snapshot(repo, include_rika=True)
    assert "BRIEF.md" in before.rika_hashes
    assert all("state.sqlite" not in key for key in before.rika_hashes)

    # Modifying state.sqlite* during READ_ONLY rounds must be ignored
    (rika_dir / "state.sqlite").write_bytes(b"sqlite-main-v2-heartbeat")
    (rika_dir / "state.sqlite-wal").write_bytes(b"sqlite-wal-v2-heartbeat")
    (rika_dir / "state.sqlite-shm").write_bytes(b"sqlite-shm-v2-heartbeat")
    assert verify_cleanliness_unchanged(before, repo, include_rika=True) == []

    # Dropping a rogue file inside .rika/artifacts/ must be detected
    artifacts_dir = rika_dir / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / "rogue.md").write_text("rogue write\n", encoding="utf-8")
    drift_rika = verify_cleanliness_unchanged(before, repo, include_rika=True)
    assert drift_rika
    assert any("rogue.md" in item for item in drift_rika)

    # When include_rika=False, .rika changes are ignored
    before_no_rika = capture_cleanliness_snapshot(repo, include_rika=False)
    assert before_no_rika.rika_hashes == {}
    (artifacts_dir / "another.md").write_text("ignored\n", encoding="utf-8")
    assert verify_cleanliness_unchanged(before_no_rika, repo, include_rika=False) == []

    # 2) Non-git directory
    nongit = tmp_path / "nongit"
    nongit.mkdir()
    app_file = nongit / "app.py"
    app_file.write_text("print('hi')\n", encoding="utf-8")
    venv_dir = nongit / ".venv"
    venv_dir.mkdir()
    (venv_dir / "ignored.py").write_text("x = 1\n", encoding="utf-8")
    pycache_dir = nongit / "__pycache__"
    pycache_dir.mkdir()
    (pycache_dir / "app.pyc").write_bytes(b"\x00\x01")

    nongit_before = capture_cleanliness_snapshot(nongit)
    assert nongit_before.is_git_repo is False
    assert "app.py" in nongit_before.worktree_hashes
    assert not any(".venv" in k or "__pycache__" in k for k in nongit_before.worktree_hashes)
    assert verify_cleanliness_unchanged(nongit_before, nongit) == []

    # Ignored dirs can change without drift
    (venv_dir / "ignored.py").write_text("x = 2\n", encoding="utf-8")
    assert verify_cleanliness_unchanged(nongit_before, nongit) == []

    # Regular file mutation is detected
    app_file.write_text("print('mutated')\n", encoding="utf-8")
    drift_nongit = verify_cleanliness_unchanged(nongit_before, nongit)
    assert drift_nongit
    assert any("app.py" in item for item in drift_nongit)


def test_cleanliness_handles_renamed_porcelain_lines(tmp_path: Path) -> None:
    repo = tmp_path / "rename_repo"
    _init_git_repo(repo)
    old_file = repo / "old_name.py"
    old_file.write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "old_name.py")
    _git(repo, "commit", "-m", "add old_name")

    _git(repo, "mv", "old_name.py", "new_name.py")
    before = capture_cleanliness_snapshot(repo)
    assert any("->" in line for line in before.git_status_lines)
    assert "new_name.py" in before.worktree_hashes
    assert verify_cleanliness_unchanged(before, repo) == []

    (repo / "new_name.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    drift = verify_cleanliness_unchanged(before, repo)
    assert drift
    assert any("new_name.py" in item for item in drift)


def test_cleanliness_subdir_of_git_repo_uses_nongit_walk(tmp_path: Path) -> None:
    repo = tmp_path / "parent_repo"
    _init_git_repo(repo)
    sub = repo / "sub"
    sub.mkdir()
    sub_file = sub / "module.py"
    sub_file.write_text("a = 1\n", encoding="utf-8")
    _git(repo, "add", "sub/module.py")
    _git(repo, "commit", "-m", "init")

    before = capture_cleanliness_snapshot(sub)
    assert before.is_git_repo is False
    assert "module.py" in before.worktree_hashes

    sub_file.write_text("a = 2\n", encoding="utf-8")
    drift = verify_cleanliness_unchanged(before, sub)
    assert drift
    assert any("module.py" in item for item in drift)


def test_cleanliness_raises_when_git_fails_inside_git_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "broken_repo"
    repo.mkdir()
    (repo / ".git").mkdir()

    def _fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=128, stdout="", stderr="fatal: bad object HEAD"
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(CleanlinessError):
        capture_cleanliness_snapshot(repo)


def test_cleanliness_non_git_when_git_binary_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nongit = tmp_path / "no_git_bin"
    nongit.mkdir()
    (nongit / "notes.txt").write_text("hello\n", encoding="utf-8")

    def _missing_git(*args, **kwargs):
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(subprocess, "run", _missing_git)
    snap = capture_cleanliness_snapshot(nongit)
    assert snap.is_git_repo is False
    assert "notes.txt" in snap.worktree_hashes
