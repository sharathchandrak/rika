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
    assert "<title>Rika Domain</title>" in html
    assert "Rika Domain" in html
    assert "Domain State" in html
    assert "detect-models-btn" in html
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
        "/api/agents/",
        "/api/models/discover",
    ):
        assert endpoint in js, f"Missing endpoint reference in app.js: {endpoint}"
    assert "detect-models-btn" in js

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


_NODE_MAKE_ELEMENT_JS = """
function makeElement(tag = "div") {
  const classes = new Set();
  const attributes = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    type: "",
    title: "",
    htmlFor: "",
    textContent: "",
    value: "",
    checked: false,
    disabled: false,
    dataset: {},
    childNodes: [],
    listeners: {},
    classList: {
      add(...names) {
        for (const name of names) {
          if (name) classes.add(name);
        }
      },
      remove(...names) {
        for (const name of names) {
          classes.delete(name);
        }
      },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) {
            classes.delete(name);
            return false;
          }
          classes.add(name);
          return true;
        }
        if (force) {
          classes.add(name);
          return true;
        }
        classes.delete(name);
        return false;
      },
      contains(name) {
        return classes.has(name);
      },
    },
    setAttribute(name, value) {
      attributes[name] = String(value);
      if (name === "id") this.id = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(attributes, name)
        ? attributes[name]
        : null;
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
  Object.defineProperty(el, "className", {
    get() {
      return Array.from(classes).join(" ");
    },
    set(val) {
      classes.clear();
      for (const token of String(val || "").trim().split(/\\s+/)) {
        if (token) classes.add(token);
      }
    },
    enumerable: true,
  });
  Object.defineProperty(el, "firstChild", {
    get() {
      return this.childNodes[0] || null;
    },
  });
  Object.defineProperty(el, "children", {
    get() {
      return this.childNodes;
    },
  });
  return el;
}
"""


