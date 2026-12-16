"""Tests for Rika authenticated 127.0.0.1 Starlette + SSE UI server."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from starlette.applications import Starlette

from rika.bakeoff import BakeoffCandidateResult, BakeoffRunSummary, CleanSummary
from rika.blackboard import atomic_write_text, get_staging_root, init_blackboard
from rika.db import Database, LeaseError, ReadOnlyDatabase
from rika.lock import run_lock
from rika.orchestrator import RoundRunSummary
from rika.proc import get_process_create_time


@pytest.fixture(autouse=True)
def _isolate_ui_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    cache_root = tmp_path / "_rika_cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_root))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    return cache_root


def _setup_cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    return cache_dir


def _init_council_room(repo: Path) -> tuple[Database, int, int]:
    """Initialize a Rika room in COUNCIL phase with artifact and worktrees."""
    init_blackboard(repo)
    rika_dir = repo / ".rika"
    atomic_write_text(rika_dir / "BRIEF.md", "# Task Brief\n\nBuild Rika UI.\n")
    atomic_write_text(rika_dir / "artifacts" / "r1_agy.md", "Proposal from agy.\n")

    db = Database(rika_dir / "state.sqlite")
    lease = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.create_round(1, 1, "COUNCIL", 2, lease)
        db.finish_round(1, "COMPLETED", 2, lease, new_phase="COUNCIL", current_round=1)
        db.set_agent_health("agy", "READY", lease_token=lease)
        db.upsert_session(
            "agy",
            cli_session_id="sess-1",
            last_seen_seq=0,
            turn_count=1,
            decisions_rev=0,
            cwd=str(repo),
            last_turn_status="OK",
            last_turn_at="2026-12-13T12:00:00Z",
            lease_token=lease,
        )

        # Create PASSED and CLEANED worktrees + diffs.
        wt_passed = db.create_worktree(
            run_id="20261213T120000Z-abc123",
            agent_name="agy",
            branch_name="rika/20261213T120000Z-abc123/agy",
            path=str(repo.parent / "wt_agy"),
            base_commit="deadbeef",
            lease_token=lease,
        )
        db.update_worktree_result(
            wt_passed, "PASSED", 0, "test_cmd: PASS", lease_token=lease
        )
        atomic_write_text(
            rika_dir / "artifacts" / "bakeoff_20261213T120000Z-abc123_agy.diff",
            "diff --git a/app.py b/app.py\n+ok = True\n",
        )

        wt_cleaned = db.create_worktree(
            run_id="20261213T110000Z-old999",
            agent_name="codex",
            branch_name="rika/20261213T110000Z-old999/codex",
            path=str(repo.parent / "wt_codex"),
            base_commit="deadbeef",
            lease_token=lease,
        )
        db.mark_worktree_cleaned(wt_cleaned, lease_token=lease)
        atomic_write_text(
            rika_dir / "artifacts" / "bakeoff_20261213T110000Z-old999_codex.diff",
            "diff --git a/old.py b/old.py\n",
        )
    finally:
        db.release_lease(lease)

    return db, wt_passed, wt_cleaned


def _assert_security_headers(headers: httpx.Headers) -> None:
    assert headers.get("content-security-policy") == (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("referrer-policy") == "no-referrer"


def _asgi_request(
    app: Starlette,
    method: str,
    path: str,
    *,
    base_url: str = "http://127.0.0.1:43210",
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    content: bytes | str | None = None,
    json_body: Any = None,
    follow_redirects: bool = False,
) -> httpx.Response:
    async def _run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url=base_url,
            cookies=cookies,
            follow_redirects=follow_redirects,
            trust_env=False,
        ) as client:
            if json_body is not None:
                return await client.request(
                    method, path, headers=headers, json=json_body
                )
            return await client.request(
                method, path, headers=headers, content=content
            )

    return anyio.run(_run)


def test_ui_security_host_auth_precedence_csrf_csp_and_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _, wt_passed, wt_cleaned = _init_council_room(repo)

    # Create a symlink escape inside .rika/artifacts if platform permits.
    escape_link = repo / ".rika" / "artifacts" / "r1_escape.md"
    symlink_created = False
    try:
        os.symlink(repo / ".rika" / "config.toml", escape_link)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    from rika.ui_server import create_ui_app

    app, launch_token, bearer_token = create_ui_app(repo, bound_port=43210)
    assert isinstance(app, Starlette)
    assert launch_token and bearer_token and launch_token != bearer_token

    # 1) Forged Host header rejected with 403 across all route classes + security headers present.
    for method, target in (
        ("GET", f"/auth?token={launch_token}"),
        ("GET", "/api/state"),
        ("GET", "/static/index.html"),
        ("GET", "/"),
        ("POST", "/api/lock"),
        ("GET", "/nonexistent"),
    ):
        resp = _asgi_request(
            app, method, target, headers={"Host": "evil.example:43210"}
        )
        assert resp.status_code == 403, f"Expected 403 for forged Host on {method} {target}"
        _assert_security_headers(resp.headers)

    # 2) Unauthenticated requests return 401 with security headers.
    for method, target in (
        ("GET", "/api/state"),
        ("GET", "/"),
        ("GET", "/static/index.html"),
        ("POST", "/api/lock"),
        ("GET", "/api/stream?once=1"),
        ("GET", "/nonexistent"),
    ):
        resp = _asgi_request(app, method, target)
        assert resp.status_code == 401
        _assert_security_headers(resp.headers)

    # 3) Bad/missing launch token returns 401 without consuming valid launch_token.
    for bad_auth in ("/auth", "/auth?token=wrong-token"):
        resp = _asgi_request(app, "GET", bad_auth)
        assert resp.status_code == 401
        assert resp.headers.get("cache-control") == "no-store"
        _assert_security_headers(resp.headers)

    # 4) Valid /auth?token=<launch_token> sets HttpOnly; SameSite=Strict; Path=/ cookie and 303 -> /.
    auth_resp = _asgi_request(app, "GET", f"/auth?token={launch_token}")
    assert auth_resp.status_code == 303
    assert auth_resp.headers.get("location") == "/"
    assert auth_resp.headers.get("cache-control") == "no-store"
    _assert_security_headers(auth_resp.headers)
    set_cookie = auth_resp.headers.get("set-cookie", "")
    assert "rika_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie
    assert "Path=/" in set_cookie
    session_cookie = auth_resp.cookies.get("rika_session")
    assert session_cookie

    # 5) Replaying consumed launch_token returns 401.
    replay_resp = _asgi_request(app, "GET", f"/auth?token={launch_token}")
    assert replay_resp.status_code == 401
    assert replay_resp.headers.get("cache-control") == "no-store"
    _assert_security_headers(replay_resp.headers)

    # 6) Valid session cookie can read /api/state and returns full wire contract.
    state_resp = _asgi_request(
        app, "GET", "/api/state", cookies={"rika_session": session_cookie}
    )
    assert state_resp.status_code == 200
    _assert_security_headers(state_resp.headers)
    state_data = state_resp.json()
    assert state_data["room"]["phase"] == "COUNCIL"
    assert state_data["quorum"] == {"min_quorum": 2, "effective_quorum": 2}
    assert "Build Rika UI." in state_data["brief_md"]
    assert isinstance(state_data["decisions"], list)
    assert isinstance(state_data["rounds"], list) and len(state_data["rounds"]) == 1
    assert isinstance(state_data["events"], list)
    assert any(
        a["round_no"] == 1 and a["agent_name"] == "agy"
        for a in state_data["artifacts"]
    )
    agy_agent = next(a for a in state_data["agents"] if a["name"] == "agy")
    assert agy_agent["turns"] == 1
    assert agy_agent["status"] == "READY"
    wt_by_id = {w["id"]: w for w in state_data["worktrees"]}
    assert wt_by_id[wt_passed]["has_diff"] is True
    assert wt_by_id[wt_passed]["diff_path"] == ".rika/artifacts/bakeoff_20261213T120000Z-abc123_agy.diff"
    assert wt_by_id[wt_cleaned]["has_diff"] is False
    assert wt_by_id[wt_cleaned]["diff_path"] is None

    # 7) Invalid Authorization header WITH valid session cookie returns 401 (no cookie fallback).
    for bad_hdr in ("Bearer wrong", "Basic dXNlcjpwYXNz", "Bearer"):
        bad_auth_resp = _asgi_request(
            app,
            "GET",
            "/api/state",
            headers={"Authorization": bad_hdr},
            cookies={"rika_session": session_cookie},
        )
        assert bad_auth_resp.status_code == 401
        _assert_security_headers(bad_auth_resp.headers)

    # 8) Cookie POST mutations require BOTH Origin == http://127.0.0.1:43210 AND Sec-Fetch-Site == same-origin.
    lock_payload = {"title": "Use SQLite WAL", "body": "Keep WAL mode."}
    for bad_csrf_headers in (
        {},
        {"Sec-Fetch-Site": "same-origin"},
        {"Origin": "http://127.0.0.1:43210"},
        {"Origin": "http://evil.example:43210", "Sec-Fetch-Site": "same-origin"},
        {"Origin": "http://127.0.0.1:43210", "Sec-Fetch-Site": "cross-site"},
    ):
        csrf_resp = _asgi_request(
            app,
            "POST",
            "/api/lock",
            headers=bad_csrf_headers,
            cookies={"rika_session": session_cookie},
            json_body=lock_payload,
        )
        assert csrf_resp.status_code == 403
        _assert_security_headers(csrf_resp.headers)

    # Matching Origin + Sec-Fetch-Site succeeds with cookie.
    ok_cookie_post = _asgi_request(
        app,
        "POST",
        "/api/lock",
        headers={
            "Origin": "http://127.0.0.1:43210",
            "Sec-Fetch-Site": "same-origin",
        },
        cookies={"rika_session": session_cookie},
        json_body=lock_payload,
    )
    assert ok_cookie_post.status_code == 200
    _assert_security_headers(ok_cookie_post.headers)
    assert ok_cookie_post.json()["decision_id"] == 1
    assert ok_cookie_post.json()["phase"] == "LOCKED"

    # 9) Cookie GET /api/stream?once=1 requires Sec-Fetch-Site == same-origin (and matching Origin if present).
    for bad_sse_headers in (
        {},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://evil.example:43210"},
    ):
        sse_rej = _asgi_request(
            app,
            "GET",
            "/api/stream?once=1",
            headers=bad_sse_headers,
            cookies={"rika_session": session_cookie},
        )
        assert sse_rej.status_code == 403
        _assert_security_headers(sse_rej.headers)

    sse_ok = _asgi_request(
        app,
        "GET",
        "/api/stream?once=1",
        headers={"Sec-Fetch-Site": "same-origin"},
        cookies={"rika_session": session_cookie},
    )
    assert sse_ok.status_code == 200
    _assert_security_headers(sse_ok.headers)

    # 10) Authorization: Bearer <bearer_token> succeeds on POST without Origin or Sec-Fetch-Site.
    bearer_post = _asgi_request(
        app,
        "POST",
        "/api/lock",
        headers={"Authorization": f"Bearer {bearer_token}"},
        json_body={"title": "Refine WAL", "body": "Supersedes D-1.", "supersedes": 1},
    )
    assert bearer_post.status_code == 200
    assert bearer_post.json()["decision_id"] == 2
    assert isinstance(bearer_post.json()["decisions_md_path"], str)

    # 11) Path traversal & unregistered/missing/cleaned artifacts/worktrees rejected.
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}
    for bad_art in (
        "/api/artifacts/1/..%2Fconfig.toml",
        "/api/artifacts/1/../../config.toml",
        "/api/artifacts/0/agy",
        "/api/artifacts/1/agy.md",
        "/api/artifacts/1/missing_agent",
    ):
        r = _asgi_request(app, "GET", bad_art, headers=bearer_hdr)
        assert r.status_code in (400, 403, 404), f"Unexpected {r.status_code} for {bad_art}"
        _assert_security_headers(r.headers)

    if symlink_created:
        sym_resp = _asgi_request(app, "GET", "/api/artifacts/1/escape", headers=bearer_hdr)
        assert sym_resp.status_code in (400, 403, 404)
        _assert_security_headers(sym_resp.headers)

    ok_art = _asgi_request(app, "GET", "/api/artifacts/1/agy", headers=bearer_hdr)
    assert ok_art.status_code == 200
    assert ok_art.headers["content-type"].startswith("text/plain")
    assert "Proposal from agy." in ok_art.text
    _assert_security_headers(ok_art.headers)

    assert _asgi_request(app, "GET", "/api/worktrees/999/diff", headers=bearer_hdr).status_code == 404
    assert _asgi_request(app, "GET", f"/api/worktrees/{wt_cleaned}/diff", headers=bearer_hdr).status_code == 404
    ok_diff = _asgi_request(app, "GET", f"/api/worktrees/{wt_passed}/diff", headers=bearer_hdr)
    assert ok_diff.status_code == 200
    assert ok_diff.headers["content-type"].startswith("text/plain")
    assert "+ok = True" in ok_diff.text

    # 404 and 405 also carry security headers.
    r404 = _asgi_request(app, "GET", "/api/unknown", headers=bearer_hdr)
    assert r404.status_code == 404
    _assert_security_headers(r404.headers)
    r405 = _asgi_request(app, "DELETE", "/api/state", headers=bearer_hdr)
    assert r405.status_code == 405
    _assert_security_headers(r405.headers)


def test_ui_static_serving_and_symlink_escape_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_council_room(repo)

    static_dir = tmp_path / "static_assets"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text("<!doctype html><html><body>Rika</body></html>", encoding="utf-8")
    (static_dir / "styles.css").write_text("body { margin: 0; }\n", encoding="utf-8")

    symlink_created = False
    escape_static = static_dir / "leak.txt"
    try:
        os.symlink(repo / ".rika" / "config.toml", escape_static)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    import rika.ui_server as ui_server

    monkeypatch.setattr(ui_server, "_resolve_static_dir", lambda: static_dir)
    app, _, bearer_token = ui_server.create_ui_app(repo, bound_port=43212)
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    root_resp = _asgi_request(
        app, "GET", "/", base_url="http://127.0.0.1:43212", headers=bearer_hdr
    )
    assert root_resp.status_code == 200
    assert "Rika" in root_resp.text
    _assert_security_headers(root_resp.headers)

    css_resp = _asgi_request(
        app,
        "GET",
        "/static/styles.css",
        base_url="http://127.0.0.1:43212",
        headers=bearer_hdr,
    )
    assert css_resp.status_code == 200
    assert "margin: 0" in css_resp.text
    _assert_security_headers(css_resp.headers)

    trav_static = _asgi_request(
        app,
        "GET",
        "/static/..%2Frepo/.rika/config.toml",
        base_url="http://127.0.0.1:43212",
        headers=bearer_hdr,
    )
    assert trav_static.status_code in (400, 403, 404)
    _assert_security_headers(trav_static.headers)

    if symlink_created:
        sym_static = _asgi_request(
            app,
            "GET",
            "/static/leak.txt",
            base_url="http://127.0.0.1:43212",
            headers=bearer_hdr,
        )
        assert sym_static.status_code in (403, 404)
        _assert_security_headers(sym_static.headers)


def test_ui_post_validation_lease_409_and_dataclass_serialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    init_blackboard(repo)
    atomic_write_text(repo / ".rika" / "BRIEF.md", "Initial task\n")

    import rika.ui_server as ui_server

    app, _, bearer_token = ui_server.create_ui_app(repo, bound_port=43211)
    auth_hdr = {"Authorization": f"Bearer {bearer_token}"}

    # Invalid JSON / non-dict JSON / boolean supersedes -> 400.
    bad_json = _asgi_request(
        app,
        "POST",
        "/api/lock",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        content=b"{bad",
    )
    assert bad_json.status_code == 400
    non_dict = _asgi_request(
        app,
        "POST",
        "/api/lock",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body=["not-a-dict"],
    )
    assert non_dict.status_code == 400
    bool_sup = _asgi_request(
        app,
        "POST",
        "/api/lock",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body={"title": "T", "body": "B", "supersedes": True},
    )
    assert bool_sup.status_code == 400

    # Empty POST body treated as {} -> run_council called with task=None, allow_partial=False.
    calls: list[tuple[str, Any]] = []

    def _fake_council(repo_root: Path, task: str | None = None, *, allow_partial: bool = False) -> RoundRunSummary:
        calls.append(("council", (repo_root, task, allow_partial)))
        return RoundRunSummary(
            round_no=1,
            attempt_no=1,
            mode="COUNCIL",
            status="COMPLETED",
            succeeded_agents=["agy", "codex"],
            failed_agents=[],
            skipped_agents=[],
            delta_path=repo_root / ".rika" / "deltas" / "r1_delta.md",
            warnings=[],
        )

    def _fake_critique(repo_root: Path, *, fresh: bool = False, allow_partial: bool = False) -> RoundRunSummary:
        calls.append(("critique", (fresh, allow_partial)))
        return RoundRunSummary(
            round_no=2,
            attempt_no=1,
            mode="CRITIQUE",
            status="COMPLETED",
            succeeded_agents=["agy"],
            failed_agents=[],
            skipped_agents=[],
            delta_path=None,
            warnings=[],
        )

    def _fake_retry(repo_root: Path, *, force: bool = False) -> RoundRunSummary:
        calls.append(("retry", force))
        return RoundRunSummary(
            round_no=2,
            attempt_no=2,
            mode="CRITIQUE",
            status="COMPLETED",
            succeeded_agents=["agy", "codex"],
            failed_agents=[],
            skipped_agents=[],
            delta_path=repo_root / ".rika" / "deltas" / "r2_delta.md",
            warnings=[],
        )

    def _fake_bakeoff(repo_root: Path, spec: str | None = None, *, allow_dirty: bool = False) -> BakeoffRunSummary:
        calls.append(("bakeoff", (spec, allow_dirty)))
        return BakeoffRunSummary(
            run_id="run-1",
            base_commit="abc123",
            results=[
                BakeoffCandidateResult(
                    agent_name="agy",
                    worktree_id=1,
                    branch_name="rika/run-1/agy",
                    worktree_path=tmp_path / "wt" / "agy",
                    status="PASSED",
                    check_exit_code=0,
                    diff_path=repo_root / ".rika" / "artifacts" / "bakeoff_run-1_agy.diff",
                    check_summary="PASS",
                )
            ],
            warnings=[],
        )

    def _fake_clean(repo_root: Path, *, clean_all: bool = False) -> CleanSummary:
        calls.append(("clean", clean_all))
        return CleanSummary(
            removed_worktrees=1,
            removed_branches=1,
            pruned_logs=2,
            warnings=[],
        )

    monkeypatch.setattr(ui_server, "run_council", _fake_council)
    monkeypatch.setattr(ui_server, "run_critique", _fake_critique)
    monkeypatch.setattr(ui_server, "run_retry", _fake_retry)
    monkeypatch.setattr(ui_server, "run_bakeoff", _fake_bakeoff)
    monkeypatch.setattr(ui_server, "run_clean", _fake_clean)

    r_council = _asgi_request(
        app,
        "POST",
        "/api/council",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        content=b"",
    )
    assert r_council.status_code == 200
    assert r_council.json()["delta_path"] == str(repo / ".rika" / "deltas" / "r1_delta.md")

    r_critique = _asgi_request(
        app,
        "POST",
        "/api/critique",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body={"fresh": True, "allow_partial": True},
    )
    assert r_critique.status_code == 200
    assert r_critique.json()["delta_path"] is None

    r_retry = _asgi_request(
        app,
        "POST",
        "/api/retry",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body={"force": True},
    )
    assert r_retry.status_code == 200

    r_bakeoff = _asgi_request(
        app,
        "POST",
        "/api/bakeoff",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body={"spec": "Add flag", "allow_dirty": True},
    )
    assert r_bakeoff.status_code == 200
    assert r_bakeoff.json()["results"][0]["worktree_path"] == str(tmp_path / "wt" / "agy")

    r_clean = _asgi_request(
        app,
        "POST",
        "/api/clean",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        json_body={"all": True},
    )
    assert r_clean.status_code == 200
    assert r_clean.json()["pruned_logs"] == 2
    assert calls == [
        ("council", (repo, None, False)),
        ("critique", (True, True)),
        ("retry", True),
        ("bakeoff", ("Add flag", True)),
        ("clean", True),
    ]

    # LeaseError (direct or __cause__) returns 409; non-lease error returns 400.
    def _lease_conflict(*args: Any, **kwargs: Any) -> Any:
        try:
            raise LeaseError("Room already leased")
        except LeaseError as exc:
            raise ui_server.OrchestrationError("Could not acquire lease") from exc

    monkeypatch.setattr(ui_server, "run_council", _lease_conflict)
    r_conflict = _asgi_request(
        app,
        "POST",
        "/api/council",
        base_url="http://127.0.0.1:43211",
        headers=auth_hdr,
        content=b"",
    )
    assert r_conflict.status_code == 409

    # Real run_lock conflict against live DB lease -> 409.
    db = Database(repo / ".rika" / "state.sqlite")
    held = db.acquire_lease("cli", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.create_round(1, 1, "COUNCIL", 2, held)
        db.finish_round(1, "COMPLETED", 2, held, new_phase="COUNCIL", current_round=1)
        r_lock_conflict = _asgi_request(
            app,
            "POST",
            "/api/lock",
            base_url="http://127.0.0.1:43211",
            headers=auth_hdr,
            json_body={"title": "Blocked", "body": "Lease held"},
        )
        assert r_lock_conflict.status_code == 409
    finally:
        db.release_lease(held)


def test_ui_sse_stream_and_ephemeral_port_bind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    from rika.ui_server import UiServerError, UiServerHandle, serve_ui

    # Uninitialized room rejected.
    empty_dir = tmp_path / "uninit"
    empty_dir.mkdir()
    with pytest.raises(UiServerError, match="not initialized"):
        serve_ui(empty_dir)

    # Non-127.0.0.1 host in config.toml rejected.
    bad_host_repo = tmp_path / "bad_host"
    init_blackboard(bad_host_repo)
    cfg_path = bad_host_repo / ".rika" / "config.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace('host = "127.0.0.1"', 'host = "0.0.0.0"'),
        encoding="utf-8",
    )
    with pytest.raises(UiServerError):
        serve_ui(bad_host_repo)

    # Port already bound raises UiServerError.
    repo = tmp_path / "live_repo"
    _init_council_room(repo)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    try:
        taken_port = blocker.getsockname()[1]
        with pytest.raises(UiServerError):
            serve_ui(repo, port=taken_port)
    finally:
        blocker.close()

    # Write redacted/unredacted NDJSON lines to staging streams dir.
    streams_dir = get_staging_root(repo) / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)
    ndjson_file = streams_dir / "council_r1_a1_agy.ndjson"
    ndjson_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "agent_name": "agy",
                        "kind": "stdout",
                        "text": "Using Authorization: Bearer sk-secret-abc123",
                        "timestamp": "2026-12-13T12:00:01Z",
                    }
                ),
                json.dumps(
                    {
                        "agent_name": "agy",
                        "kind": "stderr",
                        "text": "GITHUB_TOKEN=ghp_supersecret999",
                        "timestamp": "2026-12-13T12:00:02Z",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    ready_event = threading.Event()
    handles: list[UiServerHandle] = []
    server_errors: list[BaseException] = []

    def _on_ready(handle: UiServerHandle) -> None:
        handles.append(handle)
        ready_event.set()

    def _run_server() -> None:
        try:
            serve_ui(repo, port=0, on_ready=_on_ready)
        except BaseException as exc:
            server_errors.append(exc)
            ready_event.set()

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    assert ready_event.wait(timeout=10.0), "serve_ui did not invoke on_ready within 10s"
    assert not server_errors, f"serve_ui raised unexpectedly: {server_errors}"
    assert len(handles) == 1
    handle = handles[0]

    try:
        assert handle.host == "127.0.0.1"
        assert 1 <= handle.port <= 65535
        assert handle.login_url == f"http://127.0.0.1:{handle.port}/auth?token={handle.launch_token}"

        base_url = f"http://127.0.0.1:{handle.port}"
        with httpx.Client(
            base_url=base_url,
            follow_redirects=False,
            timeout=5.0,
            trust_env=False,
        ) as client:
            forged = client.get("/api/state", headers={"Host": f"evil.example:{handle.port}"})
            assert forged.status_code == 403

            login = client.get(f"/auth?token={handle.launch_token}")
            assert login.status_code == 303
            _assert_security_headers(login.headers)

            state = client.get("/api/state")
            assert state.status_code == 200
            assert state.json()["room"]["phase"] == "COUNCIL"

            # Verify bound_port was wired into Origin checks before create_ui_app.
            bad_origin_post = client.post(
                "/api/lock",
                headers={
                    "Origin": "http://127.0.0.1:1",
                    "Sec-Fetch-Site": "same-origin",
                },
                json={"title": "Should Fail", "body": "Wrong port"},
            )
            assert bad_origin_post.status_code == 403

            good_origin_post = client.post(
                "/api/lock",
                headers={
                    "Origin": f"http://127.0.0.1:{handle.port}",
                    "Sec-Fetch-Site": "same-origin",
                },
                json={"title": "Live Bound Lock", "body": "Origin matched bound_port"},
            )
            assert good_origin_post.status_code == 200
            assert good_origin_post.json()["phase"] == "LOCKED"

            sse = client.get(
                "/api/stream?once=1",
                headers={"Authorization": f"Bearer {handle.bearer_token}"},
            )
            assert sse.status_code == 200
            assert sse.headers["content-type"].startswith("text/event-stream")
            assert sse.headers.get("cache-control") == "no-store"
            _assert_security_headers(sse.headers)
            body = sse.text
            assert "event: snapshot\n" in body
            assert "event: stream\n" in body
            assert "sk-secret-abc123" not in body
            assert "ghp_supersecret999" not in body
            assert "[REDACTED]" in body

            # Verify live open SSE stream emits heartbeat and shuts down cleanly on handle.stop().
            import rika.ui_server as ui_server

            monkeypatch.setattr(ui_server, "_HEARTBEAT_INTERVAL_SEC", 0.25)
            collected_lines: list[str] = []
            heartbeat_seen = threading.Event()
            stream_errors: list[BaseException] = []

            def _read_live_stream() -> None:
                try:
                    with httpx.Client(
                        base_url=base_url,
                        timeout=5.0,
                        trust_env=False,
                    ) as stream_client:
                        with stream_client.stream(
                            "GET",
                            "/api/stream",
                            headers={"Authorization": f"Bearer {handle.bearer_token}"},
                        ) as resp:
                            assert resp.status_code == 200
                            for line in resp.iter_lines():
                                collected_lines.append(line)
                                if line == "event: heartbeat":
                                    heartbeat_seen.set()
                except BaseException as exc:
                    stream_errors.append(exc)

            reader = threading.Thread(target=_read_live_stream, daemon=True)
            reader.start()
            assert heartbeat_seen.wait(timeout=3.0), f"Did not observe SSE heartbeat in {collected_lines}"
            handle.stop()
            reader.join(timeout=3.0)
            assert not reader.is_alive(), "Open SSE reader did not close after handle.stop()"
            assert not stream_errors, f"Live SSE stream client raised: {stream_errors}"
            assert "event: snapshot" in collected_lines
            assert "event: heartbeat" in collected_lines
    finally:
        handle.stop()
        thread.join(timeout=5.0)
        assert not thread.is_alive(), "serve_ui thread did not exit cleanly after handle.stop()"


def _raw_asgi_get(
    app: Starlette,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]],
    query_string: bytes = b"",
) -> tuple[int, httpx.Headers]:
    async def _run() -> tuple[int, httpx.Headers]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query_string,
            "headers": headers,
            "server": ("127.0.0.1", 43213),
            "client": ("127.0.0.1", 50000),
            "root_path": "",
        }
        status_code = 0
        raw_resp_headers: list[tuple[bytes, bytes]] = []

        async def _receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(message: dict[str, Any]) -> None:
            nonlocal status_code, raw_resp_headers
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                raw_resp_headers = list(message.get("headers", []))

        await app(scope, _receive, _send)
        decoded = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in raw_resp_headers]
        return status_code, httpx.Headers(decoded)

    return anyio.run(_run)


def test_ui_non_ascii_auth_tokens_return_401_with_security_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_council_room(repo)

    from rika.ui_server import create_ui_app

    app, launch_token, _ = create_ui_app(repo, bound_port=43213)

    # 1) Non-ASCII query param in /auth?token=%C3%A4
    bad_launch_resp = _asgi_request(
        app,
        "GET",
        "/auth?token=%C3%A4",
        base_url="http://127.0.0.1:43213",
    )
    assert bad_launch_resp.status_code == 401
    _assert_security_headers(bad_launch_resp.headers)

    # 2) Raw non-ASCII byte in Authorization: Bearer \xe4
    bearer_status, bearer_headers = _raw_asgi_get(
        app,
        "/api/state",
        headers=[
            (b"host", b"127.0.0.1:43213"),
            (b"authorization", b"Bearer \xe4"),
        ],
    )
    assert bearer_status == 401
    _assert_security_headers(bearer_headers)

    # Authenticate once so _session_token is active and compare_digest runs in is_valid_session.
    auth_resp = _asgi_request(
        app,
        "GET",
        f"/auth?token={launch_token}",
        base_url="http://127.0.0.1:43213",
    )
    assert auth_resp.status_code == 303

    # 3) Raw non-ASCII byte in Cookie: rika_session=\xe4
    cookie_status, cookie_headers = _raw_asgi_get(
        app,
        "/api/state",
        headers=[
            (b"host", b"127.0.0.1:43213"),
            (b"cookie", b"rika_session=\xe4"),
        ],
    )
    assert cookie_status == 401
    _assert_security_headers(cookie_headers)


def test_ui_stream_trailing_slash_csrf_handle_exit_and_sqlite_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _, wt_passed, _ = _init_council_room(repo)

    import rika.ui_server as ui_server

    app, launch_token, bearer_token = ui_server.create_ui_app(repo, bound_port=43214)

    auth_resp = _asgi_request(
        app,
        "GET",
        f"/auth?token={launch_token}",
        base_url="http://127.0.0.1:43214",
    )
    assert auth_resp.status_code == 303
    session_cookie = auth_resp.cookies.get("rika_session")
    assert session_cookie

    # 1) Trailing-slash /api/stream/ must still enforce cross-site Sec-Fetch-Site/Origin rejection (403)
    for bad_sse_headers in (
        {},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://evil.example:43214"},
    ):
        resp = _asgi_request(
            app,
            "GET",
            "/api/stream/",
            base_url="http://127.0.0.1:43214",
            headers=bad_sse_headers,
            cookies={"rika_session": session_cookie},
        )
        assert resp.status_code == 403
        _assert_security_headers(resp.headers)

    # 2) sqlite3.Error in state_endpoint and worktree_diff_endpoint returns 500 with security headers
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}
    orig_get_room = ReadOnlyDatabase.get_room
    orig_get_worktree = ReadOnlyDatabase.get_worktree

    def _raise_room_sqlite(
        self: ReadOnlyDatabase, room_id: str = "default"
    ) -> dict[str, Any]:
        del self, room_id
        raise sqlite3.OperationalError("simulated state sqlite error")

    def _raise_wt_sqlite(
        self: ReadOnlyDatabase, worktree_id: int, room_id: str = "default"
    ) -> dict[str, Any] | None:
        del self, worktree_id, room_id
        raise sqlite3.OperationalError("simulated worktree sqlite error")

    monkeypatch.setattr(ReadOnlyDatabase, "get_room", _raise_room_sqlite)
    try:
        state_err = _asgi_request(
            app,
            "GET",
            "/api/state",
            base_url="http://127.0.0.1:43214",
            headers=bearer_hdr,
        )
        assert state_err.status_code == 500
        assert "simulated state sqlite error" in state_err.json()["error"]
        _assert_security_headers(state_err.headers)
    finally:
        monkeypatch.setattr(ReadOnlyDatabase, "get_room", orig_get_room)

    monkeypatch.setattr(ReadOnlyDatabase, "get_worktree", _raise_wt_sqlite)
    try:
        diff_err = _asgi_request(
            app,
            "GET",
            f"/api/worktrees/{wt_passed}/diff",
            base_url="http://127.0.0.1:43214",
            headers=bearer_hdr,
        )
        assert diff_err.status_code == 500
        _assert_security_headers(diff_err.headers)
    finally:
        monkeypatch.setattr(ReadOnlyDatabase, "get_worktree", orig_get_worktree)

    # 3) _ReadyNotifyingServer.handle_exit sets handle.stop_event immediately, proxy_headers=False, non-inheritable socket
    ready_event = threading.Event()
    handles: list[ui_server.UiServerHandle] = []
    server_errors: list[BaseException] = []

    def _on_ready(handle: ui_server.UiServerHandle) -> None:
        handles.append(handle)
        ready_event.set()

    def _run_server() -> None:
        try:
            ui_server.serve_ui(repo, port=0, on_ready=_on_ready)
        except BaseException as exc:
            server_errors.append(exc)
            ready_event.set()

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    assert ready_event.wait(timeout=10.0)
    assert not server_errors, f"serve_ui failed: {server_errors}"
    handle = handles[0]
    try:
        assert handle.server is not None
        assert handle.server.config.proxy_headers is False
        for srv in getattr(handle.server, "servers", ()):
            for sock in getattr(srv, "sockets", ()):
                assert sock.get_inheritable() is False

        # Open an SSE stream and verify handle_exit(SIGINT, None) unblocks SSE + exits promptly
        stream_started = threading.Event()
        stream_errors: list[BaseException] = []

        def _hold_sse() -> None:
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{handle.port}",
                    timeout=5.0,
                    trust_env=False,
                ) as client:
                    with client.stream(
                        "GET",
                        "/api/stream",
                        headers={"Authorization": f"Bearer {handle.bearer_token}"},
                    ) as resp:
                        assert resp.status_code == 200
                        for line in resp.iter_lines():
                            if line == "event: snapshot":
                                stream_started.set()
            except BaseException as exc:
                stream_errors.append(exc)

        reader = threading.Thread(target=_hold_sse, daemon=True)
        reader.start()
        assert stream_started.wait(timeout=3.0)

        t0 = time.monotonic()
        handle.server.handle_exit(signal.SIGINT, None)
        assert handle.stop_event.is_set()
        assert handle.server.should_exit is True
        reader.join(timeout=1.5)
        thread.join(timeout=1.5)
        elapsed = time.monotonic() - t0
        assert not reader.is_alive(), "SSE stream stayed open after SIGINT handle_exit"
        assert not thread.is_alive(), "serve_ui did not exit promptly after SIGINT handle_exit"
        assert not stream_errors
        assert elapsed < 1.5
    finally:
        handle.stop()
        thread.join(timeout=5.0)


def test_ui_favicon_returns_204_when_authenticated_and_enforces_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_council_room(repo)

    from rika.ui_server import create_ui_app

    app, launch_token, bearer_token = create_ui_app(repo, bound_port=43215)

    forged = _asgi_request(
        app,
        "GET",
        "/favicon.ico",
        base_url="http://127.0.0.1:43215",
        headers={"Host": "evil.example:43215"},
    )
    assert forged.status_code == 403
    _assert_security_headers(forged.headers)

    unauth = _asgi_request(
        app,
        "GET",
        "/favicon.ico",
        base_url="http://127.0.0.1:43215",
    )
    assert unauth.status_code == 401
    _assert_security_headers(unauth.headers)

    auth_resp = _asgi_request(
        app,
        "GET",
        f"/auth?token={launch_token}",
        base_url="http://127.0.0.1:43215",
    )
    assert auth_resp.status_code == 303
    session_cookie = auth_resp.cookies.get("rika_session")
    assert session_cookie

    cookie_resp = _asgi_request(
        app,
        "GET",
        "/favicon.ico",
        base_url="http://127.0.0.1:43215",
        cookies={"rika_session": session_cookie},
    )
    assert cookie_resp.status_code == 204
    assert cookie_resp.content == b""
    _assert_security_headers(cookie_resp.headers)

    bearer_resp = _asgi_request(
        app,
        "GET",
        "/favicon.ico",
        base_url="http://127.0.0.1:43215",
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    assert bearer_resp.status_code == 204
    assert bearer_resp.content == b""
    _assert_security_headers(bearer_resp.headers)


def test_ui_artifact_endpoint_requires_registered_round_and_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    db, _, _ = _init_council_room(repo)
    artifacts_dir = repo / ".rika" / "artifacts"

    atomic_write_text(artifacts_dir / "r1_rogue.md", "Rogue proposal.\n")
    atomic_write_text(artifacts_dir / "r1_rika.md", "System artifact.\n")
    atomic_write_text(artifacts_dir / "r99_agy.md", "Unregistered round.\n")
    atomic_write_text(artifacts_dir / "r1_legacy_bot.md", "Legacy bot proposal.\n")

    lease = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.log_event(1, "legacy_bot", "TURN_OK", "Legacy bot ok", lease_token=lease)
    finally:
        db.release_lease(lease)

    symlink_created = False
    try:
        os.symlink(repo / ".rika" / "config.toml", artifacts_dir / "r1_codex.md")
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    from rika.ui_server import create_ui_app

    app, _, bearer_token = create_ui_app(repo, bound_port=43216)
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    for unregistered in (
        "/api/artifacts/1/rogue",
        "/api/artifacts/1/rika",
        "/api/artifacts/99/agy",
    ):
        resp = _asgi_request(
            app,
            "GET",
            unregistered,
            base_url="http://127.0.0.1:43216",
            headers=bearer_hdr,
        )
        assert resp.status_code == 404, f"Expected 404 for {unregistered}, got {resp.status_code}"
        _assert_security_headers(resp.headers)

    legacy_resp = _asgi_request(
        app,
        "GET",
        "/api/artifacts/1/legacy_bot",
        base_url="http://127.0.0.1:43216",
        headers=bearer_hdr,
    )
    assert legacy_resp.status_code == 200
    assert "Legacy bot proposal." in legacy_resp.text
    _assert_security_headers(legacy_resp.headers)

    state_resp = _asgi_request(
        app,
        "GET",
        "/api/state",
        base_url="http://127.0.0.1:43216",
        headers=bearer_hdr,
    )
    assert state_resp.status_code == 200
    artifact_paths = {a["path"] for a in state_resp.json()["artifacts"]}
    assert ".rika/artifacts/r1_agy.md" in artifact_paths
    assert ".rika/artifacts/r1_legacy_bot.md" in artifact_paths
    assert ".rika/artifacts/r1_rogue.md" not in artifact_paths
    assert ".rika/artifacts/r1_rika.md" not in artifact_paths
    assert ".rika/artifacts/r99_agy.md" not in artifact_paths

    if symlink_created:
        sym_resp = _asgi_request(
            app,
            "GET",
            "/api/artifacts/1/codex",
            base_url="http://127.0.0.1:43216",
            headers=bearer_hdr,
        )
        assert sym_resp.status_code == 403
        _assert_security_headers(sym_resp.headers)


def test_ui_state_and_diff_reject_escaped_symlinks_with_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    db, wt_passed, _ = _init_council_room(repo)
    rika_dir = repo / ".rika"

    lease = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.lock_decision("Canonical UI Decision", "Canonical SQLite body.", None, lease)
    finally:
        db.release_lease(lease)

    # Disk DECISIONS.md diverges, but /api/state returns canonical SQLite projection.
    (rika_dir / "DECISIONS.md").write_text("# STALE DISK DECISIONS\n", encoding="utf-8")

    from rika.ui_server import create_ui_app

    app, _, bearer_token = create_ui_app(repo, bound_port=43217)
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    async def _get(path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:43217",
            trust_env=False,
        ) as client:
            return await client.get(path, headers=bearer_hdr)

    state_ok = anyio.run(_get, "/api/state")
    assert state_ok.status_code == 200
    _assert_security_headers(state_ok.headers)
    decisions_md = state_ok.json()["decisions_md"]
    assert "### D-1: Canonical UI Decision" in decisions_md
    assert "STALE DISK DECISIONS" not in decisions_md

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("TOP SECRET", encoding="utf-8")

    # Symlink BRIEF.md -> ForbiddenPathError -> 403 JSON on /api/state
    brief_path = rika_dir / "BRIEF.md"
    orig_brief = brief_path.read_text(encoding="utf-8")
    brief_path.unlink()
    try:
        os.symlink(outside_secret, brief_path)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not allow symlink creation")

    brief_sym_resp = anyio.run(_get, "/api/state")
    assert brief_sym_resp.status_code == 403
    assert "error" in brief_sym_resp.json()
    _assert_security_headers(brief_sym_resp.headers)

    brief_path.unlink()
    atomic_write_text(brief_path, orig_brief)

    # Symlink individual worktree diff -> ForbiddenPathError -> 403 text on /api/worktrees/<id>/diff
    diff_path = rika_dir / "artifacts" / "bakeoff_20261213T120000Z-abc123_agy.diff"
    orig_diff = diff_path.read_text(encoding="utf-8")
    diff_path.unlink()
    os.symlink(outside_secret, diff_path)
    diff_sym_resp = anyio.run(_get, f"/api/worktrees/{wt_passed}/diff")
    assert diff_sym_resp.status_code == 403
    assert diff_sym_resp.headers["content-type"].startswith("text/plain")
    _assert_security_headers(diff_sym_resp.headers)

    diff_path.unlink()
    atomic_write_text(diff_path, orig_diff)

    # Symlink .rika/artifacts directory -> ForbiddenPathError -> 403 on both /api/state and /api/worktrees/<id>/diff
    artifacts_dir = rika_dir / "artifacts"
    shutil.rmtree(artifacts_dir)
    os.symlink(outside_dir, artifacts_dir, target_is_directory=True)

    art_state_resp = anyio.run(_get, "/api/state")
    assert art_state_resp.status_code == 403
    assert "error" in art_state_resp.json()
    _assert_security_headers(art_state_resp.headers)

    art_diff_resp = anyio.run(_get, f"/api/worktrees/{wt_passed}/diff")
    assert art_diff_resp.status_code == 403
    assert art_diff_resp.headers["content-type"].startswith("text/plain")
    _assert_security_headers(art_diff_resp.headers)


def test_ui_stream_once_handles_query_error_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_council_room(repo)
    brief_path = repo / ".rika" / "BRIEF.md"

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("TOP SECRET", encoding="utf-8")

    brief_path.unlink()
    try:
        os.symlink(outside_secret, brief_path)
    except (OSError, NotImplementedError):
        brief_path.mkdir()

    from rika.ui_server import create_ui_app

    app, _, bearer_token = create_ui_app(repo, bound_port=43218)

    async def _fetch_once() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:43218",
            trust_env=False,
        ) as client:
            return await client.get(
                "/api/stream?once=1",
                headers={"Authorization": f"Bearer {bearer_token}"},
            )

    resp = anyio.run(_fetch_once)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers.get("cache-control") == "no-store"
    _assert_security_headers(resp.headers)
    assert "event: snapshot\n" not in resp.text
    assert "event: error\n" in resp.text
    data_lines = [
        line.removeprefix("data: ")
        for line in resp.text.splitlines()
        if line.startswith("data: ")
    ]
    assert len(data_lines) == 1
    payload = json.loads(data_lines[0])
    assert "error" in payload and payload["error"]
    assert "TOP SECRET" not in resp.text


def test_update_agent_endpoint_validation_auth_csrf_lease_and_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    init_blackboard(repo)
    rika_dir = repo / ".rika"
    cfg_path = rika_dir / "config.toml"
    original_toml = cfg_path.read_text(encoding="utf-8") + "\n# keep-this-comment\n"
    atomic_write_text(cfg_path, original_toml)

    db = Database(rika_dir / "state.sqlite")
    lease = db.acquire_lease("test", os.getpid(), get_process_create_time(os.getpid()))
    try:
        db.set_agent_health(
            "agy",
            "READY",
            reported_model="gemini-old",
            configured_model="",
            configured_effort="",
            lease_token=lease,
        )
        db.upsert_session(
            "agy",
            cli_session_id="sess-1",
            last_seen_seq=0,
            turn_count=2,
            decisions_rev=0,
            cwd=str(repo),
            last_turn_status="OK",
            last_turn_at="2026-12-15T00:00:00Z",
            lease_token=lease,
        )
    finally:
        db.release_lease(lease)

    from rika.config import load_config
    from rika.ui_server import create_ui_app

    app, launch_token, bearer_token = create_ui_app(repo, bound_port=43220)
    base_url = "http://127.0.0.1:43220"
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    # 1) Unauthenticated rejected -> 401.
    unauth = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url=base_url,
        json_body={"enabled": False},
    )
    assert unauth.status_code == 401
    _assert_security_headers(unauth.headers)

    # 2) Cookie auth without matching Origin + Sec-Fetch-Site rejected -> 403.
    auth_resp = _asgi_request(app, "GET", f"/auth?token={launch_token}", base_url=base_url)
    assert auth_resp.status_code == 303
    session_cookie = auth_resp.cookies.get("rika_session")
    assert session_cookie

    cross_origin = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url=base_url,
        headers={"Origin": "http://evil.example:43220", "Sec-Fetch-Site": "same-origin"},
        cookies={"rika_session": session_cookie},
        json_body={"enabled": False},
    )
    assert cross_origin.status_code == 403
    _assert_security_headers(cross_origin.headers)

    # 3) Empty {}, explicit "enabled": null, extra keys, non-bool enabled, bad agent name, bad model/effort -> 400.
    for target, body in (
        ("/api/agents/agy", {}),
        ("/api/agents/agy", {"enabled": None}),
        ("/api/agents/agy", {"enabled": "false"}),
        ("/api/agents/agy", {"enabled": True, "unexpected": 1}),
        ("/api/agents/agy", {"model": "../escape"}),
        ("/api/agents/agy", {"effort": "minimal"}),
        ("/api/agents/bad.name", {"enabled": False}),
    ):
        resp = _asgi_request(
            app,
            "POST",
            target,
            base_url=base_url,
            headers=bearer_hdr,
            json_body=body,
        )
        assert resp.status_code == 400, f"Expected 400 for {target} {body!r}, got {resp.status_code}: {resp.text}"
        _assert_security_headers(resp.headers)

    # 4) Unknown agent -> 404 with unquoted KeyError message.
    unknown_resp = _asgi_request(
        app,
        "POST",
        "/api/agents/unknown_agent",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"enabled": False},
    )
    assert unknown_resp.status_code == 404
    err_msg = unknown_resp.json()["error"]
    assert err_msg == "Unknown agent 'unknown_agent' in configuration"
    assert not err_msg.startswith('"')
    _assert_security_headers(unknown_resp.headers)

    # 5) No-op save preserves comments in .rika/config.toml.
    noop_resp = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"enabled": True},
    )
    assert noop_resp.status_code == 200
    assert noop_resp.json() == {
        "agent_name": "agy",
        "adapter": "agy",
        "enabled": True,
        "configured_model": None,
        "configured_effort": None,
        "session_archived": False,
    }
    assert "# keep-this-comment" in cfg_path.read_text(encoding="utf-8")

    # 6) Held lease -> 409.
    held = db.acquire_lease("cli", os.getpid(), get_process_create_time(os.getpid()))
    try:
        conflict_resp = _asgi_request(
            app,
            "POST",
            "/api/agents/agy",
            base_url=base_url,
            headers=bearer_hdr,
            json_body={"model": "gemini-3-pro"},
        )
        assert conflict_resp.status_code == 409
        _assert_security_headers(conflict_resp.headers)
    finally:
        db.release_lease(held)

    # 7) Valid 200 save via cookie + CSRF archives session, clears reported_model, persists TOML.
    save_resp = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url=base_url,
        headers={
            "Origin": "http://127.0.0.1:43220",
            "Sec-Fetch-Site": "same-origin",
        },
        cookies={"rika_session": session_cookie},
        json_body={"enabled": False, "model": "gemini-3-pro", "effort": "high"},
    )
    assert save_resp.status_code == 200
    _assert_security_headers(save_resp.headers)
    assert save_resp.json() == {
        "agent_name": "agy",
        "adapter": "agy",
        "enabled": False,
        "configured_model": "gemini-3-pro",
        "configured_effort": "high",
        "session_archived": True,
    }
    assert db.get_active_session("agy") is None
    health = db.get_agent_health("agy")
    assert health is not None and health["reported_model"] is None
    saved_cfg = load_config(rika_dir)
    assert saved_cfg.agents["agy"].enabled is False
    assert saved_cfg.agents["agy"].model == "gemini-3-pro"
    assert saved_cfg.agents["agy"].effort == "high"


def test_update_agent_rejects_symlinked_config_with_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    init_blackboard(repo)
    cfg_path = repo / ".rika" / "config.toml"
    cfg_path.unlink()
    dangling_target = tmp_path / "missing_outside_config.toml"
    try:
        os.symlink(dangling_target, cfg_path)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not allow symlink creation")

    from rika.ui_server import create_ui_app

    app, _, bearer_token = create_ui_app(repo, bound_port=43221)
    resp = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url="http://127.0.0.1:43221",
        headers={"Authorization": f"Bearer {bearer_token}"},
        json_body={"model": "gemini-3-pro"},
    )
    assert resp.status_code == 403
    _assert_security_headers(resp.headers)


def test_discover_models_cache_survives_agent_save_and_cache_only_is_lock_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_cache_env(tmp_path, monkeypatch)
    import rika.settings as settings
    from rika.config import load_config
    from rika.ui_server import create_ui_app

    base_url = "http://127.0.0.1:43222"

    # 1) Uninitialized repo returns 404 even for cache_only: true.
    uninit_repo = tmp_path / "uninit_repo"
    uninit_repo.mkdir()
    uninit_app, _, uninit_bearer = create_ui_app(uninit_repo, bound_port=43222)
    uninit_resp = _asgi_request(
        uninit_app,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers={"Authorization": f"Bearer {uninit_bearer}"},
        json_body={"cache_only": True},
    )
    assert uninit_resp.status_code == 404
    _assert_security_headers(uninit_resp.headers)

    # 2) Symlinked .rika directory returns 403 even for cache_only: true.
    sym_repo = tmp_path / "sym_repo"
    sym_repo.mkdir()
    outside_rika = tmp_path / "outside_rika"
    outside_rika.mkdir()
    try:
        os.symlink(outside_rika, sym_repo / ".rika", target_is_directory=True)
        sym_created = True
    except (OSError, NotImplementedError):
        sym_created = False

    if sym_created:
        sym_app, _, sym_bearer = create_ui_app(sym_repo, bound_port=43222)
        sym_resp = _asgi_request(
            sym_app,
            "POST",
            "/api/models/discover",
            base_url=base_url,
            headers={"Authorization": f"Bearer {sym_bearer}"},
            json_body={"cache_only": True},
        )
        assert sym_resp.status_code == 403
        _assert_security_headers(sym_resp.headers)

    # 3) Valid initialized repo.
    repo = tmp_path / "repo"
    init_blackboard(repo)
    app, _, bearer_token = create_ui_app(repo, bound_port=43222)
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    # refresh=True and cache_only=True together -> 400.
    bad_combo = _asgi_request(
        app,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"refresh": True, "cache_only": True},
    )
    assert bad_combo.status_code == 400
    _assert_security_headers(bad_combo.headers)

    probe_calls = 0

    async def _initial_probe(repo_root: Path) -> tuple[Any, dict[str, Any]]:
        nonlocal probe_calls
        probe_calls += 1
        cfg = load_config(repo_root / ".rika")
        fp = settings.compute_discovery_fingerprint(cfg)
        return fp, {
            "discovered_at": "2026-12-15T01:00:00Z",
            "agents": {
                "agy": {
                    "agent_name": "agy",
                    "adapter": "agy",
                    "available": True,
                    "default_model": "gemini-default",
                    "models": [{"id": "gemini-3-pro", "label": "Gemini 3 Pro"}],
                    "detail": "",
                }
            },
        }

    monkeypatch.setattr(settings, "discover_domain_models", _initial_probe)

    # Initial cache_only: true -> empty cache miss with 0 subprocess probes.
    miss_resp = _asgi_request(
        app,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"cache_only": True},
    )
    assert miss_resp.status_code == 200
    assert miss_resp.json() == {"cached": False, "discovered_at": None, "agents": None}
    assert probe_calls == 0

    # refresh: true populates cache and returns cached: false.
    refresh_resp = _asgi_request(
        app,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"refresh": True},
    )
    assert refresh_resp.status_code == 200
    refresh_data = refresh_resp.json()
    assert refresh_data["cached"] is False
    assert refresh_data["discovered_at"] == "2026-12-15T01:00:00Z"
    assert refresh_data["agents"]["agy"]["default_model"] == "gemini-default"
    assert probe_calls == 1

    # Saving model/effort/enabled keeps (name, adapter, binary) fingerprint unchanged -> cache_only: true still hits!
    save_resp = _asgi_request(
        app,
        "POST",
        "/api/agents/agy",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"model": "gemini-3-pro", "effort": "high", "enabled": False},
    )
    assert save_resp.status_code == 200

    hit_resp = _asgi_request(
        app,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=bearer_hdr,
        json_body={"cache_only": True},
    )
    assert hit_resp.status_code == 200
    hit_data = hit_resp.json()
    assert hit_data["cached"] is True
    assert hit_data["discovered_at"] == "2026-12-15T01:00:00Z"
    assert hit_data["agents"]["agy"]["default_model"] == "gemini-default"
    assert probe_calls == 1

    # Warm-cache hits via {} and {"refresh": False} also avoid re-probing.
    for warm_body in ({}, {"refresh": False}):
        warm_resp = _asgi_request(
            app,
            "POST",
            "/api/models/discover",
            base_url=base_url,
            headers=bearer_hdr,
            json_body=warm_body,
        )
        assert warm_resp.status_code == 200
        warm_data = warm_resp.json()
        assert warm_data["cached"] is True
        assert warm_data["discovered_at"] == "2026-12-15T01:00:00Z"
        assert warm_data["agents"]["agy"]["default_model"] == "gemini-default"
    assert probe_calls == 1

    # Concurrent cache_only: true does not block behind active probe, and binary mutation triggers TOCTOU guard.
    async def _run_concurrent_and_toctou() -> None:
        probe_entered = anyio.Event()
        release_probe = anyio.Event()

        async def _blocking_probe(repo_root: Path) -> tuple[Any, dict[str, Any]]:
            nonlocal probe_calls
            probe_calls += 1
            cfg = load_config(repo_root / ".rika")
            fp = settings.compute_discovery_fingerprint(cfg)
            probe_entered.set()
            await release_probe.wait()
            return fp, {
                "discovered_at": "2026-12-15T02:00:00Z",
                "agents": {
                    "agy": {
                        "agent_name": "agy",
                        "adapter": "agy",
                        "available": True,
                        "default_model": "stale-probed-model",
                        "models": [],
                        "detail": "",
                    }
                },
            }

        monkeypatch.setattr(settings, "discover_domain_models", _blocking_probe)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url=base_url,
            headers=bearer_hdr,
            trust_env=False,
        ) as client:
            refresh_result: dict[str, Any] = {}

            async def _do_refresh() -> None:
                resp = await client.post("/api/models/discover", json={"refresh": True})
                refresh_result["status"] = resp.status_code
                refresh_result["body"] = resp.json()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_do_refresh)
                await probe_entered.wait()

                # cache_only: true returns immediately while discovery_lock is held.
                with anyio.fail_after(1.0):
                    concurrent_cache = await client.post(
                        "/api/models/discover", json={"cache_only": True}
                    )
                assert concurrent_cache.status_code == 200
                assert concurrent_cache.json()["cached"] is True
                assert (
                    concurrent_cache.json()["agents"]["agy"]["default_model"]
                    == "gemini-default"
                )

                # Mutate binary in config.toml before releasing the suspended probe.
                cfg_path = repo / ".rika" / "config.toml"
                cfg_text = cfg_path.read_text(encoding="utf-8")
                cfg_path.write_text(
                    cfg_text.replace('binary = ""', 'binary = "custom-agy-v2"', 1),
                    encoding="utf-8",
                )
                release_probe.set()

            assert refresh_result["status"] == 200
            assert refresh_result["body"]["cached"] is False
            assert (
                refresh_result["body"]["agents"]["agy"]["default_model"]
                == "stale-probed-model"
            )

            # Because fp_probed != fp_after, stale discovery was NOT cached and fingerprint changed.
            after_toctou = await client.post(
                "/api/models/discover", json={"cache_only": True}
            )
            assert after_toctou.status_code == 200
            assert after_toctou.json() == {
                "cached": False,
                "discovered_at": None,
                "agents": None,
            }

    anyio.run(_run_concurrent_and_toctou)


def test_serve_ui_domain_uninit_message(tmp_path: Path) -> None:
    from rika.ui_server import UiServerError, serve_ui

    empty_dir = tmp_path / "uninit"
    empty_dir.mkdir()
    with pytest.raises(UiServerError, match="Rika domain is not initialized") as exc_info:
        serve_ui(empty_dir)
    assert "not initialized" in str(exc_info.value)

    import contextlib

    bad_state_repo = tmp_path / "bad_state"
    init_blackboard(bad_state_repo)
    db_path = bad_state_repo / ".rika" / "state.sqlite"
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("DELETE FROM rooms")
    with pytest.raises(UiServerError, match="Failed to prepare Rika domain state"):
        serve_ui(bad_state_repo)


def test_unified_error_mapping_precedence() -> None:
    import tomllib

    from pydantic import BaseModel, ValidationError

    from rika.bakeoff import BakeoffError
    from rika.cleanliness import CleanlinessError
    from rika.db import PhaseTransitionError
    from rika.fs_safety import SymlinkEscapeError
    from rika.lock import LockError
    from rika.orchestrator import OrchestrationError
    from rika.queries import (
        ArtifactNotFoundError,
        ForbiddenPathError,
        InvalidQueryParamError,
        RepoScopeError,
        RoomNotInitializedError,
    )
    from rika.ui_server import _error_message_for_exception, _error_status_for_exception

    class _Dummy(BaseModel):
        x: int

    try:
        _Dummy.model_validate({"x": "bad"})
    except ValidationError as exc:
        val_err = exc

    try:
        tomllib.loads("invalid = [")
    except tomllib.TOMLDecodeError as exc:
        toml_err = exc

    try:
        raise LeaseError("held")
    except LeaseError as le:
        try:
            raise OrchestrationError("wrapped lease") from le
        except OrchestrationError as wrapped:
            wrapped_lease = wrapped

    try:
        raise SymlinkEscapeError("escape")
    except SymlinkEscapeError as se:
        try:
            raise OSError("wrapped symlink") from se
        except OSError as wrapped:
            wrapped_symlink = wrapped

    # 1. LeaseError or __cause__ -> 409 (before OrchestrationError/LockError/BakeoffError)
    assert _error_status_for_exception(LeaseError("direct")) == 409
    assert _error_status_for_exception(wrapped_lease) == 409

    # 2. ForbiddenPathError / SymlinkEscapeError or __cause__ -> 403 (before OSError)
    assert _error_status_for_exception(ForbiddenPathError("forbidden")) == 403
    assert _error_status_for_exception(SymlinkEscapeError("symlink")) == 403
    assert _error_status_for_exception(wrapped_symlink) == 403

    # 3. RoomNotInitializedError / ArtifactNotFoundError / FileNotFoundError / KeyError -> 404 (before OSError/LookupError)
    assert _error_status_for_exception(RoomNotInitializedError("uninit")) == 404
    assert _error_status_for_exception(ArtifactNotFoundError("missing")) == 404
    assert _error_status_for_exception(FileNotFoundError("no file")) == 404
    assert _error_status_for_exception(KeyError("missing_key")) == 404

    # 4. Validation / query / value / TOML / LookupError / domain errors -> 400
    for exc in (
        val_err,
        InvalidQueryParamError("bad param"),
        RepoScopeError("bad scope"),
        ValueError("bad val"),
        toml_err,
        IndexError("lookup"),
        LockError("lock"),
        OrchestrationError("orch"),
        BakeoffError("bakeoff"),
        CleanlinessError("dirty"),
        PhaseTransitionError("phase"),
    ):
        assert _error_status_for_exception(exc) == 400

    # 5. sqlite3.Error / OSError -> 500
    assert _error_status_for_exception(sqlite3.OperationalError("db")) == 500
    assert _error_status_for_exception(PermissionError("os")) == 500

    # KeyError unwrapping
    assert _error_message_for_exception(KeyError("Unknown agent 'x'")) == "Unknown agent 'x'"
    assert _error_message_for_exception(KeyError("a", "b")) == "('a', 'b')"
    assert _error_message_for_exception(ValueError("plain")) == "plain"


def test_council_endpoint_rejects_empty_body_on_starter_brief(tmp_path: Path) -> None:
    from rika.ui_server import create_ui_app

    repo = tmp_path / "repo"
    init_blackboard(repo)
    assert (repo / ".rika" / "BRIEF.md").read_text(encoding="utf-8") == "# Brief\n\n"

    app, _, bearer_token = create_ui_app(repo, bound_port=43223)
    resp = _asgi_request(
        app,
        "POST",
        "/api/council",
        base_url="http://127.0.0.1:43223",
        headers={"Authorization": f"Bearer {bearer_token}"},
        content=b"",
    )
    assert resp.status_code == 400
    assert "placeholder" in resp.json()["error"].lower()
    _assert_security_headers(resp.headers)


def test_discover_models_disk_cache_survives_restart_and_ttl_caps_swr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings
    from rika.adapters import AgentDiscoveryResult, ModelOption
    from rika.blackboard import get_model_cache_path
    from rika.ui_server import create_ui_app

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_agy = tmp_path / "agy_bin.py"
    fake_agy.write_text("# v1\n", encoding="utf-8")
    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: [sys.executable, str(fake_agy)] if p.adapter == "agy" else None,
    )

    probe_calls = 0
    probed_default = "gemini-4-neon"

    class _CountingAgy:
        def __init__(self, name: str) -> None:
            self.name = name

        async def discover_models(self) -> AgentDiscoveryResult:
            nonlocal probe_calls
            probe_calls += 1
            return AgentDiscoveryResult(
                agent_name=self.name,
                adapter="agy",
                available=True,
                default_model=probed_default,
                models=[
                    ModelOption(
                        id="gemini-4-neon",
                        label="Gemini 4 Neon",
                        supported_efforts=["low", "high"],
                    )
                ],
                detail="ok",
            )

    orig_get_adapter = settings.get_adapter
    monkeypatch.setattr(
        settings,
        "get_adapter",
        lambda name, prof, default_cooldown_sec=300: (
            _CountingAgy(name)
            if prof.adapter == "agy"
            else orig_get_adapter(name, prof, default_cooldown_sec=default_cooldown_sec)
        ),
    )

    base_url = "http://127.0.0.1:43224"

    # 1) App 1 populates disk model_cache.json via refresh=True.
    app1, _, bearer1 = create_ui_app(repo, bound_port=43224)
    hdr1 = {"Authorization": f"Bearer {bearer1}"}
    r1 = _asgi_request(
        app1,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr1,
        json_body={"refresh": True},
    )
    assert r1.status_code == 200
    assert r1.json()["cached"] is False
    assert r1.json()["stale"] is False
    assert r1.json()["agents"]["agy"]["default_model"] == "gemini-4-neon"
    assert probe_calls == 1
    cache_file = get_model_cache_path()
    assert cache_file.is_file()

    # 2) App 2 (brand-new instance, fresh probe counter) hits disk on cache_only=True with 0 probes.
    probe_calls = 0
    app2, _, bearer2 = create_ui_app(repo, bound_port=43224)
    hdr2 = {"Authorization": f"Bearer {bearer2}"}
    r2 = _asgi_request(
        app2,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr2,
        json_body={"cache_only": True},
    )
    assert r2.status_code == 200
    assert r2.json()["cached"] is True
    assert r2.json()["stale"] is False
    assert r2.json()["agents"]["agy"]["default_model"] == "gemini-4-neon"
    assert probe_calls == 0

    # 3) App 3 (brand-new instance) hits disk on refresh=False with 0 probes.
    app3, _, bearer3 = create_ui_app(repo, bound_port=43224)
    hdr3 = {"Authorization": f"Bearer {bearer3}"}
    r3 = _asgi_request(
        app3,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr3,
        json_body={"refresh": False},
    )
    assert r3.status_code == 200
    assert r3.json()["cached"] is True
    assert r3.json()["stale"] is False
    assert r3.json()["agents"]["agy"]["default_model"] == "gemini-4-neon"
    assert probe_calls == 0

    # 4) Disk-promoted TTL is capped by remaining disk TTL (not extended to full _MODEL_CACHE_TTL_SEC).
    monkeypatch.setattr(settings, "_MODEL_CACHE_TTL_SEC", 10)
    entry_key = settings.compute_binary_cache_key("agy", [sys.executable, str(fake_agy)])
    raw_doc = json.loads(cache_file.read_text(encoding="utf-8"))
    raw_doc["entries"][entry_key]["discovered_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=7)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    cache_file.write_text(json.dumps(raw_doc), encoding="utf-8")

    mono_offset = 0.0
    orig_monotonic = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: orig_monotonic() + mono_offset)

    disk_read_calls = 0
    orig_read_cached = settings.read_cached_domain_models

    def _spy_read_cached(repo_root: Path) -> Any:
        nonlocal disk_read_calls
        disk_read_calls += 1
        return orig_read_cached(repo_root)

    monkeypatch.setattr(settings, "read_cached_domain_models", _spy_read_cached)

    app4, _, bearer4 = create_ui_app(repo, bound_port=43224)
    hdr4 = {"Authorization": f"Bearer {bearer4}"}
    promote_resp = _asgi_request(
        app4,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr4,
        json_body={"cache_only": True},
    )
    assert promote_resp.status_code == 200
    assert promote_resp.json()["cached"] is True
    assert promote_resp.json()["stale"] is False
    assert disk_read_calls == 1
    assert probe_calls == 0

    # While within remaining ~3s TTL, refresh=False hits in-memory cache without touching disk or probing.
    warm_mem = _asgi_request(
        app4,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr4,
        json_body={"refresh": False},
    )
    assert warm_mem.status_code == 200
    assert warm_mem.json()["cached"] is True
    assert warm_mem.json()["stale"] is False
    assert disk_read_calls == 1
    assert probe_calls == 0

    # Advance monotonic clock past ~3s remaining disk TTL (but < 10s full TTL) and mark disk expired.
    mono_offset = 4.5
    raw_doc["entries"][entry_key]["discovered_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=20)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    cache_file.write_text(json.dumps(raw_doc), encoding="utf-8")

    after_rem_ttl = _asgi_request(
        app4,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr4,
        json_body={"cache_only": True},
    )
    assert after_rem_ttl.status_code == 200
    assert after_rem_ttl.json()["cached"] is True
    assert after_rem_ttl.json()["stale"] is True
    assert disk_read_calls == 2
    assert probe_calls == 0

    # Stale disk entry triggers live probe on refresh=False.
    revalidated = _asgi_request(
        app4,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers=hdr4,
        json_body={"refresh": False},
    )
    assert revalidated.status_code == 200
    assert revalidated.json()["cached"] is False
    assert revalidated.json()["stale"] is False
    assert probe_calls == 1

    # 5) Stale entry with discovered_at=None (invalid timestamp on disk) passes through cleanly on cache_only=True.
    raw_doc_bad_ts = json.loads(cache_file.read_text(encoding="utf-8"))
    raw_doc_bad_ts["entries"][entry_key]["discovered_at"] = "invalid-ts"
    cache_file.write_text(json.dumps(raw_doc_bad_ts), encoding="utf-8")
    app5, _, bearer5 = create_ui_app(repo, bound_port=43224)
    stale_none_resp = _asgi_request(
        app5,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers={"Authorization": f"Bearer {bearer5}"},
        json_body={"cache_only": True},
    )
    assert stale_none_resp.status_code == 200
    stale_data = stale_none_resp.json()
    assert stale_data["cached"] is True
    assert stale_data["stale"] is True
    assert stale_data["discovered_at"] is None
    assert stale_data["agents"]["agy"]["default_model"] == "gemini-4-neon"
    assert probe_calls == 1

    # 6) Concurrent cache_only disk read returning slower than refresh=True never clobbers fresh memory cache.
    raw_doc_old = json.loads(cache_file.read_text(encoding="utf-8"))
    raw_doc_old["entries"][entry_key]["discovered_at"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    raw_doc_old["entries"][entry_key]["result"]["default_model"] = "disk-older-model"
    cache_file.write_text(json.dumps(raw_doc_old), encoding="utf-8")

    app6, _, bearer6 = create_ui_app(repo, bound_port=43224)
    hdr6 = {"Authorization": f"Bearer {bearer6}"}
    probed_default = "live-newer-model"

    async def _verify_non_clobber() -> None:
        entered_disk_read = threading.Event()
        release_disk_read = threading.Event()

        def _slow_read_cached(repo_root: Path) -> Any:
            res = orig_read_cached(repo_root)
            entered_disk_read.set()
            assert release_disk_read.wait(timeout=3.0)
            return res

        monkeypatch.setattr(settings, "read_cached_domain_models", _slow_read_cached)
        transport = httpx.ASGITransport(app=app6)
        async with httpx.AsyncClient(
            transport=transport,
            base_url=base_url,
            headers=hdr6,
            trust_env=False,
        ) as client:
            cache_only_res: dict[str, Any] = {}

            async def _do_cache_only() -> None:
                resp = await client.post("/api/models/discover", json={"cache_only": True})
                cache_only_res["status"] = resp.status_code
                cache_only_res["body"] = resp.json()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_do_cache_only)
                while not entered_disk_read.is_set():
                    await anyio.sleep(0.01)
                refresh_resp = await client.post("/api/models/discover", json={"refresh": True})
                assert refresh_resp.status_code == 200
                assert refresh_resp.json()["agents"]["agy"]["default_model"] == "live-newer-model"
                release_disk_read.set()

            assert cache_only_res["status"] == 200
            monkeypatch.setattr(settings, "read_cached_domain_models", orig_read_cached)
            after_resp = await client.post("/api/models/discover", json={"cache_only": True})
            assert after_resp.status_code == 200
            assert after_resp.json()["agents"]["agy"]["default_model"] == "live-newer-model"

    anyio.run(_verify_non_clobber)

    # 7) Symlinked model_cache.json returns 403 on cache_only=True.
    outside_cache = tmp_path / "outside_model_cache.json"
    outside_cache.write_text('{"version": 1, "entries": {}}', encoding="utf-8")
    cache_file.unlink()
    os.symlink(outside_cache, cache_file)
    app7, _, bearer7 = create_ui_app(repo, bound_port=43224)
    sym_resp = _asgi_request(
        app7,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers={"Authorization": f"Bearer {bearer7}"},
        json_body={"cache_only": True},
    )
    assert sym_resp.status_code == 403
    _assert_security_headers(sym_resp.headers)


def test_stream_redaction_type_guards_and_replay_ordering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.ui_server as ui_server
    from rika.ui_server import _read_new_stream_lines, _redact_stream_line, serve_ui

    # 1) _redact_stream_line redacts secrets before truncating detail/sub_activity and drops non-strings.
    raw_valid = json.dumps(
        {
            "agent_name": "agy",
            "kind": "tool",
            "text": "Authorization: Bearer sk-textsecret9999",
            "timestamp": "2026-12-16T00:00:00Z",
            "activity": "coding",
            "detail": ("x" * 116) + " sk-detailsecret1234",
            "sub_activity": ("z" * 28) + " sk-subsecret1234",
            "replay": False,
        }
    )
    redacted_replay = json.loads(_redact_stream_line(raw_valid, replay=True))
    assert redacted_replay["replay"] is True
    assert "sk-textsecret9999" not in redacted_replay["text"]
    assert "sk-detailsecret1234" not in redacted_replay["detail"]
    assert "sk-" not in redacted_replay["detail"]
    assert len(redacted_replay["detail"]) == 120
    assert "sk-subsecret1234" not in redacted_replay["sub_activity"]
    assert "sk-" not in redacted_replay["sub_activity"]
    assert len(redacted_replay["sub_activity"]) == 32

    bad_telemetry = json.dumps(
        {
            "agent_name": "agy",
            "kind": "status",
            "text": "ok",
            "timestamp": "2026-12-16T00:00:00Z",
            "activity": 123,
            "detail": ["bad", "list"],
            "sub_activity": "   ",
            "replay": "forged",
        }
    )
    cleaned_bad = json.loads(_redact_stream_line(bad_telemetry, replay=False))
    assert cleaned_bad["replay"] is False
    assert "activity" not in cleaned_bad
    assert "detail" not in cleaned_bad
    assert "sub_activity" not in cleaned_bad

    blank_activity = json.dumps(
        {
            "agent_name": "agy",
            "kind": "status",
            "text": "ok",
            "timestamp": "2026-12-16T00:00:00Z",
            "activity": " \t ",
            "detail": None,
            "sub_activity": True,
        }
    )
    cleaned_blank = json.loads(_redact_stream_line(blank_activity, replay=True))
    assert cleaned_blank["replay"] is True
    assert "activity" not in cleaned_blank
    assert "detail" not in cleaned_blank
    assert "sub_activity" not in cleaned_blank

    # Non-JSON and non-dict JSON fallbacks include redacted text and replay boolean.
    bad_json_out = json.loads(_redact_stream_line("not json sk-rawsecret999", replay=True))
    assert bad_json_out["replay"] is True
    assert "sk-rawsecret999" not in bad_json_out["text"]
    assert "[REDACTED]" in bad_json_out["text"]

    list_json_out = json.loads(_redact_stream_line('["sk-listsecret888"]', replay=False))
    assert list_json_out["replay"] is False
    assert "sk-listsecret888" not in list_json_out["text"]
    assert "[REDACTED]" in list_json_out["text"]

    # 2) _read_new_stream_lines sorts .ndjson files by (st_mtime, name).
    staging_root = tmp_path / "staging"
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True)
    f_z_early = streams_dir / "z_early.ndjson"
    f_a_late = streams_dir / "a_late.ndjson"
    f_b_tie = streams_dir / "b_tie.ndjson"
    f_a_tie = streams_dir / "a_tie.ndjson"

    for path, label, mtime in (
        (f_z_early, "order-1-z-early", 1000.0),
        (f_a_late, "order-2-a-late", 2000.0),
        (f_b_tie, "order-4-b-tie", 3000.0),
        (f_a_tie, "order-3-a-tie", 3000.0),
    ):
        path.write_text(
            json.dumps(
                {
                    "agent_name": "agy",
                    "kind": "stdout",
                    "text": label,
                    "timestamp": "2026-12-16T00:00:00Z",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        os.utime(path, (mtime, mtime))

    emitted = _read_new_stream_lines(
        streams_dir, {}, {}, True, replay=True, staging_root=staging_root
    )
    assert [json.loads(line)["text"] for line in emitted] == [
        "order-1-z-early",
        "order-2-a-late",
        "order-3-a-tie",
        "order-4-b-tie",
    ]
    assert all(json.loads(line)["replay"] is True for line in emitted)

    # 3) Live SSE stream tags initial ?once=1 and connect lines replay=True, appended live lines replay=False.
    repo = tmp_path / "repo"
    _init_council_room(repo)
    live_streams = get_staging_root(repo) / "streams"
    live_streams.mkdir(parents=True, exist_ok=True)
    live_file = live_streams / "council_r1_a1_agy.ndjson"
    live_file.write_text(
        json.dumps(
            {
                "agent_name": "agy",
                "kind": "status",
                "text": "initial replay line",
                "timestamp": "2026-12-16T00:00:01Z",
                "activity": "thinking",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(ui_server, "_STREAM_POLL_STEP_SEC", 0.05)
    monkeypatch.setattr(ui_server, "_STREAM_POLL_STEPS", 1)

    ready_event = threading.Event()
    handles: list[ui_server.UiServerHandle] = []
    server_errors: list[BaseException] = []

    def _on_ready(handle: ui_server.UiServerHandle) -> None:
        handles.append(handle)
        ready_event.set()

    def _run_server() -> None:
        try:
            serve_ui(repo, port=0, on_ready=_on_ready)
        except BaseException as exc:
            server_errors.append(exc)
            ready_event.set()

    server_thread = threading.Thread(target=_run_server, daemon=True)
    server_thread.start()
    assert ready_event.wait(timeout=10.0)
    assert not server_errors, f"serve_ui failed: {server_errors}"
    handle = handles[0]
    try:
        base_url = f"http://127.0.0.1:{handle.port}"
        bearer_hdr = {"Authorization": f"Bearer {handle.bearer_token}"}

        with httpx.Client(base_url=base_url, timeout=5.0, trust_env=False) as client:
            once_resp = client.get("/api/stream?once=1", headers=bearer_hdr)
            assert once_resp.status_code == 200
            once_streams = [
                json.loads(line.removeprefix("data: "))
                for line in once_resp.text.splitlines()
                if line.startswith("data: ") and '"initial replay line"' in line
            ]
            assert len(once_streams) == 1
            assert once_streams[0]["replay"] is True

        replay_seen = threading.Event()
        live_seen = threading.Event()
        stream_events: list[dict[str, Any]] = []
        reader_errors: list[BaseException] = []

        def _read_stream() -> None:
            try:
                with httpx.Client(base_url=base_url, timeout=5.0, trust_env=False) as client:
                    with client.stream("GET", "/api/stream", headers=bearer_hdr) as resp:
                        assert resp.status_code == 200
                        cur_event: str | None = None
                        for raw in resp.iter_lines():
                            if raw.startswith("event: "):
                                cur_event = raw.removeprefix("event: ")
                            elif raw.startswith("data: ") and cur_event == "stream":
                                payload = json.loads(raw.removeprefix("data: "))
                                stream_events.append(payload)
                                if payload.get("text") == "initial replay line":
                                    replay_seen.set()
                                elif payload.get("text") == "live appended line":
                                    live_seen.set()
            except BaseException as exc:
                reader_errors.append(exc)

        reader = threading.Thread(target=_read_stream, daemon=True)
        reader.start()
        assert replay_seen.wait(timeout=3.0), f"Did not see replay line: {stream_events}"

        with live_file.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(
                json.dumps(
                    {
                        "agent_name": "agy",
                        "kind": "status",
                        "text": "live appended line",
                        "timestamp": "2026-12-16T00:00:02Z",
                        "activity": "coding",
                    }
                )
                + "\n"
            )
            fh.flush()

        assert live_seen.wait(timeout=3.0), f"Did not see live line: {stream_events}"
        handle.stop()
        reader.join(timeout=3.0)
        assert not reader.is_alive()
        assert not reader_errors
        assert stream_events[0]["text"] == "initial replay line"
        assert stream_events[0]["replay"] is True
        assert stream_events[1]["text"] == "live appended line"
        assert stream_events[1]["replay"] is False
    finally:
        handle.stop()
        server_thread.join(timeout=5.0)


def test_stream_endpoint_handles_symlinked_streams_dir_and_files_safely(
    tmp_path: Path,
) -> None:
    from rika.ui_server import _read_new_stream_lines, create_ui_app

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "leak.ndjson"
    outside_file.write_text(
        json.dumps(
            {
                "agent_name": "agy",
                "kind": "stdout",
                "text": "Authorization: Bearer sk-outside-leak-9999",
                "timestamp": "2026-12-16T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # 1) Symlinked streams_dir clears offsets/partials and returns [].
    staging_root = tmp_path / "staging"
    staging_root.mkdir()
    sym_streams = staging_root / "streams"
    os.symlink(outside_dir, sym_streams, target_is_directory=True)

    offsets: dict[Path, int] = {sym_streams / "old.ndjson": 12}
    partials: dict[Path, bytes] = {sym_streams / "old.ndjson": b"partial"}
    assert (
        _read_new_stream_lines(
            sym_streams, offsets, partials, False, replay=True, staging_root=staging_root
        )
        == []
    )
    assert offsets == {}
    assert partials == {}

    # 2) Uncontained streams_dir (outside staging_root) clears offsets/partials and returns [].
    uncontained_dir = tmp_path / "other_streams"
    uncontained_dir.mkdir()
    (uncontained_dir / "x.ndjson").write_text('{"text":"nope"}\n', encoding="utf-8")
    offsets2: dict[Path, int] = {uncontained_dir / "x.ndjson": 5}
    partials2: dict[Path, bytes] = {uncontained_dir / "x.ndjson": b"part"}
    assert (
        _read_new_stream_lines(
            uncontained_dir, offsets2, partials2, False, staging_root=staging_root
        )
        == []
    )
    assert offsets2 == {}
    assert partials2 == {}

    # 3) Real streams_dir skips symlinked .ndjson files while tailing regular files cleanly.
    sym_streams.unlink()
    sym_streams.mkdir()
    good_file = sym_streams / "good.ndjson"
    good_file.write_text(
        json.dumps(
            {
                "agent_name": "agy",
                "kind": "stdout",
                "text": "safe line",
                "timestamp": "2026-12-16T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    sym_ndjson = sym_streams / "evil.ndjson"
    os.symlink(outside_file, sym_ndjson)
    offsets3: dict[Path, int] = {sym_ndjson: 10}
    partials3: dict[Path, bytes] = {sym_ndjson: b"stale"}
    lines = _read_new_stream_lines(
        sym_streams, offsets3, partials3, True, replay=True, staging_root=staging_root
    )
    assert len(lines) == 1
    assert json.loads(lines[0])["text"] == "safe line"
    assert sym_ndjson not in offsets3
    assert sym_ndjson not in partials3

    # 4) GET /api/stream?once=1 against a room with symlinked staging streams dir omits secret stream events.
    repo = tmp_path / "repo"
    _init_council_room(repo)
    room_streams = get_staging_root(repo) / "streams"
    os.symlink(outside_dir, room_streams, target_is_directory=True)

    app, _, bearer_token = create_ui_app(repo, bound_port=43225)
    resp = _asgi_request(
        app,
        "GET",
        "/api/stream?once=1",
        base_url="http://127.0.0.1:43225",
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    assert resp.status_code == 200
    assert "event: snapshot\n" in resp.text
    assert "event: stream\n" not in resp.text
    assert "sk-outside-leak-9999" not in resp.text


def test_read_new_stream_lines_and_stream_endpoint_handle_oserror_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.ui_server as ui_server
    from rika.ui_server import _read_new_stream_lines, create_ui_app, serve_ui

    staging_root = tmp_path / "staging"
    streams_dir = staging_root / "streams"
    streams_dir.mkdir(parents=True)
    good_file = streams_dir / "good.ndjson"
    good_file.write_text(
        json.dumps(
            {
                "agent_name": "agy",
                "kind": "stdout",
                "text": "healthy line",
                "timestamp": "2026-12-16T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # 1) streams_dir.glob() raising OSError clears offsets/partials and returns [].
    offsets: dict[Path, int] = {good_file: 7}
    partials: dict[Path, bytes] = {good_file: b"partial"}
    orig_glob = Path.glob

    def _glob_raises(self: Path, pattern: str, *args: Any, **kwargs: Any) -> Any:
        if self == streams_dir:
            raise OSError("transient glob failure")
        return orig_glob(self, pattern, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "glob", _glob_raises)
        assert (
            _read_new_stream_lines(
                streams_dir, offsets, partials, False, staging_root=staging_root
            )
            == []
        )
    assert offsets == {}
    assert partials == {}

    # Also verify OSError raised mid-iteration of the glob generator is caught safely.
    def _glob_iter_raises(self: Path, pattern: str, *args: Any, **kwargs: Any) -> Any:
        if self == streams_dir:
            def _gen() -> Any:
                yield good_file
                raise OSError("directory vanished mid-glob")

            return _gen()
        return orig_glob(self, pattern, *args, **kwargs)

    offsets = {good_file: 7}
    partials = {good_file: b"partial"}
    with monkeypatch.context() as mp:
        mp.setattr(Path, "glob", _glob_iter_raises)
        assert (
            _read_new_stream_lines(
                streams_dir, offsets, partials, False, staging_root=staging_root
            )
            == []
        )
    assert offsets == {}
    assert partials == {}

    # 2) is_link_or_junction(entry) raising OSError skips only that entry.
    bad_entry = streams_dir / "bad.ndjson"
    bad_entry.write_text('{"text":"skip"}\n', encoding="utf-8")
    orig_is_link = ui_server.is_link_or_junction

    def _entry_is_link_raises(path: Path) -> bool:
        if path == bad_entry:
            raise OSError("permission denied on entry")
        return orig_is_link(path)

    with monkeypatch.context() as mp:
        mp.setattr(ui_server, "is_link_or_junction", _entry_is_link_raises)
        lines = _read_new_stream_lines(
            streams_dir, {}, {}, True, replay=True, staging_root=staging_root
        )
    assert [json.loads(line)["text"] for line in lines] == ["healthy line"]

    # 3) stream_endpoint initial _read_new_stream_lines OSError emits `event: error` cleanly.
    repo = tmp_path / "repo"
    _init_council_room(repo)
    app, _, bearer_token = create_ui_app(repo, bound_port=43226)
    bearer_hdr = {"Authorization": f"Bearer {bearer_token}"}

    def _initial_read_raises(*args: Any, **kwargs: Any) -> list[str]:
        raise OSError("initial stream read failed")

    with monkeypatch.context() as mp:
        mp.setattr(ui_server, "_read_new_stream_lines", _initial_read_raises)
        err_resp = _asgi_request(
            app,
            "GET",
            "/api/stream?once=1",
            base_url="http://127.0.0.1:43226",
            headers=bearer_hdr,
        )
    assert err_resp.status_code == 200
    assert "event: snapshot\n" in err_resp.text
    assert "event: error\n" in err_resp.text
    assert "initial stream read failed" in err_resp.text

    # 4) stream_endpoint live poll OSError passes without killing the SSE connection.
    monkeypatch.setattr(ui_server, "_STREAM_POLL_STEP_SEC", 0.05)
    monkeypatch.setattr(ui_server, "_STREAM_POLL_STEPS", 1)

    poll_calls = 0

    def _flaky_live_read(*args: Any, **kwargs: Any) -> list[str]:
        nonlocal poll_calls
        poll_calls += 1
        if poll_calls == 1:
            return []
        if poll_calls == 2:
            raise OSError("transient live poll failure")
        return [
            json.dumps(
                {
                    "agent_name": "agy",
                    "kind": "status",
                    "text": "recovered live line",
                    "timestamp": "2026-12-16T00:00:05Z",
                    "replay": False,
                }
            )
        ]

    monkeypatch.setattr(ui_server, "_read_new_stream_lines", _flaky_live_read)

    ready_event = threading.Event()
    handles: list[ui_server.UiServerHandle] = []
    server_errors: list[BaseException] = []

    def _on_ready(handle: ui_server.UiServerHandle) -> None:
        handles.append(handle)
        ready_event.set()

    def _run_server() -> None:
        try:
            serve_ui(repo, port=0, on_ready=_on_ready)
        except BaseException as exc:
            server_errors.append(exc)
            ready_event.set()

    server_thread = threading.Thread(target=_run_server, daemon=True)
    server_thread.start()
    assert ready_event.wait(timeout=10.0)
    assert not server_errors
    handle = handles[0]
    try:
        recovered_seen = threading.Event()
        stream_events: list[dict[str, Any]] = []
        reader_errors: list[BaseException] = []
        live_url = f"http://127.0.0.1:{handle.port}"
        live_hdr = {"Authorization": f"Bearer {handle.bearer_token}"}

        def _read_live() -> None:
            try:
                with httpx.Client(base_url=live_url, timeout=5.0, trust_env=False) as client:
                    with client.stream("GET", "/api/stream", headers=live_hdr) as resp:
                        assert resp.status_code == 200
                        cur_event: str | None = None
                        for raw in resp.iter_lines():
                            if raw.startswith("event: "):
                                cur_event = raw.removeprefix("event: ")
                            elif raw.startswith("data: ") and cur_event == "stream":
                                payload = json.loads(raw.removeprefix("data: "))
                                stream_events.append(payload)
                                if payload.get("text") == "recovered live line":
                                    recovered_seen.set()
            except BaseException as exc:
                reader_errors.append(exc)

        reader = threading.Thread(target=_read_live, daemon=True)
        reader.start()
        assert recovered_seen.wait(timeout=4.0), f"Did not recover after poll OSError: {stream_events}"
        handle.stop()
        reader.join(timeout=3.0)
        assert not reader.is_alive()
        assert not reader_errors
        assert poll_calls >= 3
        assert stream_events[0]["text"] == "recovered live line"
    finally:
        handle.stop()
        server_thread.join(timeout=5.0)


def test_discover_models_cache_only_does_not_evict_concurrent_cross_fingerprint_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings
    from rika.adapters import AgentDiscoveryResult, ModelOption
    from rika.config import load_config
    from rika.ui_server import create_ui_app

    repo = tmp_path / "repo"
    init_blackboard(repo)
    bin_v1 = tmp_path / "agy_v1.py"
    bin_v1.write_text("# v1\n", encoding="utf-8")
    bin_v2 = tmp_path / "agy_v2.py"
    bin_v2.write_text("# v2\n", encoding="utf-8")

    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: (
            [sys.executable, str(tmp_path / p.binary)]
            if p.adapter == "agy" and p.binary
            else ([sys.executable, str(bin_v1)] if p.adapter == "agy" else None)
        ),
    )

    class _StubAgy:
        def __init__(self, name: str, model_id: str) -> None:
            self.name = name
            self.model_id = model_id

        async def discover_models(self) -> AgentDiscoveryResult:
            return AgentDiscoveryResult(
                agent_name=self.name,
                adapter="agy",
                available=True,
                default_model=self.model_id,
                models=[ModelOption(id=self.model_id, label=self.model_id)],
                detail="ok",
            )

    orig_get_adapter = settings.get_adapter
    monkeypatch.setattr(
        settings,
        "get_adapter",
        lambda name, prof, default_cooldown_sec=300: (
            _StubAgy(name, "model-v1" if not prof.binary else "model-v2")
            if prof.adapter == "agy"
            else orig_get_adapter(name, prof, default_cooldown_sec=default_cooldown_sec)
        ),
    )

    base_url = "http://127.0.0.1:43227"
    app_seed, _, bearer_seed = create_ui_app(repo, bound_port=43227)
    seed_resp = _asgi_request(
        app_seed,
        "POST",
        "/api/models/discover",
        base_url=base_url,
        headers={"Authorization": f"Bearer {bearer_seed}"},
        json_body={"refresh": True},
    )
    assert seed_resp.status_code == 200
    assert seed_resp.json()["agents"]["agy"]["default_model"] == "model-v1"

    app, _, bearer = create_ui_app(repo, bound_port=43227)
    hdr = {"Authorization": f"Bearer {bearer}"}
    orig_read_cached = settings.read_cached_domain_models

    async def _run_race() -> None:
        entered_disk_read = threading.Event()
        release_disk_read = threading.Event()
        disk_read_calls = 0

        def _slow_read_cached_v1(repo_root: Path) -> Any:
            nonlocal disk_read_calls
            disk_read_calls += 1
            res = orig_read_cached(repo_root)
            entered_disk_read.set()
            assert release_disk_read.wait(timeout=3.0)
            return res

        async def _probe_v2_in_mem_only(repo_root: Path) -> tuple[Any, dict[str, Any]]:
            cfg = load_config(repo_root / ".rika")
            fp = settings.compute_discovery_fingerprint(cfg)
            return fp, {
                "discovered_at": "2026-12-16T01:00:00Z",
                "agents": {
                    "agy": {
                        "agent_name": "agy",
                        "adapter": "agy",
                        "available": True,
                        "default_model": "model-v2-live",
                        "models": [{"id": "model-v2-live", "label": "Model V2 Live"}],
                        "detail": "",
                    }
                },
            }

        monkeypatch.setattr(settings, "read_cached_domain_models", _slow_read_cached_v1)
        monkeypatch.setattr(settings, "discover_domain_models", _probe_v2_in_mem_only)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url=base_url,
            headers=hdr,
            trust_env=False,
        ) as client:
            cache_only_out: dict[str, Any] = {}

            async def _do_cache_only() -> None:
                resp = await client.post("/api/models/discover", json={"cache_only": True})
                cache_only_out["status"] = resp.status_code
                cache_only_out["body"] = resp.json()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_do_cache_only)
                while not entered_disk_read.is_set():
                    await anyio.sleep(0.01)

                # Mutate binary so refresh=True computes fp_new != fp_old and updates cached_discovery.
                cfg_path = repo / ".rika" / "config.toml"
                cfg_path.write_text(
                    cfg_path.read_text(encoding="utf-8").replace(
                        'binary = ""', f'binary = "{bin_v2.name}"', 1
                    ),
                    encoding="utf-8",
                )
                refresh_resp = await client.post(
                    "/api/models/discover", json={"refresh": True}
                )
                assert refresh_resp.status_code == 200
                assert (
                    refresh_resp.json()["agents"]["agy"]["default_model"]
                    == "model-v2-live"
                )
                release_disk_read.set()

            assert cache_only_out["status"] == 200
            assert cache_only_out["body"]["agents"]["agy"]["default_model"] == "model-v1"
            assert disk_read_calls == 1

            # Follow-up cache_only=True for fp_new must hit in-memory cache without touching disk.
            def _counting_read_cached(repo_root: Path) -> Any:
                nonlocal disk_read_calls
                disk_read_calls += 1
                return orig_read_cached(repo_root)

            monkeypatch.setattr(settings, "read_cached_domain_models", _counting_read_cached)
            follow_up = await client.post(
                "/api/models/discover", json={"cache_only": True}
            )
            assert follow_up.status_code == 200
            assert follow_up.json()["cached"] is True
            assert follow_up.json()["stale"] is False
            assert follow_up.json()["agents"]["agy"]["default_model"] == "model-v2-live"
            assert disk_read_calls == 1

    anyio.run(_run_race)




