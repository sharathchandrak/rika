"""Tests for Rika blackboard storage, staging paths, and secret redaction."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest

from rika.blackboard import (
    atomic_write_text,
    build_manifest_entries,
    collect_round_manifest_entries,
    compute_repo_hash,
    ensure_gitignore,
    format_decisions_doc,
    get_staging_root,
    get_worktree_root,
    init_blackboard,
    project_decisions_md,
    redact_secrets,
    render_decisions_md,
    render_manifest_md,
)
from rika.db import Database


def test_redact_secrets_masks_tokens_keys_and_env() -> None:
    raw = (
        "Authorization: Bearer sk-proj-abc1234567890\n"
        "X-Header: Bearer standalone-secret-token-xyz\n"
        "AWS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n"
        "GITHUB_TOKEN=ghp_1234567890abcdef\n"
        "OPENAI_API_KEY=\"sk-live-secret987654\"\n"
        "export DB_PASSWORD='hunter2password'\n"
        "JWT_SECRET=supersecretvalue\n"
        "-----BEGIN PRIVATE KEY-----\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC\n"
        "-----END PRIVATE KEY-----\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "abc123\n"
        "-----END RSA PRIVATE KEY-----\n"
        "safe_line = sort_key = lambda x: x\n"
    )
    redacted = redact_secrets(raw)

    for secret in (
        "sk-proj-abc1234567890",
        "standalone-secret-token-xyz",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_1234567890abcdef",
        "sk-live-secret987654",
        "hunter2password",
        "supersecretvalue",
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC",
        "abc123",
    ):
        assert secret not in redacted

    assert "[REDACTED]" in redacted
    assert "GITHUB_TOKEN=[REDACTED]" in redacted
    assert "OPENAI_API_KEY=[REDACTED]" in redacted
    assert "export DB_PASSWORD=[REDACTED]" in redacted
    assert "JWT_SECRET=[REDACTED]" in redacted
    assert "safe_line = sort_key = lambda x: x" in redacted

    from rika.blackboard import _UNCLOSED_ENV_QUOTE_RE, _redact_non_pem_segment

    unclosed_with_trailing = _redact_non_pem_segment('OPENAI_KEY="[REDACTED] real_secret\n')
    assert "real_secret" not in unclosed_with_trailing
    assert unclosed_with_trailing == "OPENAI_KEY=[REDACTED]\n"

    already_redacted_unclosed = _redact_non_pem_segment('OPENAI_KEY="[REDACTED]\n')
    assert "[REDACTED]" in already_redacted_unclosed
    assert _UNCLOSED_ENV_QUOTE_RE.search('OPENAI_KEY="[REDACTED]\n') is None
    assert _redact_non_pem_segment("OPENAI_KEY=[REDACTED]\n") == "OPENAI_KEY=[REDACTED]\n"


def test_atomic_write_text_uses_lf_and_cleans_up_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "nested" / "file.md"
    atomic_write_text(target, "line1\nline2\n")
    assert target.read_bytes() == b"line1\nline2\n"

    # Overwrite cleanly
    atomic_write_text(target, "updated\n")
    assert target.read_bytes() == b"updated\n"

    # Simulated failure during os.replace leaves no temp file and preserves existing content
    def _boom(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError, match="simulated replace failure"):
        atomic_write_text(target, "corrupted\n")

    assert target.read_bytes() == b"updated\n"
    leftover = [p for p in target.parent.iterdir() if p.name != "file.md"]
    assert leftover == []


def test_compute_repo_hash_and_get_staging_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "MyRepo"
    repo.mkdir()
    expected_norm = os.path.normcase(os.path.realpath(repo))
    expected_hash = hashlib.sha256(expected_norm.encode("utf-8")).hexdigest()[:16]

    assert compute_repo_hash(repo) == expected_hash
    assert len(expected_hash) == 16

    cache_dir = tmp_path / "cache_root"
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))

    staging_root = get_staging_root(repo)
    assert staging_root == cache_dir / "rika" / "runs" / expected_hash
    assert staging_root.is_dir()


def test_ensure_gitignore_is_idempotent_and_preserves_existing(tmp_path: Path) -> None:
    added1 = ensure_gitignore(tmp_path)
    added2 = ensure_gitignore(tmp_path)
    assert set(added1) == {".rika/", ".worktrees/", "*.sqlite*"}
    assert added2 == []

    # Existing .gitignore without trailing newline and with one entry already present
    repo2 = tmp_path / "repo2"
    repo2.mkdir()
    (repo2 / ".gitignore").write_text("node_modules/\n.rika/", encoding="utf-8")
    added3 = ensure_gitignore(repo2)
    assert added3 == [".worktrees/", "*.sqlite*"]
    lines = (repo2 / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines == ["node_modules/", ".rika/", ".worktrees/", "*.sqlite*"]
    assert ensure_gitignore(repo2) == []


def test_render_decisions_md_under_budget_does_not_write_archive(tmp_path: Path) -> None:
    archive_path = tmp_path / "archive" / "decisions_archive.md"
    decisions = [
        {
            "id": 1,
            "title": "Use SQLite WAL",
            "body": "Single local database for state.",
            "supersedes_id": None,
            "locked_at": "2026-12-13T10:00:00Z",
        },
        {
            "id": 2,
            "title": "Use SQLite WAL + Lease",
            "body": "Add advisory room lease.",
            "supersedes_id": 1,
            "locked_at": "2026-12-13T10:05:00Z",
        },
    ]
    rendered = render_decisions_md(decisions, max_chars=4000, archive_path=archive_path)
    assert "### D-1: Use SQLite WAL" in rendered
    assert "### D-2: Use SQLite WAL + Lease (SUPERSEDES D-1)" in rendered
    assert "Single local database for state." in rendered
    assert "Add advisory room lease." in rendered
    assert "[archived]" not in rendered
    assert not archive_path.exists()


def test_render_decisions_md_rolls_over_superseded_then_oldest_to_archive(
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "archive" / "decisions_archive.md"
    decisions = [
        {
            "id": 1,
            "title": "First Active",
            "body": "Body one " + ("A" * 80),
            "supersedes_id": None,
            "locked_at": "2026-12-13T10:00:00Z",
        },
        {
            "id": 2,
            "title": "Superseded Choice",
            "body": "Body two " + ("B" * 80),
            "supersedes_id": None,
            "locked_at": "2026-12-13T10:01:00Z",
        },
        {
            "id": 3,
            "title": "Replacement Choice",
            "body": "Body three " + ("C" * 80),
            "supersedes_id": 2,
            "locked_at": "2026-12-13T10:02:00Z",
        },
        {
            "id": 4,
            "title": "Newest Active",
            "body": "Body four " + ("D" * 80),
            "supersedes_id": None,
            "locked_at": "2026-12-13T10:03:00Z",
        },
    ]
    # Budget that only requires archiving 1 decision should archive superseded D-2 before active D-1
    rendered_one = render_decisions_md(decisions, max_chars=550, archive_path=archive_path)
    assert len(rendered_one) <= 550
    assert "D-2: Superseded Choice [archived]" in rendered_one
    assert "### D-1: First Active" in rendered_one
    assert "Body one" in rendered_one
    assert "Body two" not in rendered_one

    # Tighter budget forces both superseded D-2 and oldest active D-1 to archive
    rendered = render_decisions_md(decisions, max_chars=450, archive_path=archive_path)

    assert len(rendered) <= 450
    assert "D-2: Superseded Choice [archived]" in rendered
    assert "D-1: First Active [archived]" in rendered
    assert "### D-3: Replacement Choice (SUPERSEDES D-2)" in rendered
    assert "### D-4: Newest Active" in rendered
    assert "Body two" not in rendered
    assert "Body one" not in rendered

    assert archive_path.is_file()
    archived_text = archive_path.read_text(encoding="utf-8")
    assert "### D-1: First Active" in archived_text
    assert "Body one" in archived_text
    assert "### D-2: Superseded Choice" in archived_text
    assert "Body two" in archived_text
    assert "Body three" not in archived_text
    assert "Body four" not in archived_text


def test_render_manifest_md_drops_oldest_entries_from_index_zero() -> None:
    entries = [
        "r1_agy: .rika/artifacts/r1_agy.md",
        "r1_codex: .rika/artifacts/r1_codex.md",
        "r2_agy: .rika/artifacts/r2_agy.md",
        "r2_claude: .rika/artifacts/r2_claude.md",
    ]
    full = render_manifest_md(entries, max_chars=1200)
    assert all(entry in full for entry in entries)

    trimmed = render_manifest_md(entries, max_chars=100)
    assert len(trimmed) <= 100
    assert "r1_agy" not in trimmed
    assert "r1_codex" not in trimmed
    assert "r2_claude: .rika/artifacts/r2_claude.md" in trimmed


def test_init_blackboard_creates_layout_and_is_idempotent(tmp_path: Path) -> None:
    rika_dir = init_blackboard(tmp_path)
    assert rika_dir == tmp_path / ".rika"
    assert (rika_dir / "state.sqlite").exists()
    assert (rika_dir / "config.toml").exists()
    assert (rika_dir / "BRIEF.md").exists()
    assert (rika_dir / "DECISIONS.md").exists()
    assert (rika_dir / "MANIFEST.md").exists()
    for sub in ("archive", "deltas", "artifacts"):
        assert (rika_dir / sub).is_dir()

    gitignore_lines = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".rika/" in gitignore_lines
    assert ".worktrees/" in gitignore_lines
    assert "*.sqlite*" in gitignore_lines

    db = Database(rika_dir / "state.sqlite")
    room = db.get_room("default")
    assert room["phase"] == "INIT"
    assert room["status"] == "IDLE"

    # Second call preserves existing BRIEF.md, DECISIONS.md, MANIFEST.md, and config.toml
    (rika_dir / "BRIEF.md").write_text("custom brief\n", encoding="utf-8")
    (rika_dir / "DECISIONS.md").write_text("custom decisions\n", encoding="utf-8")
    (rika_dir / "MANIFEST.md").write_text("custom manifest\n", encoding="utf-8")
    (rika_dir / "config.toml").write_text("# custom\n", encoding="utf-8")

    init_blackboard(tmp_path)
    assert (rika_dir / "BRIEF.md").read_text(encoding="utf-8") == "custom brief\n"
    assert (rika_dir / "DECISIONS.md").read_text(encoding="utf-8") == "custom decisions\n"
    assert (rika_dir / "MANIFEST.md").read_text(encoding="utf-8") == "custom manifest\n"
    assert (rika_dir / "config.toml").read_text(encoding="utf-8") == "# custom\n"


def test_format_decisions_doc_measures_without_archiving_or_truncating(tmp_path: Path) -> None:
    doc = format_decisions_doc(
        [
            {
                "id": 1,
                "title": "Big",
                "body": "x" * 5000,
                "supersedes_id": None,
                "locked_at": "2026-12-13T00:00:00Z",
            }
        ]
    )
    assert len(doc) > 5000
    assert "[archived]" not in doc


def test_get_worktree_root_and_manifest_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("LOCALAPPDATA", str(cache))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))

    wt_root = get_worktree_root(repo, "   ")
    assert wt_root.is_dir()
    assert not wt_root.is_relative_to(repo)
    assert wt_root.name == compute_repo_hash(repo)

    with pytest.raises(ValueError, match="outside"):
        get_worktree_root(repo, str(repo / ".worktrees"))
    with pytest.raises(ValueError, match="outside"):
        get_worktree_root(repo, ".rika/wt")
    with pytest.raises(ValueError, match="outside"):
        get_worktree_root(repo, ".")

    outside_rel = get_worktree_root(repo, "../external_worktrees")
    assert outside_rel.is_dir()
    assert not outside_rel.is_relative_to(repo)
    assert outside_rel.parent == (tmp_path / "external_worktrees").resolve()

    rika_dir = repo / ".rika"
    (rika_dir / "artifacts").mkdir(parents=True)
    (rika_dir / "artifacts" / "r1_agy.md").write_text("ok", encoding="utf-8")
    (rika_dir / "artifacts" / "r2_codex.md").write_text("ok2", encoding="utf-8")
    assert collect_round_manifest_entries(rika_dir, max_round=1) == [
        ".rika/artifacts/r1_agy.md"
    ]
    assert build_manifest_entries(
        rika_dir,
        max_round=1,
        active_diff_paths=[".rika/artifacts/bakeoff_1_agy.diff"],
    ) == [".rika/artifacts/r1_agy.md", ".rika/artifacts/bakeoff_1_agy.diff"]


def test_redact_secrets_linear_on_repeated_unclosed_pem_headers() -> None:
    import time

    payload = "-----BEGIN PRIVATE KEY-----\nMIIEvQbodyline\n" * 5000
    t0 = time.monotonic()
    redacted = redact_secrets(payload)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5
    assert "BEGIN PRIVATE KEY" not in redacted
    assert "[REDACTED]" in redacted
    valid = (
        "-----BEGIN RSA PRIVATE KEY-----\nsecret1\n-----END RSA PRIVATE KEY-----\n"
        "-----BEGIN EC PRIVATE KEY-----\nsecret2\n-----END EC PRIVATE KEY-----\n"
    )
    out = redact_secrets(valid)
    assert "secret1" not in out and "secret2" not in out


def test_project_decisions_md_matches_render_without_writing_archive(
    tmp_path: Path,
) -> None:
    decisions = [
        {
            "id": i,
            "title": f"Decision {i}",
            "body": "B" * 600,
            "supersedes_id": None,
            "locked_at": "2026-12-14T00:00:00Z",
        }
        for i in range(1, 5)
    ]
    archive_path = tmp_path / "decisions_archive.md"
    projected = project_decisions_md(decisions, max_chars=900)
    assert not archive_path.exists()
    rendered = render_decisions_md(decisions, max_chars=900, archive_path=archive_path)
    assert projected == rendered


def test_starter_brief_placeholder_detection_and_model_cache_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.blackboard import STARTER_BRIEF, get_model_cache_path, is_placeholder_brief

    assert STARTER_BRIEF == "# Brief\n\n"
    for stub in ("", "   \n", "\ufeff# Brief\n\n", "  \ufeff# Brief\n", "## brief:", "# BRIEF   \r\n", "#Brief"):
        assert is_placeholder_brief(stub) is True
    for real_brief in ("# Brief\nAdd caching.", "# Task Brief\nBuild UI", "Design auth"):
        assert is_placeholder_brief(real_brief) is False

    cache_dir = tmp_path / "cache_root"
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    assert get_model_cache_path() == cache_dir / "rika" / "model_cache.json"


def test_init_blackboard_containment_preflight_and_gitignore_symlink(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database, LeaseError
    from rika.fs_safety import SymlinkEscapeError
    from rika.proc import get_process_create_time

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / ".gitignore").symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks require privilege")

    with pytest.raises(SymlinkEscapeError):
        init_blackboard(repo)
    assert not (repo / ".rika").exists()

    repo2 = tmp_path / "repo2"
    repo2.mkdir()
    rika_dir = init_blackboard(repo2)
    assert not (rika_dir / "MEMORY.md").exists()
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("council", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    with pytest.raises(LeaseError):
        init_blackboard(repo2)
    db.release_lease(token)

    # Symlinked .rika/MEMORY.md or state.sqlite-wal is caught by preflight
    (rika_dir / "MEMORY.md").symlink_to(outside)
    with pytest.raises(SymlinkEscapeError):
        init_blackboard(repo2)
    (rika_dir / "MEMORY.md").unlink()
    (rika_dir / "state.sqlite-wal").symlink_to(outside)
    with pytest.raises(SymlinkEscapeError):
        init_blackboard(repo2)
    (rika_dir / "state.sqlite-wal").unlink()


def test_streaming_secret_redactor_boundaries_and_unclosed_pem() -> None:
    from rika.blackboard import StreamingSecretRedactor

    r = StreamingSecretRedactor()
    assert r.feed("token=sk-") == ""
    out2 = r.feed("1234567890abcdef\nOPENAI_KEY=\"supersecretvalue\n")
    assert "sk-1234567890abcdef" not in out2
    assert "OPENAI_KEY=[REDACTED]" in out2
    assert "supersecretvalue" not in out2

    big = r.feed(("x" * 65_540) + "-----BEGIN RSA PRIV")
    assert len(big) == 65_540
    assert "... [truncated]" not in big
    rest = r.feed("ATE KEY-----\nSECRET_KEY_BODY_MATERIAL\n")
    assert "SECRET_KEY_BODY_MATERIAL" not in rest
    flushed = r.flush()
    assert "SECRET_KEY_BODY_MATERIAL" not in flushed
    assert "PRIVATE KEY" not in flushed


def test_streaming_secret_redactor_64kib_truncation_and_discard_until_newline() -> None:
    from rika.blackboard import StreamingSecretRedactor

    # 1) Non-PEM >= 65_536 overflow emits " ... [truncated]", discards until "\n", then emits "\n".
    r = StreamingSecretRedactor()
    overflow = r.feed("a" * 65_536)
    assert overflow == ("a" * 65_536) + " ... [truncated]"
    assert r._discard_until_newline is True
    assert r.feed("discarded_chunk_with_secret_sk-1234567890") == ""
    after_nl = r.feed("more_discarded\nnext_line Bearer mysecret99\n")
    assert after_nl == "\nnext_line Bearer [REDACTED]\n"
    assert r._discard_until_newline is False
    assert "discarded" not in after_nl
    assert "mysecret99" not in after_nl
    assert r.flush() == ""

    # 2) flush() returns "\n" and resets _discard_until_newline when still active.
    r2 = StreamingSecretRedactor()
    trunc = r2.feed("b" * 70_000)
    assert trunc.endswith(" ... [truncated]")
    assert r2._discard_until_newline is True
    assert r2.feed("ignored_without_newline") == ""
    assert r2.flush() == "\n"
    assert r2._discard_until_newline is False
    assert r2._buf == ""
    assert r2._in_pem is False
    assert r2.feed("clean\n") == "clean\n"


def test_streaming_secret_redactor_multi_pem_split_dashes_flush_and_multiword_tokens() -> None:
    from rika.blackboard import StreamingSecretRedactor

    # 1) Multi-PEM closed blocks on the same line: BEGIN..END..safe..BEGIN..END
    r_multi = StreamingSecretRedactor()
    multi_out = r_multi.feed(
        "pre -----BEGIN PRIVATE KEY-----body1-----END PRIVATE KEY-----"
        " safe_mid "
        "-----BEGIN RSA PRIVATE KEY-----body2-----END RSA PRIVATE KEY----- post\n"
    )
    assert multi_out == "pre [REDACTED] safe_mid [REDACTED] post\n"
    assert r_multi.flush() == ""

    # 2) Multi-PEM ending in unclosed BEGIN: BEGIN..END..BEGIN
    r_unclosed_second = StreamingSecretRedactor()
    out_unclosed = r_unclosed_second.feed(
        "ok1 -----BEGIN PRIVATE KEY-----b1-----END PRIVATE KEY-----"
        " safe_between "
        "-----BEGIN EC PRIVATE KEY-----UNCLOSED_BODY_1\n"
    )
    assert out_unclosed == "ok1 [REDACTED] safe_between [REDACTED]"
    assert r_unclosed_second.feed("UNCLOSED_BODY_2\n") == ""
    assert r_unclosed_second.flush() == ""

    # 3) Trailing "-----" and 1..4 "-" dash-only split-opener sentinels at >= 64 KiB boundary
    for sentinel, rest_opener in (
        ("-----", "BEGIN PRIVATE KEY-----\nSECRET_SENTINEL_5\n"),
        ("----", "-BEGIN PRIVATE KEY-----\nSECRET_SENTINEL_4\n"),
        ("---", "--BEGIN PRIVATE KEY-----\nSECRET_SENTINEL_3\n"),
        ("-", "----BEGIN PRIVATE KEY-----\nSECRET_SENTINEL_1\n"),
    ):
        r_dash = StreamingSecretRedactor()
        head = r_dash.feed(("y" * 65_540) + sentinel)
        assert head == "y" * 65_540
        tail = r_dash.feed(rest_opener)
        assert tail == "[REDACTED]"
        assert "SECRET_SENTINEL" not in tail
        assert r_dash.flush() == ""

    # 4) flush() on _in_pem tail containing END + trailing secret
    r_flush_end = StreamingSecretRedactor()
    assert r_flush_end.feed("-----BEGIN PRIVATE KEY-----\nKEY_BODY\n") == "[REDACTED]"
    assert r_flush_end.feed("MORE_BODY-----END PRIVATE KEY----- Authorization: Bearer tok_flush_secret") == ""
    flushed_end = r_flush_end.flush()
    assert flushed_end == " Authorization: Bearer [REDACTED]"
    assert "tok_flush_secret" not in flushed_end
    assert "KEY_BODY" not in flushed_end

    # 5) flush() on unclosed PEM without trailing "\n" (both single-chunk and already _in_pem)
    r_unclosed_noln = StreamingSecretRedactor()
    assert r_unclosed_noln.feed("hdr -----BEGIN PRIVATE KEY-----BODY_NO_NL") == ""
    assert r_unclosed_noln.flush() == "hdr [REDACTED]"

    r_in_pem_noln = StreamingSecretRedactor()
    assert r_in_pem_noln.feed("-----BEGIN PRIVATE KEY-----\n") == "[REDACTED]"
    assert r_in_pem_noln.feed("BODY_NO_NL") == ""
    assert r_in_pem_noln.flush() == ""

    # 6) Multi-word tokens split across chunks
    r_auth = StreamingSecretRedactor()
    assert r_auth.feed("Authorization: Bea") == ""
    assert r_auth.feed("rer super_") == ""
    assert r_auth.feed("secret_value\nBearer ") == "Authorization: Bearer [REDACTED]\n"
    assert r_auth.feed("another_tok_99\n") == "Bearer [REDACTED]\n"




