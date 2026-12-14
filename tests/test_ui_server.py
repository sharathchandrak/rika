"""Tests for Rika authenticated 127.0.0.1 Starlette + SSE UI server."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import threading
import time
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

