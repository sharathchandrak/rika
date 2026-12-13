"""Tests for Rika CSP-compliant vanilla 3-column static Web UI assets."""

from __future__ import annotations

import re
from pathlib import Path

import anyio
import httpx
import pytest

from rika.blackboard import init_blackboard

STATIC_DIR = Path(__file__).resolve().parents[1] / "src" / "rika" / "static"


def test_static_ui_assets_exist_follow_csp_and_forbid_unsafe_dom() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    assert '<script src="/static/app.js"' in html
    assert '<link rel="stylesheet" href="/static/styles.css"' in html
    assert "style=" not in html and "onclick=" not in html and "<style" not in html

    # No inline <script> blocks without a src attribute, and no inline on* handlers.
    script_tags = re.findall(r"<script\b[^>]*>", html, flags=re.IGNORECASE)
    assert len(script_tags) == 1
    assert 'src="/static/app.js"' in script_tags[0]
    assert not re.search(r"\son[a-z]+\s*=", html, flags=re.IGNORECASE)

    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "eval(",
        "new Function",
        'setAttribute("style"',
        "setAttribute('style'",
        "document.write",
        "javascript:",
    ):
        assert forbidden not in js, f"Forbidden DOM/CSP pattern found in app.js: {forbidden}"

    assert "EventSource" in js and "textContent" in js and "/api/stream" in js
    assert len(css.strip()) > 0

    for endpoint in (
        "/api/state",
        "/api/stream",
        "/api/artifacts/",
        "/api/worktrees/",
        "/api/council",
        "/api/critique",
        "/api/retry",
        "/api/lock",
        "/api/bakeoff",
        "/api/clean",
    ):
        assert endpoint in js, f"Missing endpoint reference in app.js: {endpoint}"

    for sse_event in ("snapshot", "stream", "heartbeat"):
        assert sse_event in js, f"Missing SSE event handler in app.js: {sse_event}"


def test_hidden_utility_rule_follows_all_display_declarations() -> None:
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    hidden_match = re.search(r"\.hidden\s*\{\s*display\s*:\s*none\s*;\s*\}", css)
    assert hidden_match is not None, "Missing .hidden { display: none; } rule"

    # No selector declared after .hidden may specify a `display:` property that
    # could override `.hidden` at equal specificity (e.g. `.stack-list`).
    trailing_css = css[hidden_match.end() :]
    assert not re.search(r"\bdisplay\s*:", trailing_css), (
        "Found `display:` declaration after `.hidden` rule in styles.css"
    )
    assert ".stack-list" in css[: hidden_match.start()]


def test_static_ui_served_over_authenticated_asgi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))

    repo = tmp_path / "repo"
    init_blackboard(repo)

    from rika.ui_server import create_ui_app

    app, _, bearer_token = create_ui_app(repo, bound_port=43215)
    auth_hdr = {"Authorization": f"Bearer {bearer_token}"}

    async def _fetch(path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:43215",
            trust_env=False,
        ) as client:
            return await client.get(path, headers=auth_hdr)

    for path, expected_ct, snippet in (
        ("/", "text/html", "/static/app.js"),
        ("/static/styles.css", "text/css", "grid"),
        ("/static/app.js", "javascript", "EventSource"),
    ):
        resp = anyio.run(_fetch, path)
        assert resp.status_code == 200, f"Unexpected status for {path}: {resp.status_code}"
        assert expected_ct in resp.headers.get("content-type", "")
        assert snippet in resp.text
        assert resp.headers.get("content-security-policy") == (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("referrer-policy") == "no-referrer"
