"""Tests for Rika CSP-compliant vanilla 3-column static Web UI assets."""

from __future__ import annotations

import re
import shutil
import subprocess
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


def test_app_js_inspector_seq_prevents_stale_and_cleared_overwrites() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    app_js_path = STATIC_DIR / "app.js"
    node_script = """
const fs = require("fs");
const vm = require("vm");

function makeElement(tag = "div") {
  const el = {
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    value: "",
    checked: false,
    disabled: false,
    childNodes: [],
    listeners: {},
    classList: {
      add() {},
      remove() {},
      toggle() {},
    },
    appendChild(child) {
      this.childNodes.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) this.childNodes.splice(idx, 1);
      return child;
    },
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    },
    dispatchEvent(type, ev = {}) {
      for (const fn of this.listeners[type] || []) {
        fn({ preventDefault() {}, ...ev });
      }
    },
  };
  Object.defineProperty(el, "firstChild", {
    get() {
      return this.childNodes[0] || null;
    },
  });
  return el;
}

const elements = {};
for (const id of [
  "action-feedback",
  "sse-badge",
  "room-name-badge",
  "room-phase",
  "room-status",
  "room-round",
  "room-decisions-rev",
  "room-quorum",
  "agent-list",
  "decisions-list",
  "decisions-md-view",
  "rounds-list",
  "brief-content",
  "artifacts-list",
  "worktrees-list",
  "events-list",
  "manifest-view",
  "sse-stream-feed",
  "heartbeat-meta",
  "inspector-title",
  "inspector-output",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "critique-form",
  "retry-form",
  "bakeoff-form",
  "clean-form",
  "lock-form",
]) {
  elements[id] = makeElement();
}

const docListeners = {};
const document = {
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  querySelectorAll() {
    return [];
  },
  addEventListener(type, fn) {
    (docListeners[type] ||= []).push(fn);
  },
};

function FakeEventSource() {}
FakeEventSource.CLOSED = 2;
FakeEventSource.prototype.addEventListener = function () {};
FakeEventSource.prototype.close = function () {};

const pendingInspector = [];
const fetch = (url) => {
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        room: { name: "default", phase: "COUNCIL", status: "IDLE", current_round: 1, decisions_rev: 0 },
        quorum: { min_quorum: 2, effective_quorum: 2 },
        brief_md: "brief",
        decisions_md: "",
        manifest_md: "",
        decisions: [],
        agents: [],
        rounds: [],
        events: [],
        artifacts: [
          { round_no: 1, agent_name: "agy", path: ".rika/artifacts/r1_agy.md" },
          { round_no: 1, agent_name: "codex", path: ".rika/artifacts/r1_codex.md" },
        ],
        worktrees: [
          { id: 7, agent_name: "agy", run_id: "run-7", status: "PASSED", has_diff: true },
        ],
      }),
    });
  }
  return new Promise((resolve, reject) => {
    pendingInspector.push({ url, resolve, reject });
  });
};

const context = {
  document,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Array,
  Object,
  Promise,
  encodeURIComponent,
};

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

function collectButtons(root) {
  const out = [];
  if (root.tagName === "BUTTON") out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectButtons(ch));
  }
  return out;
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 10));

  const artButtons = collectButtons(elements["artifacts-list"]);
  const diffButton = collectButtons(elements["worktrees-list"])[0];
  if (artButtons.length !== 2 || !diffButton) {
    throw new Error("Missing rendered buttons");
  }

  // 1) Out-of-order responses: start slow (artButtons[0]=codex), then fast (artButtons[1]=agy); resolve agy first, then codex
  artButtons[0].dispatchEvent("click");
  artButtons[1].dispatchEvent("click");
  if (pendingInspector.length !== 2) {
    throw new Error("Expected 2 pending fetches, got " + pendingInspector.length);
  }
  pendingInspector[1].resolve({ ok: true, status: 200, text: async () => "agy newer" });
  await new Promise((r) => setTimeout(r, 10));
  pendingInspector[0].resolve({ ok: true, status: 200, text: async () => "codex stale" });
  await new Promise((r) => setTimeout(r, 10));

  if (elements["inspector-output"].textContent !== "agy newer") {
    throw new Error("Stale fetch overwrote newer output: " + elements["inspector-output"].textContent);
  }
  if (elements["inspector-title"].textContent !== "Artifact: r1_agy.md") {
    throw new Error("Unexpected title: " + elements["inspector-title"].textContent);
  }

  // 2) Clear mid-fetch: start diff fetch, click Clear, then resolve/reject stale fetch
  diffButton.dispatchEvent("click");
  elements["inspector-clear-btn"].dispatchEvent("click");
  pendingInspector[2].resolve({ ok: true, status: 200, text: async () => "late diff" });
  await new Promise((r) => setTimeout(r, 10));

  if (elements["inspector-title"].textContent !== "Inspector") {
    throw new Error("Late fetch overwrote cleared title: " + elements["inspector-title"].textContent);
  }
  if (elements["inspector-output"].textContent !== "Select an artifact or worktree diff to inspect.") {
    throw new Error("Late fetch overwrote cleared output: " + elements["inspector-output"].textContent);
  }

  // 3) Clear mid-fetch followed by error rejection
  artButtons[0].dispatchEvent("click");
  elements["inspector-clear-btn"].dispatchEvent("click");
  pendingInspector[3].reject(new Error("aborted"));
  await new Promise((r) => setTimeout(r, 10));

  if (elements["inspector-output"].textContent !== "Select an artifact or worktree diff to inspect.") {
    throw new Error("Rejected fetch overwrote cleared output: " + elements["inspector-output"].textContent);
  }
  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin, "-e", node_script, str(app_js_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "PASS" in proc.stdout

