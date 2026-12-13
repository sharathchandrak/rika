"""Tests for canonical decision locking, archive rollover, and editor template."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from rika.blackboard import format_decisions_doc, init_blackboard
from rika.db import Database
from rika.lock import (
    LockError,
    LockResult,
    launch_editor_for_lock,
    parse_lock_edit_template,
    parse_supersedes_id,
    run_lock,
)
from rika.proc import get_process_create_time


def _init_council_completed_room(
    repo_root: Path,
    *,
    decisions_max_chars: int = 4000,
) -> Database:
    rika_dir = init_blackboard(repo_root)
    if decisions_max_chars != 4000:
        cfg_text = (rika_dir / "config.toml").read_text(encoding="utf-8")
        cfg_text = cfg_text.replace(
            "decisions_max_chars = 4000",
            f"decisions_max_chars = {decisions_max_chars}",
        )
        (rika_dir / "config.toml").write_text(cfg_text, encoding="utf-8")

    db = Database(rika_dir / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.create_round(1, 1, "COUNCIL", 1, tok)
        db.upsert_session(
            agent_name="codex",
            cli_session_id="sess-codex-1",
            last_seen_seq=1,
            turn_count=1,
            decisions_rev=0,
            cwd=str(repo_root),
            last_turn_status="OK",
            last_turn_at="2026-12-13T00:00:00Z",
            lease_token=tok,
        )
        db.finish_round(
            1,
            "COMPLETED",
            1,
            tok,
            new_phase="COUNCIL",
            current_round=1,
        )
    finally:
        db.release_lease(tok)
    return db


def test_lock_commits_regenerates_decisions_md_and_rolls_over_archive(
    tmp_path: Path,
) -> None:
    db = _init_council_completed_room(tmp_path, decisions_max_chars=380)

    res1 = run_lock(
        tmp_path,
        title="Use SQLite WAL",
        body="A" * 120,
    )
    assert isinstance(res1, LockResult)
    assert res1.decision_id == 1
    assert res1.decisions_rev == 1
    assert res1.phase == "LOCKED"
    assert res1.decisions_md_path == tmp_path / ".rika" / "DECISIONS.md"

    # Active sessions should have been archived on lock
    assert db.get_active_session("codex") is None

    # Second decision referencing D-1 via lowercase d-1
    res2 = run_lock(
        tmp_path,
        title="Adopt WAL with busy_timeout",
        body="B" * 120,
        supersedes="d-1",
    )
    assert res2.decision_id == 2
    assert res2.decisions_rev == 2
    assert res2.phase == "LOCKED"

    # Third decision triggers archive rollover over decisions_max_chars=380
    res3 = run_lock(
        tmp_path,
        title="Lock deterministic brief compiler",
        body="C" * 120,
        supersedes="2",
    )
    assert res3.decision_id == 3
    assert res3.decisions_rev == 3

    decisions_md = res3.decisions_md_path.read_text(encoding="utf-8")
    assert len(decisions_md) <= 380
    assert "[archived]" in decisions_md
    assert "D-3: Lock deterministic brief compiler (SUPERSEDES D-2)" in decisions_md

    archive_path = tmp_path / ".rika" / "archive" / "decisions_archive.md"
    assert archive_path.is_file()
    archive_md = archive_path.read_text(encoding="utf-8")
    assert "# Archived Decisions" in archive_md
    assert "D-1: Use SQLite WAL" in archive_md
    assert "A" * 120 in archive_md

    room = db.get_room()
    assert room["phase"] == "LOCKED"
    assert room["decisions_rev"] == 3

    # Lease must be released
    with db.connect() as conn:
        lease_row = conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone()
    assert lease_row is None


def test_lock_rejects_oversized_single_decision_without_touching_archive_and_supports_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _init_council_completed_room(tmp_path, decisions_max_chars=250)

    oversized_body = "X" * 300
    probe_len = len(
        format_decisions_doc(
            [
                {
                    "id": 9999,
                    "title": "Too Big",
                    "body": oversized_body,
                    "supersedes_id": None,
                    "locked_at": "2026-12-13T00:00:00Z",
                }
            ]
        )
    )
    assert probe_len > 250

    with pytest.raises(LockError, match="decisions_max_chars"):
        run_lock(tmp_path, title="Too Big", body=oversized_body)

    archive_path = tmp_path / ".rika" / "archive" / "decisions_archive.md"
    assert not archive_path.exists()
    assert db.list_decisions() == []
    room = db.get_room()
    assert room["phase"] == "COUNCIL"
    assert room["decisions_rev"] == 0

    # Lock an initial decision so edit mode can test supersedes
    first = run_lock(tmp_path, title="Base Decision", body="Initial rationale.")
    assert first.decision_id == 1

    captured_templates: list[str] = []

    def _fake_editor(initial_content: str) -> str:
        captured_templates.append(initial_content)
        return (
            "title: Revised Decision\n"
            "supersedes_id: D-1\n"
            "---\n"
            "Part one.\n\n"
            "---\n\n"
            "Part two after horizontal rule.\n"
        )

    monkeypatch.setattr("rika.lock.launch_editor_for_lock", _fake_editor)
    edited_res = run_lock(
        tmp_path,
        title="Draft Title",
        body="Draft body",
        supersedes="D-1",
        edit=True,
    )
    assert len(captured_templates) == 1
    assert "title: Draft Title" in captured_templates[0]
    assert "supersedes_id: D-1" in captured_templates[0]
    assert "Draft body" in captured_templates[0]

    assert edited_res.decision_id == 2
    assert edited_res.decisions_rev == 2
    decisions = db.list_decisions()
    assert len(decisions) == 2
    assert decisions[1]["title"] == "Revised Decision"
    assert decisions[1]["supersedes_id"] == 1
    assert "---" in decisions[1]["body"]
    assert "Part two after horizontal rule." in decisions[1]["body"]


def test_launch_editor_windows_shlex_preserves_backslashes_and_closes_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", r'"C:\Tools\My Editor\ed.exe" --wait')
    monkeypatch.setattr("rika.lock.shutil.which", lambda exe: exe)

    seen_argv: list[list[str]] = []
    created_paths: list[Path] = []

    def _fake_run(argv: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        assert check is True
        seen_argv.append(argv)
        tmp_file = Path(argv[-1])
        created_paths.append(tmp_file)
        assert tmp_file.suffix == ".md"
        assert tmp_file.read_text(encoding="utf-8") == "initial template\n"
        tmp_file.write_text("edited content\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("rika.lock.subprocess.run", _fake_run)

    result = launch_editor_for_lock("initial template\n")
    assert result == "edited content\n"
    assert len(seen_argv) == 1
    assert seen_argv[0][0] == r"C:\Tools\My Editor\ed.exe"
    assert seen_argv[0][1] == "--wait"
    assert not created_paths[0].exists()


def test_launch_editor_wraps_subprocess_error_and_cleans_temp_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "fake-editor")
    monkeypatch.setattr("rika.lock.shutil.which", lambda exe: exe)

    created_paths: list[Path] = []

    def _boom(argv: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        created_paths.append(Path(argv[-1]))
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr("rika.lock.subprocess.run", _boom)

    with pytest.raises(LockError, match="Editor command failed"):
        launch_editor_for_lock("template")

    assert len(created_paths) == 1
    assert not created_paths[0].exists()


def test_lock_validates_phase_before_opening_editor_and_validates_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Uninitialized room
    with pytest.raises(LockError, match="not initialized"):
        run_lock(tmp_path, title="T", body="B")

    # Initialized room in INIT phase must reject before opening editor
    init_blackboard(tmp_path)
    editor_called = False

    def _should_not_run(_: str) -> str:
        nonlocal editor_called
        editor_called = True
        return ""

    monkeypatch.setattr("rika.lock.launch_editor_for_lock", _should_not_run)
    with pytest.raises(LockError, match="INIT"):
        run_lock(tmp_path, edit=True)
    assert editor_called is False

    # Move to COUNCIL and test pre-editor validation + non-edit validation + missing supersedes
    db = _init_council_completed_room(tmp_path / "council_repo")
    with pytest.raises(LockError, match="Invalid supersedes"):
        run_lock(tmp_path / "council_repo", supersedes="D-0", edit=True)
    with pytest.raises(LockError, match="newlines"):
        run_lock(tmp_path / "council_repo", title="bad\ntitle", edit=True)
    assert editor_called is False

    with pytest.raises(LockError, match="title"):
        run_lock(tmp_path / "council_repo", title="   ", body="Body")
    with pytest.raises(LockError, match="body"):
        run_lock(tmp_path / "council_repo", title="Title", body="   ")
    with pytest.raises(LockError, match="newlines"):
        run_lock(tmp_path / "council_repo", title="Bad\rTitle", body="Body")
    with pytest.raises(LockError, match="D-999"):
        run_lock(tmp_path / "council_repo", title="Title", body="Body", supersedes="D-999")
    with db.connect() as conn:
        assert conn.execute("SELECT * FROM leases WHERE room_id = 'default'").fetchone() is None


def test_launch_editor_visual_precedence_and_invalid_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VISUAL", "my-visual-editor")
    monkeypatch.setenv("EDITOR", "ignored-editor")
    monkeypatch.setattr("rika.lock.shutil.which", lambda exe: f"/usr/bin/{exe}")

    seen_argv: list[list[str]] = []

    def _fake_run(argv: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        seen_argv.append(argv)
        Path(argv[-1]).write_text("from visual\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("rika.lock.subprocess.run", _fake_run)
    assert launch_editor_for_lock("seed\n") == "from visual\n"
    assert seen_argv[0][0] == "/usr/bin/my-visual-editor"

    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", '""')
    with pytest.raises(LockError, match="empty"):
        launch_editor_for_lock("seed\n")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("EDITOR", '"unclosed')
    with pytest.raises(LockError, match="Invalid editor command"):
        launch_editor_for_lock("seed\n")


def test_parse_helpers_and_secret_redaction(tmp_path: Path) -> None:
    assert parse_supersedes_id(None) is None
    assert parse_supersedes_id("") is None
    assert parse_supersedes_id("   ") is None
    assert parse_supersedes_id("1") == 1
    assert parse_supersedes_id("D-1") == 1
    assert parse_supersedes_id(" d-42 ") == 42

    for bad in ("0", "D-0", "-1", "D--1", "abc", "D-abc", "D-1 extra"):
        with pytest.raises(LockError):
            parse_supersedes_id(bad)

    title, sup_id, body = parse_lock_edit_template(
        "title:   Pick Postgres  \r\n"
        "supersedes_id: d-3\r\n"
        "---\r\n"
        "First line\r\n"
        "---\r\n"
        "Second line\r\n"
    )
    assert title == "Pick Postgres"
    assert sup_id == 3
    assert body == "First line\n---\nSecond line"

    for bad_tpl in (
        "title: No separator\nsupersedes_id:\nbody",
        "title:   \nsupersedes_id:\n---\nBody",
        "supersedes_id:\n---\nBody without title",
        "title: Good\nsupersedes_id:\n---\n   \n",
        "title: Line1\nLine2\nsupersedes_id:\n---\nBody",
    ):
        with pytest.raises(LockError):
            parse_lock_edit_template(bad_tpl)

    db = _init_council_completed_room(tmp_path)
    res = run_lock(
        tmp_path,
        title="Rotate key sk-live-secret1234",
        body="GITHUB_TOKEN=ghp_1234567890abcdef",
    )
    decisions = db.list_decisions()
    assert len(decisions) == 1
    assert "sk-live-secret1234" not in decisions[0]["title"]
    assert "ghp_1234567890abcdef" not in decisions[0]["body"]
    assert "[REDACTED]" in decisions[0]["title"]
    assert "[REDACTED]" in decisions[0]["body"]
    md_text = res.decisions_md_path.read_text(encoding="utf-8")
    assert "sk-live-secret1234" not in md_text
    assert "ghp_1234567890abcdef" not in md_text


def test_lock_edit_tolerates_utf8_bom_in_template_and_editor_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    title, sup_id, body = parse_lock_edit_template(
        "\ufefftitle: BOM Title\r\n"
        "supersedes_id:\r\n"
        "---\r\n"
        "BOM body content\r\n"
    )
    assert title == "BOM Title"
    assert sup_id is None
    assert body == "BOM body content"

    db = _init_council_completed_room(tmp_path)
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "bom-editor")
    monkeypatch.setattr("rika.lock.shutil.which", lambda exe: exe)

    def _fake_run(argv: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        assert check is True
        Path(argv[-1]).write_bytes(
            b"\xef\xbb\xbf"
            + (
                "title: Notepad BOM Decision\r\n"
                "supersedes_id:\r\n"
                "---\r\n"
                "Saved with BOM.\r\n"
            ).encode("utf-8")
        )
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("rika.lock.subprocess.run", _fake_run)
    res = run_lock(tmp_path, edit=True)
    assert res.decision_id == 1
    decisions = db.list_decisions()
    assert decisions[0]["title"] == "Notepad BOM Decision"
    assert decisions[0]["body"] == "Saved with BOM."