def _run_app_js_in_node(script_body: str) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    app_js_path = STATIC_DIR / "app.js"
    proc = subprocess.run(
        [node_bin, "-e", _NODE_MAKE_ELEMENT_JS + "\n" + script_body, str(app_js_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "PASS" in proc.stdout


def test_app_js_inspector_seq_prevents_stale_and_cleared_overwrites() -> None:
    node_script = """
const fs = require("fs");
const vm = require("vm");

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
  "detect-models-btn",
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
const fetch = (url, opts) => {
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
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  return new Promise((resolve, reject) => {
    pendingInspector.push({ url, opts, resolve, reject });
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
    _run_app_js_in_node(node_script)


def test_app_js_agent_reconciliation_preserves_drafts_and_enforces_phase_actions() -> None:
    node_script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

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
  "sse-stream-feed",
  "heartbeat-meta",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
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
elements["action-feedback"].className = "feedback-banner hidden";

const actionButtons = {};
const actionButtonList = [];
for (const action of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
  const btn = makeElement("button");
  btn.dataset.action = action;
  btn.setAttribute("data-action", action);
  actionButtons[action] = btn;
  actionButtonList.push(btn);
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
  querySelectorAll(selector) {
    if (selector === "button[data-action]") {
      return actionButtonList;
    }
    return [];
  },
  addEventListener(type, fn) {
    (docListeners[type] ||= []).push(fn);
  },
};

let latestEventSource = null;
function FakeEventSource(url) {
  this.url = url;
  this.listeners = {};
  this.readyState = 1;
  latestEventSource = this;
}
FakeEventSource.CLOSED = 2;
FakeEventSource.prototype.addEventListener = function (type, fn) {
  (this.listeners[type] ||= []).push(fn);
};
FakeEventSource.prototype.emit = function (type, ev) {
  for (const fn of this.listeners[type] || []) {
    fn(ev);
  }
};
FakeEventSource.prototype.close = function () {
  this.readyState = 2;
};

let currentState = {
  room: { name: "", phase: "INIT", status: "IDLE", current_round: 0, decisions_rev: 0 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "Initial brief",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "READY",
      turns: 1,
      cooldown_until: null,
      last_error: null,
      configured_model: null,
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: ["none", "low", "medium", "high", "xhigh", "max"],
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: "gpt-5.3-codex",
      configured_effort: "medium",
      reported_model: null,
      configurable: true,
      effort_options: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
    },
    {
      name: "legacy_bot",
      adapter: "legacy_bot",
      enabled: false,
      status: "READY",
      turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: null,
      configured_effort: null,
      reported_model: null,
      configurable: false,
      effort_options: [],
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

const fetchCalls = [];
let nextAgentSaveResponse = null;
const fetch = (url, opts = {}) => {
  const parsedBody = opts.body ? JSON.parse(opts.body) : null;
  fetchCalls.push({ url, method: opts.method || "GET", body: parsedBody });
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => currentState,
    });
  }
  if (url === "/api/models/discover") {
    if (parsedBody && parsedBody.cache_only) {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({ cached: false, discovered_at: null, agents: null }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        cached: false,
        discovered_at: "2026-12-15T12:00:00Z",
        agents: {
          agy: {
            agent_name: "agy",
            adapter: "agy",
            available: true,
            default_model: "gemini-2.5-pro",
            models: [
              { id: "gemini-3-pro", label: "Gemini 3 Pro" },
              { id: "gemini-2.5-flash", label: "Gemini 2.5 Flash" },
            ],
            detail: "",
          },
          codex: {
            agent_name: "codex",
            adapter: "codex",
            available: false,
            default_model: null,
            models: [],
            detail: "codex binary not found <img src=x onerror=alert(1)>",
          },
        },
      }),
    });
  }
  if (url === "/api/council") {
    currentState = JSON.parse(JSON.stringify(currentState));
    currentState.room.phase = "COUNCIL";
    currentState.room.current_round = 1;
    currentState.rounds = [{ round_no: 1, status: "COMPLETED" }];
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ status: "COMPLETED" }),
    });
  }
  if (url.startsWith("/api/agents/")) {
    const resp = nextAgentSaveResponse;
    return Promise.resolve(resp);
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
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

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByTag(ch, tag));
  }
  return out;
}

function findFirstByClass(root, cls) {
  if (root.classList && root.classList.contains(cls)) return root;
  for (const ch of root.childNodes || []) {
    const found = findFirstByClass(ch, cls);
    if (found) return found;
  }
  return null;
}

(async () => {
  // 1) Initial DOMContentLoaded disables all button[data-action] immediately and fires silent cache_only discover.
  let resolveStateOnInit;
  const origFetch = context.fetch;
  let holdInitialState = true;
  context.fetch = (url, opts) => {
    if (url === "/api/state" && holdInitialState) {
      fetchCalls.push({ url, method: (opts && opts.method) || "GET", body: null });
      return new Promise((resolve) => {
        resolveStateOnInit = resolve;
      });
    }
    return origFetch(url, opts);
  };

  for (const fn of docListeners["DOMContentLoaded"] || []) fn();

  for (const action of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
    assert.strictEqual(actionButtons[action].disabled, true, action + " should be disabled before snapshot");
    assert.ok(actionButtons[action].title.length > 0, action + " should have disabled tooltip before snapshot");
  }

  // Let cache_only preload resolve before /api/state arrives; action-feedback must stay hidden.
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(elements["action-feedback"].classList.contains("hidden"), true);
  const preloadCall = fetchCalls.find((c) => c.url === "/api/models/discover");
  assert.ok(preloadCall, "Missing initial cache_only discovery call");
  assert.deepStrictEqual(preloadCall.body, { cache_only: true });

  // Resolve initial /api/state (INIT phase, round 0, quorum 2).
  holdInitialState = false;
  resolveStateOnInit({ ok: true, status: 200, json: async () => currentState });
  await new Promise((r) => setTimeout(r, 10));

  assert.strictEqual(elements["room-name-badge"].textContent, "default");
  assert.strictEqual(actionButtons.council.disabled, false);
  assert.strictEqual(actionButtons.clean.disabled, false);
  assert.strictEqual(actionButtons.critique.disabled, true);
  assert.strictEqual(actionButtons.retry.disabled, true);
  assert.strictEqual(actionButtons.lock.disabled, true);
  assert.strictEqual(actionButtons.bakeoff.disabled, true);

  // 2) Detect Models button triggers refresh:true without locking Phase Actions.
  elements["detect-models-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  const refreshCall = fetchCalls.filter((c) => c.url === "/api/models/discover")[1];
  assert.deepStrictEqual(refreshCall.body, { refresh: true });
  assert.strictEqual(actionButtons.council.disabled, false);

  const agentRows = elements["agent-list"].children;
  assert.strictEqual(agentRows.length, 3);
  const agyLi = agentRows[0];
  const codexLi = agentRows[1];
  const legacyLi = agentRows[2];
  assert.strictEqual(agyLi.dataset.agent, "agy");

  const agyMeta = findFirstByClass(agyLi, "list-item-meta");
  assert.strictEqual(agyMeta.textContent, "model: CLI default (detected: gemini-2.5-pro) | turns: 1");

  const codexDiscovery = findFirstByClass(codexLi, "agent-discovery-detail");
  assert.strictEqual(codexDiscovery.classList.contains("hidden"), false);
  assert.ok(codexDiscovery.textContent.includes("<img src=x onerror=alert(1)>"));

  const legacyButtons = collectByTag(legacyLi, "button");
  const legacyConfigureBtn = legacyButtons.find((b) => b.textContent === "Configure" || b.textContent === "Close");
  assert.ok(legacyConfigureBtn && legacyConfigureBtn.classList.contains("hidden"));

  // Open Configure on agy, edit draft values, then emit 1 Hz SSE snapshot.
  const agyButtons = collectByTag(agyLi, "button");
  const agyConfigureBtn = agyButtons[0];
  assert.strictEqual(agyConfigureBtn.textContent, "Configure");
  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(agyConfigureBtn.textContent, "Close");

  const agyEditor = findFirstByClass(agyLi, "agent-editor");
  assert.strictEqual(agyEditor.classList.contains("hidden"), false);

  const agyInputs = collectByTag(agyEditor, "input");
  const enabledInput = agyInputs.find((i) => i.type === "checkbox");
  const modelInput = agyInputs.find((i) => i.type === "text");
  const effortSelect = collectByTag(agyEditor, "select")[0];
  const datalistEl = collectByTag(agyEditor, "datalist")[0];
  assert.ok(enabledInput && modelInput && effortSelect && datalistEl);
  assert.strictEqual(modelInput.getAttribute("list"), datalistEl.id);
  assert.strictEqual(datalistEl.children.length, 3);
  assert.strictEqual(effortSelect.children.length, 7); // "" CLI default + 6 options

  const datalistOpt0Before = datalistEl.children[0];
  const effortOpt0Before = effortSelect.children[0];

  enabledInput.checked = false;
  enabledInput.dispatchEvent("change");
  modelInput.value = "gemini-3-pro";
  modelInput.dispatchEvent("input");
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");

  const sseState1 = JSON.parse(JSON.stringify(currentState));
  sseState1.agents[0].reported_model = "gemini-2.5-pro";
  sseState1.agents[1].reported_model = "gpt-5.2";
  latestEventSource.emit("snapshot", { data: JSON.stringify(sseState1) });

  assert.strictEqual(elements["agent-list"].children[0], agyLi, "1 Hz SSE rebuilt <li> instead of reconciling in place");
  assert.strictEqual(agyEditor.classList.contains("hidden"), false, "Editor closed during SSE tick");
  assert.strictEqual(enabledInput.checked, false, "Enabled draft lost during SSE tick");
  assert.strictEqual(modelInput.value, "gemini-3-pro", "Model draft lost during SSE tick");
  assert.strictEqual(effortSelect.value, "high", "Effort draft lost during SSE tick");
  assert.strictEqual(datalistEl.children[0], datalistOpt0Before, "<datalist> options rebuilt despite unchanged key");
  assert.strictEqual(effortSelect.children[0], effortOpt0Before, "<select> options rebuilt despite unchanged key");

  assert.strictEqual(agyMeta.textContent, "model: CLI default (reported: gemini-2.5-pro) | turns: 1");
  const codexMeta = findFirstByClass(codexLi, "list-item-meta");
  assert.strictEqual(codexMeta.textContent, "model: gpt-5.3-codex (reported: gpt-5.2) | effort: medium | turns: 0");

  // 3) Cancel clears draft and resets inputs; Save failure preserves draft; Save success closes editor.
  const editorBtns = collectByTag(agyEditor, "button");
  const saveBtn = editorBtns.find((b) => b.textContent === "Save");
  const cancelBtn = editorBtns.find((b) => b.textContent === "Cancel");
  assert.ok(saveBtn && cancelBtn);

  cancelBtn.dispatchEvent("click");
  assert.strictEqual(agyEditor.classList.contains("hidden"), true);
  assert.strictEqual(agyConfigureBtn.textContent, "Configure");
  assert.strictEqual(enabledInput.checked, true);
  assert.strictEqual(modelInput.value, "");
  assert.strictEqual(effortSelect.value, "");

  // Re-open, edit invalid draft, fail Save -> keep editor & draft open.
  agyConfigureBtn.dispatchEvent("click");
  modelInput.value = "../bad";
  modelInput.dispatchEvent("input");
  nextAgentSaveResponse = {
    ok: false,
    status: 400,
    json: async () => ({ error: "Invalid model identifier" }),
  };
  saveBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));

  assert.strictEqual(agyEditor.classList.contains("hidden"), false, "Failed save must keep editor open");
  assert.strictEqual(modelInput.value, "../bad", "Failed save must preserve draft");
  assert.ok(elements["action-feedback"].textContent.includes("Invalid model identifier"));

  // Fix draft, succeed Save -> POST /api/agents/agy, close editor, refresh state.
  modelInput.value = "gemini-3-pro";
  modelInput.dispatchEvent("input");
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");
  enabledInput.checked = true;
  enabledInput.dispatchEvent("change");

  currentState = JSON.parse(JSON.stringify(currentState));
  currentState.agents[0].configured_model = "gemini-3-pro";
  currentState.agents[0].configured_effort = "high";

  nextAgentSaveResponse = {
    ok: true,
    status: 200,
    json: async () => ({
      agent_name: "agy",
      adapter: "agy",
      enabled: true,
      configured_model: "gemini-3-pro",
      configured_effort: "high",
      session_archived: true,
    }),
  };
  saveBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));

  const saveCall = fetchCalls.find((c) => c.url === "/api/agents/agy" && c.body && c.body.model === "gemini-3-pro");
  assert.ok(saveCall);
  assert.deepStrictEqual(saveCall.body, { enabled: true, model: "gemini-3-pro", effort: "high" });
  assert.strictEqual(agyEditor.classList.contains("hidden"), true);
  assert.strictEqual(agyMeta.textContent, "model: gemini-3-pro | effort: high | turns: 1");

  // Phase/lease/quorum availability matrix via SSE snapshots.
  const emitPhase = (overrides) => {
    const s = JSON.parse(JSON.stringify(currentState));
    Object.assign(s, overrides);
    if (overrides.room) s.room = Object.assign({}, currentState.room, overrides.room);
    if (overrides.quorum) s.quorum = Object.assign({}, currentState.quorum, overrides.quorum);
    latestEventSource.emit("snapshot", { data: JSON.stringify(s) });
  };

  // lease_active: true disables all 6
  emitPhase({ lease_active: true });
  for (const a of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
    assert.strictEqual(actionButtons[a].disabled, true);
    assert.strictEqual(actionButtons[a].title, "Domain lease active");
  }

  // effective_quorum === 0 in COUNCIL with PARTIAL_OK
  emitPhase({
    lease_active: false,
    room: { phase: "COUNCIL", status: "IDLE", current_round: 1 },
    quorum: { min_quorum: 2, effective_quorum: 0 },
    rounds: [{ round_no: 1, status: "PARTIAL_OK" }],
  });
  assert.strictEqual(actionButtons.council.disabled, true);
  assert.strictEqual(actionButtons.critique.disabled, true);
  assert.strictEqual(actionButtons.critique.title, "Enable at least one agent");
  assert.strictEqual(actionButtons.retry.disabled, true);
  assert.strictEqual(actionButtons.retry.title, "Enable at least one agent");
  assert.strictEqual(actionButtons.lock.disabled, false);
  assert.strictEqual(actionButtons.bakeoff.disabled, true);
  assert.strictEqual(actionButtons.clean.disabled, false);

  // INIT + QUORUM_NOT_MET -> retry enabled, council disabled
  emitPhase({
    room: { phase: "INIT", status: "IDLE", current_round: 0 },
    quorum: { min_quorum: 2, effective_quorum: 2 },
    rounds: [{ round_no: 1, status: "QUORUM_NOT_MET" }],
  });
  assert.strictEqual(actionButtons.council.disabled, true);
  assert.strictEqual(actionButtons.retry.disabled, false);
  assert.strictEqual(actionButtons.critique.disabled, true);
  assert.strictEqual(actionButtons.lock.disabled, true);
  assert.strictEqual(actionButtons.bakeoff.disabled, true);
  assert.strictEqual(actionButtons.clean.disabled, false);

  // LOCKED + PARTIAL_OK -> retry disabled, critique/lock/bakeoff/clean enabled
  emitPhase({
    room: { phase: "LOCKED", status: "IDLE", current_round: 1 },
    rounds: [{ round_no: 1, status: "PARTIAL_OK" }],
  });
  assert.strictEqual(actionButtons.council.disabled, true);
  assert.strictEqual(actionButtons.critique.disabled, false);
  assert.strictEqual(actionButtons.retry.disabled, true);
  assert.strictEqual(actionButtons.lock.disabled, false);
  assert.strictEqual(actionButtons.bakeoff.disabled, false);
  assert.strictEqual(actionButtons.clean.disabled, false);

  // LOCKED + ERROR -> bakeoff disabled with hint
  emitPhase({
    room: { phase: "LOCKED", status: "ERROR", current_round: 1 },
    rounds: [{ round_no: 1, status: "COMPLETED" }],
  });
  assert.strictEqual(actionButtons.bakeoff.disabled, true);
  assert.strictEqual(actionButtons.bakeoff.title, "Bake-off requires LOCKED or BAKEOFF phase and non-ERROR status");

  // BAKEOFF + IDLE + PARTIAL_OK -> critique & retry disabled, lock/bakeoff/clean enabled
  emitPhase({
    room: { phase: "BAKEOFF", status: "IDLE", current_round: 2 },
    rounds: [{ round_no: 2, status: "PARTIAL_OK" }],
  });
  assert.strictEqual(actionButtons.council.disabled, true);
  assert.strictEqual(actionButtons.critique.disabled, true);
  assert.strictEqual(actionButtons.retry.disabled, true);
  assert.strictEqual(actionButtons.lock.disabled, false);
  assert.strictEqual(actionButtons.bakeoff.disabled, false);
  assert.strictEqual(actionButtons.clean.disabled, false);

  // postAction finally re-evaluates availability instead of blindly enabling all buttons.
  emitPhase({
    room: { phase: "INIT", status: "IDLE", current_round: 0 },
    quorum: { min_quorum: 2, effective_quorum: 2 },
    rounds: [],
  });
  elements["council-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(actionButtons.council.disabled, true);
  assert.strictEqual(actionButtons.critique.disabled, false);
  assert.strictEqual(actionButtons.lock.disabled, false);
  assert.strictEqual(actionButtons.bakeoff.disabled, true);

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def test_app_js_discovery_cache_close_effort_rebuild_and_save_reconcile() -> None:
    node_script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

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
  "sse-stream-feed",
  "heartbeat-meta",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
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
elements["action-feedback"].className = "feedback-banner hidden";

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

let latestEventSource = null;
function FakeEventSource(url) {
  this.url = url;
  this.listeners = {};
  this.readyState = 1;
  latestEventSource = this;
}
FakeEventSource.CLOSED = 2;
FakeEventSource.prototype.addEventListener = function (type, fn) {
  (this.listeners[type] ||= []).push(fn);
};
FakeEventSource.prototype.emit = function (type, ev) {
  for (const fn of this.listeners[type] || []) {
    fn(ev);
  }
};
FakeEventSource.prototype.close = function () {
  this.readyState = 2;
};

const baseAgy = {
  name: "agy",
  adapter: "agy",
  enabled: true,
  status: "READY",
  turns: 1,
  cooldown_until: null,
  last_error: null,
  configured_model: null,
  configured_effort: null,
  reported_model: null,
  configurable: true,
  effort_options: ["none", "low", "medium", "high", "xhigh", "max"],
};
const baseCodex = {
  name: "codex",
  adapter: "codex",
  enabled: true,
  status: "READY",
  turns: 0,
  cooldown_until: null,
  last_error: null,
  configured_model: "gpt-5.3-codex",
  configured_effort: "medium",
  reported_model: null,
  configurable: true,
  effort_options: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
};
const baseClaude = {
  name: "claude",
  adapter: "claude",
  enabled: true,
  status: "READY",
  turns: 0,
  cooldown_until: null,
  last_error: null,
  configured_model: "opus",
  configured_effort: "high",
  reported_model: null,
  configurable: true,
  effort_options: ["low", "medium", "high", "xhigh", "max"],
};

let currentState = {
  room: { name: "default", phase: "INIT", status: "IDLE", current_round: 0, decisions_rev: 0 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "Initial brief",
  decisions_md: "",
  decisions: [],
  agents: [JSON.parse(JSON.stringify(baseAgy)), JSON.parse(JSON.stringify(baseCodex))],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

let resolveCacheDiscover = null;
let agentPostHandler = null;
const fetch = (url, opts = {}) => {
  const parsedBody = opts.body ? JSON.parse(opts.body) : null;
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/models/discover" && parsedBody && parsedBody.cache_only) {
    return new Promise((resolve) => {
      resolveCacheDiscover = resolve;
    });
  }
  if (url.startsWith("/api/agents/")) {
    return agentPostHandler(url, parsedBody);
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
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

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByTag(ch, tag));
  }
  return out;
}

function findFirstByClass(root, cls) {
  if (root.classList && root.classList.contains(cls)) return root;
  for (const ch of root.childNodes || []) {
    const found = findFirstByClass(ch, cls);
    if (found) return found;
  }
  return null;
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 10));

  // 1) Initial state rendered without discovery yet; then cache_only:true returns cached:true and populates discoveredModels.
  let agyLi = elements["agent-list"].children[0];
  let agyMeta = findFirstByClass(agyLi, "list-item-meta");
  assert.strictEqual(agyMeta.textContent, "model: CLI default | turns: 1");

  resolveCacheDiscover({
    ok: true,
    status: 200,
    json: async () => ({
      cached: true,
      discovered_at: "2026-12-15T12:00:00Z",
      agents: {
        agy: {
          agent_name: "agy",
          adapter: "agy",
          available: true,
          default_model: "gemini-2.5-pro",
          models: [
            { id: "gemini-3-pro", label: "Gemini 3 Pro" },
            { id: "toString", label: "Prototype Safe Model" },
          ],
          detail: "",
        },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 10));

  assert.strictEqual(elements["action-feedback"].classList.contains("hidden"), true);
  assert.strictEqual(agyMeta.textContent, "model: CLI default (detected: gemini-2.5-pro) | turns: 1");
  const datalistEl = collectByTag(agyLi, "datalist")[0];
  assert.deepStrictEqual(
    datalistEl.children.map((o) => o.value),
    ["gemini-3-pro", "toString", "gemini-2.5-pro"]
  );

  // 2) Clicking Close clears openEditors and editorDrafts.
  const agyConfigureBtn = collectByTag(agyLi, "button")[0];
  const agyEditor = findFirstByClass(agyLi, "agent-editor");
  const agyInputs = collectByTag(agyEditor, "input");
  const enabledInput = agyInputs.find((i) => i.type === "checkbox");
  const modelInput = agyInputs.find((i) => i.type === "text");
  const effortSelect = collectByTag(agyEditor, "select")[0];

  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(agyConfigureBtn.textContent, "Close");
  assert.strictEqual(agyEditor.classList.contains("hidden"), false);

  enabledInput.checked = false;
  enabledInput.dispatchEvent("change");
  modelInput.value = "gemini-3-pro";
  modelInput.dispatchEvent("input");
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");

  agyConfigureBtn.dispatchEvent("click"); // Click Close
  assert.strictEqual(agyConfigureBtn.textContent, "Configure");
  assert.strictEqual(agyEditor.classList.contains("hidden"), true);
  assert.strictEqual(enabledInput.checked, true);
  assert.strictEqual(modelInput.value, "");
  assert.strictEqual(effortSelect.value, "");

  // Re-open to verify draft was cleared, not persisted.
  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(enabledInput.checked, true);
  assert.strictEqual(modelInput.value, "");
  assert.strictEqual(effortSelect.value, "");

  // 3) effortRebuilt === true mid-edit effort preservation (simulate browser <select> clearing .value when options are removed).
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");
  const origRemoveChild = effortSelect.removeChild.bind(effortSelect);
  effortSelect.removeChild = function (child) {
    const out = origRemoveChild(child);
    effortSelect.value = "";
    return out;
  };
  const sseEffortUpdate = JSON.parse(JSON.stringify(currentState));
  sseEffortUpdate.agents[0].effort_options = ["low", "medium", "high", "xhigh", "toString"];
  latestEventSource.emit("snapshot", { data: JSON.stringify(sseEffortUpdate) });

  assert.strictEqual(effortSelect.children.length, 6);
  assert.strictEqual(effortSelect.value, "high", "effortRebuilt lost mid-edit effort selection");

  // 4) Empty roster clears openEditors and editorDrafts so restoring agents starts closed with clean inputs.
  modelInput.value = "stale-draft-model";
  modelInput.dispatchEvent("input");
  const emptyState = JSON.parse(JSON.stringify(currentState));
  emptyState.agents = [];
  latestEventSource.emit("snapshot", { data: JSON.stringify(emptyState) });
  assert.strictEqual(elements["agent-list"].children.length, 1);
  assert.strictEqual(elements["agent-list"].children[0].textContent, "No agents configured.");

  latestEventSource.emit("snapshot", { data: JSON.stringify(currentState) });
  agyLi = elements["agent-list"].children[0];
  const rebuiltEditor = findFirstByClass(agyLi, "agent-editor");
  const rebuiltModelInput = collectByTag(rebuiltEditor, "input").find((i) => i.type === "text");
  assert.strictEqual(rebuiltEditor.classList.contains("hidden"), true);
  assert.strictEqual(rebuiltModelInput.value, "");

  // 5) savingAgents clears BEFORE fetchState() roster rebuild on save success so the rebuilt row stays interactive.
  const oldAgyLi = agyLi;
  const oldConfigureBtn = collectByTag(oldAgyLi, "button")[0];
  const oldEditorBtns = collectByTag(rebuiltEditor, "button");
  const oldSaveBtn = oldEditorBtns.find((b) => b.textContent === "Save");

  oldConfigureBtn.dispatchEvent("click");
  rebuiltModelInput.value = "gemini-3-pro";
  rebuiltModelInput.dispatchEvent("input");

  agentPostHandler = async () => {
    // Mutate currentState to 3 agents so fetchState() forces full roster rebuild (canReconcile = false).
    currentState = JSON.parse(JSON.stringify(currentState));
    currentState.agents[0].configured_model = "gemini-3-pro";
    currentState.agents.push(JSON.parse(JSON.stringify(baseClaude)));
    return {
      ok: true,
      status: 200,
      json: async () => ({
        agent_name: "agy",
        adapter: "agy",
        enabled: true,
        configured_model: "gemini-3-pro",
        configured_effort: null,
      }),
    };
  };

  oldSaveBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));

  assert.strictEqual(elements["agent-list"].children.length, 3);
  const newAgyLi = elements["agent-list"].children[0];
  assert.notStrictEqual(newAgyLi, oldAgyLi);
  const newConfigureBtn = collectByTag(newAgyLi, "button")[0];
  const newEditor = findFirstByClass(newAgyLi, "agent-editor");
  const newEditorBtns = collectByTag(newEditor, "button");
  const newSaveBtn = newEditorBtns.find((b) => b.textContent === "Save");
  const newCancelBtn = newEditorBtns.find((b) => b.textContent === "Cancel");
  assert.strictEqual(newEditor.classList.contains("hidden"), true);
  assert.strictEqual(newConfigureBtn.disabled, false);
  assert.strictEqual(newSaveBtn.disabled, false);
  assert.strictEqual(newSaveBtn.textContent, "Save");
  assert.strictEqual(newCancelBtn.disabled, false);

  // 6) Concurrent SSE roster rebuild while Save is in-flight, followed by failed save -> finally re-syncs the LIVE row.
  newConfigureBtn.dispatchEvent("click");
  const newModelInput = collectByTag(newEditor, "input").find((i) => i.type === "text");
  newModelInput.value = "bad-concurrent-draft";
  newModelInput.dispatchEvent("input");

  let resolveFailedSave;
  agentPostHandler = () =>
    new Promise((resolve) => {
      resolveFailedSave = resolve;
    });

  newSaveBtn.dispatchEvent("click");
  assert.strictEqual(newSaveBtn.disabled, true);
  assert.strictEqual(newSaveBtn.textContent, "Saving...");

  // Emit SSE snapshot shrinking roster back to 2 agents -> rebuilds agent-list while save is still in-flight!
  const concurrentState = JSON.parse(JSON.stringify(currentState));
  concurrentState.agents.pop();
  latestEventSource.emit("snapshot", { data: JSON.stringify(concurrentState) });

  assert.strictEqual(elements["agent-list"].children.length, 2);
  const liveAgyLi = elements["agent-list"].children[0];
  assert.notStrictEqual(liveAgyLi, newAgyLi);
  const liveConfigureBtn = collectByTag(liveAgyLi, "button")[0];
  const liveEditor = findFirstByClass(liveAgyLi, "agent-editor");
  const liveEditorBtns = collectByTag(liveEditor, "button");
  const liveSaveBtn = liveEditorBtns.find((b) => b.textContent === "Saving..." || b.textContent === "Save");
  const liveCancelBtn = liveEditorBtns.find((b) => b.textContent === "Cancel");
  const liveModelInput = collectByTag(liveEditor, "input").find((i) => i.type === "text");
  assert.strictEqual(liveEditor.classList.contains("hidden"), false);
  assert.strictEqual(liveModelInput.value, "bad-concurrent-draft");
  assert.strictEqual(liveSaveBtn.disabled, true);

  resolveFailedSave({
    ok: false,
    status: 400,
    json: async () => ({ error: "Invalid model identifier" }),
  });
  await new Promise((r) => setTimeout(r, 15));

  assert.strictEqual(liveEditor.classList.contains("hidden"), false);
  assert.strictEqual(liveModelInput.value, "bad-concurrent-draft");
  assert.strictEqual(liveConfigureBtn.disabled, false);
  assert.strictEqual(liveSaveBtn.disabled, false);
  assert.strictEqual(liveSaveBtn.textContent, "Save");
  assert.strictEqual(liveCancelBtn.disabled, false);

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)

