"""Tests for Rika CSP-compliant Option C Hybrid Split Cockpit static Web UI assets."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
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
        ".style.",
    ):
        assert forbidden not in js, f"Forbidden DOM/CSP pattern found in app.js: {forbidden}"

    preserved_ids = (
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
        "council-task",
        "council-allow-partial",
        "critique-form",
        "critique-fresh",
        "critique-allow-partial",
        "retry-form",
        "retry-force",
        "bakeoff-form",
        "bakeoff-spec",
        "bakeoff-allow-dirty",
        "clean-form",
        "clean-all",
        "lock-form",
        "lock-title",
        "lock-body",
        "lock-supersedes",
        "lock-submit-btn",
    )
    for dom_id in preserved_ids:
        assert f'id="{dom_id}"' in html, f"Missing preserved DOM ID in index.html: {dom_id}"

    for studio_id in (
        "motion-toggle-btn",
        "model-cache-badge",
        "stage-phase-banner",
        "stage-mode-toggle-btn",
        "cyber-dojo-stage",
        "sse-console-details",
        "swarm-form",
        "swarm-goal",
        "swarm-review-plan",
        "swarm-orchestrator-select",
        "swarm-verifier-select",
        "swarm-max-workers",
        "swarm-per-cli-cap",
        "swarm-test-parallel",
        "swarm-concurrency-hint",
        "swarm-config-btn",
        "swarm-start-btn",
        "check-health-btn",
        "swarm-controls-bar",
        "swarm-pause-btn",
        "swarm-pause-now-btn",
        "swarm-resume-btn",
        "swarm-cancel-btn",
        "swarm-inject-open-btn",
        "swarm-cockpit",
        "swarm-topology",
        "swarm-queue-rail",
        "swarm-filter-all",
        "swarm-filter-active",
        "swarm-filter-redo",
        "swarm-filter-queued",
        "swarm-filter-done",
        "swarm-tasks-list",
        "tab-artifacts",
        "tab-bakeoff",
        "tab-swarm",
        "tab-decisions",
        "tab-history",
        "tab-brief",
        "panel-artifacts",
        "panel-bakeoff",
        "panel-swarm",
        "panel-decisions",
        "panel-history",
        "panel-brief",
        "swarm-promote-btn",
        "swarm-promote-merge",
        "swarm-promote-partial",
        "swarm-clean-btn",
        "swarm-attempts-list",
        "swarm-board-pre",
        "swarm-inject-dialog",
        "swarm-inject-title",
        "swarm-inject-desc",
        "swarm-inject-paths",
        "swarm-inject-deps",
        "swarm-inject-preferred",
        "swarm-edit-dialog",
        "swarm-edit-task-id",
        "swarm-edit-title",
        "swarm-edit-desc",
        "swarm-edit-paths",
        "swarm-edit-priority",
        "swarm-override-dialog",
        "swarm-override-task-id",
        "swarm-override-status",
        "swarm-override-reason",
        "swarm-override-approve",
    ):
        assert f'id="{studio_id}"' in html, f"Missing Studio/Option C DOM ID in index.html: {studio_id}"

    motion_match = re.search(r'<button\b[^>]*id="motion-toggle-btn"[^>]*>', html)
    assert motion_match is not None
    assert "aria-pressed" not in motion_match.group(0)

    stage_toggle_match = re.search(r'<button\b[^>]*id="stage-mode-toggle-btn"[^>]*>', html)
    assert stage_toggle_match is not None
    assert "aria-pressed" not in stage_toggle_match.group(0)

    for dlg_id in ("swarm-inject-dialog", "swarm-edit-dialog", "swarm-override-dialog"):
        dlg_match = re.search(rf'<dialog\b[^>]*id="{dlg_id}"[^>]*>', html)
        assert dlg_match is not None, f"Missing native <dialog> #{dlg_id}"
        dlg_tag = dlg_match.group(0)
        assert "hidden" not in dlg_tag, f"<dialog> #{dlg_id} must never carry .hidden class"
        assert 'role="dialog"' not in dlg_tag and "aria-modal" not in dlg_tag

    details_match = re.search(r'<details\b[^>]*id="sse-console-details"[^>]*>', html)
    assert details_match is not None
    assert not re.search(r"\bopen\b", details_match.group(0))

    assert 'role="tablist"' in html
    assert html.count('role="tab"') == 6
    assert html.count('role="tabpanel"') == 6
    assert html.index('id="tab-bakeoff"') < html.index('id="tab-swarm"') < html.index('id="tab-decisions"')
    assert html.index('id="panel-bakeoff"') < html.index('id="panel-swarm"') < html.index('id="panel-decisions"')

    assert "EventSource" in js and "textContent" in js and "/api/stream" in js
    assert '"tab-swarm"' in js
    assert len(css.strip()) > 0

    for endpoint in (
        "/api/state",
        "/api/swarm",
        "/api/swarm/start",
        "/api/swarm/pause",
        "/api/swarm/resume",
        "/api/swarm/cancel",
        "/api/swarm/config",
        "/api/swarm/tasks",
        "/override",
        "/diff",
        "/api/swarm/promote",
        "/api/swarm/clean",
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
        "/api/agents/health-check",
        "/api/models/discover",
    ):
        assert endpoint in js, f"Missing endpoint reference in app.js: {endpoint}"
    assert "detect-models-btn" in js

    for sse_event in ("snapshot", "swarm", "stream", "heartbeat"):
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
    leading_css = css[: hidden_match.start()]
    for required_cls in (
        ".stack-list",
        ".agent-popover",
        ".tab-panel",
        ".decisions-md-view",
        "dialog:not([open])",
        "dialog[open]",
        "dialog:modal",
        "dialog::backdrop",
        ".swarm-controls-bar",
        ".swarm-cockpit",
        ".swarm-topology",
        ".swarm-queue-rail",
    ):
        assert required_cls in leading_css, f"Missing {required_cls} before .hidden in styles.css"
    assert not re.search(r"#decisions-md-view\b", css), (
        "Must not style #decisions-md-view by ID selector"
    )
    assert "@media (prefers-reduced-motion: no-preference)" in css
    assert "body.motion-paused .rika-anim" in css
    assert "overscroll-behavior: contain" in leading_css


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
function _nodeMatchesSelector(el, sel) {
  if (!el || !sel) return false;
  const s = String(sel).trim();
  if (!s) return false;
  if (s.startsWith(".")) {
    return Boolean(el.classList && el.classList.contains(s.slice(1)));
  }
  if (s.startsWith("#")) {
    return el.id === s.slice(1);
  }
  const tagAttrMatch = s.match(/^([A-Za-z0-9_-]+)?\\[([A-Za-z0-9_-]+)(?:=["']?([^"'\\]]+)["']?)?\\]$/);
  if (tagAttrMatch) {
    if (tagAttrMatch[1] && el.tagName !== tagAttrMatch[1].toUpperCase()) return false;
    const val = typeof el.getAttribute === "function" ? el.getAttribute(tagAttrMatch[2]) : null;
    if (tagAttrMatch[3] !== undefined) return val === tagAttrMatch[3];
    return val !== null;
  }
  return el.tagName === s.toUpperCase();
}

function makeElement(tag = "div") {
  const classes = new Set();
  const attributes = {};
  let ownText = "";
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    type: "",
    title: "",
    htmlFor: "",
    placeholder: "",
    value: "",
    checked: false,
    disabled: false,
    open: false,
    tabIndex: 0,
    parentNode: null,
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
      const strVal = String(value);
      attributes[name] = strVal;
      if (name === "id") this.id = strVal;
      if (name === "class") this.className = strVal;
      if (name === "open") this.open = true;
      if (name.startsWith("data-")) {
        const key = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[key] = strVal;
      }
    },
    removeAttribute(name) {
      delete attributes[name];
      if (name === "id") this.id = "";
      if (name === "class") this.className = "";
      if (name === "open") this.open = false;
      if (name.startsWith("data-")) {
        const key = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        delete this.dataset[key];
      }
    },
    hasAttribute(name) {
      return Object.prototype.hasOwnProperty.call(attributes, name);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(attributes, name)
        ? attributes[name]
        : null;
    },
    showModal() {
      if (this.open) {
        throw new Error("InvalidStateError: dialog is already open");
      }
      this.open = true;
      this.setAttribute("open", "");
    },
    close() {
      this.open = false;
      this.removeAttribute("open");
    },
    appendChild(child) {
      if (child && child.parentNode && typeof child.parentNode.removeChild === "function") {
        child.parentNode.removeChild(child);
      }
      if (child) {
        child.parentNode = this;
      }
      this.childNodes.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) {
        this.childNodes.splice(idx, 1);
        if (child) child.parentNode = null;
      }
      return child;
    },
    focus() {},
    getBoundingClientRect() {
      return { left: 0, right: 200, top: 0, bottom: 32, width: 200, height: 32 };
    },
    closest(sel) {
      const parts = String(sel || "").split(",");
      let cur = this;
      while (cur) {
        for (const part of parts) {
          if (_nodeMatchesSelector(cur, part)) return cur;
        }
        cur = cur.parentNode || null;
      }
      return null;
    },
    contains(target) {
      let cur = target || null;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode || null;
      }
      return false;
    },
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    },
    dispatchEvent(type, ev = {}) {
      let stopped = false;
      const eventObj = {
        preventDefault() {},
        stopPropagation() {
          stopped = true;
        },
        target: el,
        ...ev,
      };
      let cur = el;
      while (cur && !stopped) {
        eventObj.currentTarget = cur;
        const handlers = (cur.listeners[type] || []).slice();
        for (const fn of handlers) {
          fn(eventObj);
        }
        cur = stopped ? null : (cur.parentNode || null);
      }
      if (!stopped && typeof docListeners !== "undefined") {
        eventObj.currentTarget = null;
        for (const fn of (docListeners[type] || []).slice()) {
          fn(eventObj);
        }
      }
      return eventObj;
    },
  };
  Object.defineProperty(el, "textContent", {
    get() {
      if (this.childNodes.length === 0) return ownText;
      return ownText + this.childNodes.map((ch) => (ch && ch.textContent) || "").join("");
    },
    set(val) {
      ownText = val === null || val === undefined ? "" : String(val);
      while (this.childNodes.length > 0) {
        this.removeChild(this.childNodes[0]);
      }
    },
    enumerable: true,
  });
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

function makeStudioTabsAndPanels(elements) {
  const tabSpecs = [
    ["artifacts", true],
    ["bakeoff", false],
    ["swarm", false],
    ["decisions", false],
    ["history", false],
    ["brief", false],
  ];
  const tabElements = [];
  for (const [slug, isSelected] of tabSpecs) {
    const tabId = "tab-" + slug;
    const panelId = "panel-" + slug;
    const tab = makeElement("button");
    tab.id = tabId;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", isSelected ? "true" : "false");
    tab.setAttribute("aria-controls", panelId);
    tab.setAttribute("tabindex", isSelected ? "0" : "-1");
    tab.tabIndex = isSelected ? 0 : -1;
    elements[tabId] = tab;
    tabElements.push(tab);

    const panel = makeElement("div");
    panel.id = panelId;
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tabId);
    panel.className = isSelected ? "tab-panel" : "tab-panel hidden";
    elements[panelId] = panel;
  }
  return tabElements;
}

function makeSessionStorageStub() {
  const store = Object.create(null);
  return {
    getItem(k) {
      const key = String(k);
      return Object.prototype.hasOwnProperty.call(store, key) ? store[key] : null;
    },
    setItem(k, v) {
      store[String(k)] = String(v);
    },
    removeItem(k) {
      delete store[String(k)];
    },
    clear() {
      for (const k of Object.keys(store)) {
        delete store[k];
      }
    },
  };
}
"""


def _run_app_js_in_node(script_body: str) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    app_js_path = STATIC_DIR / "app.js"
    full_script = _NODE_MAKE_ELEMENT_JS + "\n" + script_body
    with tempfile.TemporaryDirectory(prefix="rika_node_test_") as tmp_dir:
        script_file = Path(tmp_dir) / "test_runner.cjs"
        script_file.write_text(full_script, encoding="utf-8")
        env = {**os.environ, "RIKA_NODE_TEST_SCRIPT": str(script_file)}
        proc = subprocess.run(
            [node_bin, "-e", "require(process.env.RIKA_NODE_TEST_SCRIPT)", str(app_js_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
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
  "motion-toggle-btn",
  "model-cache-badge",
  "cyber-dojo-stage",
  "sse-console-details",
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
const tabElements = makeStudioTabsAndPanels(elements);

const docListeners = {};
const document = {
  body: makeElement("body"),
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') {
      return tabElements;
    }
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
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return new Promise((resolve, reject) => {
    pendingInspector.push({ url, opts, resolve, reject });
  });
};

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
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
  "motion-toggle-btn",
  "model-cache-badge",
  "cyber-dojo-stage",
  "sse-console-details",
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
const tabElements = makeStudioTabsAndPanels(elements);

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
  body: makeElement("body"),
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === "button[data-action]") {
      return actionButtonList;
    }
    if (selector === '[role="tab"]') {
      return tabElements;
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
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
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

  const agyPopover = findFirstByClass(agyLi, "agent-popover");
  assert.ok(agyPopover && agyPopover.classList.contains("hidden") === false);

  const agyInputs = collectByTag(agyPopover, "input");
  const enabledInput = agyInputs.find((i) => i.type === "checkbox");
  const pickerTrigger = findFirstByClass(agyPopover, "model-picker-trigger");
  const pickerDropdown = findFirstByClass(agyPopover, "model-picker-dropdown");
  const pickerSearch = findFirstByClass(agyPopover, "model-picker-search");
  const pickerOptions = findFirstByClass(agyPopover, "model-picker-options");
  const effortSelect = collectByTag(agyPopover, "select")[0];
  assert.ok(enabledInput && pickerTrigger && pickerDropdown && pickerSearch && pickerOptions && effortSelect);
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), true);
  pickerTrigger.dispatchEvent("click");
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), false);

  const optionBtns = collectByTag(pickerOptions, "button");
  assert.deepStrictEqual(
    optionBtns.map((b) => b.dataset.modelId),
    ["", "gemini-2.5-pro", "gemini-3-pro", "gemini-2.5-flash"]
  );
  assert.strictEqual(effortSelect.children.length, 7); // "" CLI default + 6 options

  const gemini3Opt = optionBtns.find((b) => b.dataset.modelId === "gemini-3-pro");
  assert.ok(gemini3Opt);
  // Clicking option must call stopPropagation() before clearing/closing dropdown so outer popover stays open.
  gemini3Opt.dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false, "Option click closed outer popover");
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), true);

  // Re-open dropdown and verify in-place option preservation across 1 Hz SSE snapshot.
  pickerTrigger.dispatchEvent("click");
  const pickerOpt0Before = collectByTag(pickerOptions, "button")[0];
  const effortOpt0Before = effortSelect.children[0];

  enabledInput.checked = false;
  enabledInput.dispatchEvent("change");
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");

  const sseState1 = JSON.parse(JSON.stringify(currentState));
  sseState1.agents[0].reported_model = "gemini-2.5-pro";
  sseState1.agents[1].reported_model = "gpt-5.2";
  latestEventSource.emit("snapshot", { data: JSON.stringify(sseState1) });

  assert.strictEqual(elements["agent-list"].children[0], agyLi, "1 Hz SSE rebuilt <li> instead of reconciling in place");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false, "Popover closed during SSE tick");
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), false, "Picker dropdown closed during SSE tick");
  assert.strictEqual(enabledInput.checked, false, "Enabled draft lost during SSE tick");
  assert.ok(pickerTrigger.textContent.includes("gemini-3-pro"), "Model draft lost during SSE tick");
  assert.strictEqual(effortSelect.value, "high", "Effort draft lost during SSE tick");
  assert.strictEqual(collectByTag(pickerOptions, "button")[0], pickerOpt0Before, "Model picker options rebuilt despite unchanged key");
  assert.strictEqual(effortSelect.children[0], effortOpt0Before, "<select> options rebuilt despite unchanged key");

  assert.strictEqual(agyMeta.textContent, "model: CLI default (reported: gemini-2.5-pro) | turns: 1");
  const codexMeta = findFirstByClass(codexLi, "list-item-meta");
  assert.strictEqual(codexMeta.textContent, "model: gpt-5.3-codex (reported: gpt-5.2) | effort: medium | turns: 0");

  // 3) Cancel clears draft and resets inputs; Save failure preserves draft; Save success closes popover.
  const editorBtns = collectByTag(agyPopover, "button");
  const saveBtn = editorBtns.find((b) => b.textContent === "Save");
  const cancelBtn = editorBtns.find((b) => b.textContent === "Cancel");
  assert.ok(saveBtn && cancelBtn);

  cancelBtn.dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);
  assert.strictEqual(agyConfigureBtn.textContent, "Configure");
  assert.strictEqual(enabledInput.checked, true);
  assert.ok(pickerTrigger.textContent.includes("CLI default"));
  assert.strictEqual(effortSelect.value, "");

  // Re-open, enter custom model via search + custom option, fail Save -> keep popover & draft open.
  agyConfigureBtn.dispatchEvent("click");
  pickerTrigger.dispatchEvent("click");
  pickerSearch.value = "../bad";
  pickerSearch.dispatchEvent("input");
  const customBadOpt = collectByTag(pickerOptions, "button").find((b) => b.dataset.modelId === "../bad");
  assert.ok(customBadOpt && customBadOpt.textContent.includes("Use custom model: ../bad"));
  customBadOpt.dispatchEvent("click");

  nextAgentSaveResponse = {
    ok: false,
    status: 400,
    json: async () => ({ error: "Invalid model identifier" }),
  };
  saveBtn.dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));

  assert.strictEqual(agyPopover.classList.contains("hidden"), false, "Failed save must keep popover open");
  assert.ok(pickerTrigger.textContent.includes("../bad"), "Failed save must preserve draft");
  assert.ok(elements["action-feedback"].textContent.includes("Invalid model identifier"));

  // Fix draft, succeed Save -> POST /api/agents/agy, close popover, refresh state.
  pickerTrigger.dispatchEvent("click");
  pickerSearch.value = "";
  pickerSearch.dispatchEvent("input");
  const fixGeminiOpt = collectByTag(pickerOptions, "button").find((b) => b.dataset.modelId === "gemini-3-pro");
  assert.ok(fixGeminiOpt);
  fixGeminiOpt.dispatchEvent("click");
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
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);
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
  "motion-toggle-btn",
  "model-cache-badge",
  "cyber-dojo-stage",
  "sse-console-details",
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
const tabElements = makeStudioTabsAndPanels(elements);

const docListeners = {};
const document = {
  body: makeElement("body"),
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') {
      return tabElements;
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
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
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

  // 2) Clicking Close clears openEditors, editorDrafts, openPickers, and pickerQueries.
  const agyConfigureBtn = collectByTag(agyLi, "button")[0];
  const agyPopover = findFirstByClass(agyLi, "agent-popover");
  const agyInputs = collectByTag(agyPopover, "input");
  const enabledInput = agyInputs.find((i) => i.type === "checkbox");
  const pickerTrigger = findFirstByClass(agyPopover, "model-picker-trigger");
  const pickerDropdown = findFirstByClass(agyPopover, "model-picker-dropdown");
  const pickerSearch = findFirstByClass(agyPopover, "model-picker-search");
  const pickerOptions = findFirstByClass(agyPopover, "model-picker-options");
  const effortSelect = collectByTag(agyPopover, "select")[0];

  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(agyConfigureBtn.textContent, "Close");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false);

  pickerTrigger.dispatchEvent("click");
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), false);
  assert.deepStrictEqual(
    collectByTag(pickerOptions, "button").map((o) => o.dataset.modelId),
    ["", "gemini-2.5-pro", "gemini-3-pro", "toString"]
  );

  enabledInput.checked = false;
  enabledInput.dispatchEvent("change");
  collectByTag(pickerOptions, "button").find((o) => o.dataset.modelId === "gemini-3-pro").dispatchEvent("click");
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");

  agyConfigureBtn.dispatchEvent("click"); // Click Close
  assert.strictEqual(agyConfigureBtn.textContent, "Configure");
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);
  assert.strictEqual(enabledInput.checked, true);
  assert.ok(pickerTrigger.textContent.includes("CLI default"));
  assert.strictEqual(effortSelect.value, "");

  // Re-open to verify draft was cleared, not persisted.
  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(enabledInput.checked, true);
  assert.ok(pickerTrigger.textContent.includes("CLI default"));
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
  pickerTrigger.dispatchEvent("click");
  pickerSearch.value = "stale-draft-model";
  pickerSearch.dispatchEvent("input");
  collectByTag(pickerOptions, "button").find((o) => o.dataset.modelId === "stale-draft-model").dispatchEvent("click");
  const emptyState = JSON.parse(JSON.stringify(currentState));
  emptyState.agents = [];
  latestEventSource.emit("snapshot", { data: JSON.stringify(emptyState) });
  assert.strictEqual(elements["agent-list"].children.length, 1);
  assert.strictEqual(elements["agent-list"].children[0].textContent, "No agents configured.");

  latestEventSource.emit("snapshot", { data: JSON.stringify(currentState) });
  agyLi = elements["agent-list"].children[0];
  const rebuiltPopover = findFirstByClass(agyLi, "agent-popover");
  const rebuiltTrigger = findFirstByClass(rebuiltPopover, "model-picker-trigger");
  assert.strictEqual(rebuiltPopover.classList.contains("hidden"), true);
  assert.ok(rebuiltTrigger.textContent.includes("CLI default"));

  // 5) savingAgents clears BEFORE fetchState() roster rebuild on save success so the rebuilt row stays interactive.
  const oldAgyLi = agyLi;
  const oldConfigureBtn = collectByTag(oldAgyLi, "button")[0];
  const oldPopoverBtns = collectByTag(rebuiltPopover, "button");
  const oldSaveBtn = oldPopoverBtns.find((b) => b.textContent === "Save");

  oldConfigureBtn.dispatchEvent("click");
  rebuiltTrigger.dispatchEvent("click");
  const rebuiltOptions = findFirstByClass(rebuiltPopover, "model-picker-options");
  collectByTag(rebuiltOptions, "button").find((o) => o.dataset.modelId === "gemini-3-pro").dispatchEvent("click");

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
  const newPopover = findFirstByClass(newAgyLi, "agent-popover");
  const newPopoverBtns = collectByTag(newPopover, "button");
  const newSaveBtn = newPopoverBtns.find((b) => b.textContent === "Save");
  const newCancelBtn = newPopoverBtns.find((b) => b.textContent === "Cancel");
  assert.strictEqual(newPopover.classList.contains("hidden"), true);
  assert.strictEqual(newConfigureBtn.disabled, false);
  assert.strictEqual(newSaveBtn.disabled, false);
  assert.strictEqual(newSaveBtn.textContent, "Save");
  assert.strictEqual(newCancelBtn.disabled, false);

  // 6) Concurrent SSE roster rebuild while Save is in-flight, followed by failed save -> finally re-syncs the LIVE row.
  newConfigureBtn.dispatchEvent("click");
  const newTrigger = findFirstByClass(newPopover, "model-picker-trigger");
  const newSearch = findFirstByClass(newPopover, "model-picker-search");
  const newOptions = findFirstByClass(newPopover, "model-picker-options");
  newTrigger.dispatchEvent("click");
  newSearch.value = "bad-concurrent-draft";
  newSearch.dispatchEvent("input");
  collectByTag(newOptions, "button").find((o) => o.dataset.modelId === "bad-concurrent-draft").dispatchEvent("click");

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
  const livePopover = findFirstByClass(liveAgyLi, "agent-popover");
  const livePopoverBtns = collectByTag(livePopover, "button");
  const liveSaveBtn = livePopoverBtns.find((b) => b.textContent === "Saving..." || b.textContent === "Save");
  const liveCancelBtn = livePopoverBtns.find((b) => b.textContent === "Cancel");
  const liveTrigger = findFirstByClass(livePopover, "model-picker-trigger");
  assert.strictEqual(livePopover.classList.contains("hidden"), false);
  assert.ok(liveTrigger.textContent.includes("bad-concurrent-draft"));
  assert.strictEqual(liveSaveBtn.disabled, true);

  resolveFailedSave({
    ok: false,
    status: 400,
    json: async () => ({ error: "Invalid model identifier" }),
  });
  await new Promise((r) => setTimeout(r, 15));

  assert.strictEqual(livePopover.classList.contains("hidden"), false);
  assert.ok(liveTrigger.textContent.includes("bad-concurrent-draft"));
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


def test_app_js_cyber_dojo_popover_effort_guard_swr_and_stage_reconciliation() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "retry-form",
  "bakeoff-form",
  "clean-form",
  "lock-form",
]) {
  elements[id] = makeElement();
}
elements["action-feedback"].className = "feedback-banner hidden";
elements["motion-toggle-btn"].textContent = "Pause Motion";
const tabElements = makeStudioTabsAndPanels(elements);

const actionButtons = {};
const actionButtonList = [];
for (const action of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
  const btn = makeElement("button");
  btn.dataset.action = action;
  btn.setAttribute("data-action", action);
  actionButtons[action] = btn;
  actionButtonList.push(btn);
}

const bodyEl = makeElement("body");
const docListeners = {};
const document = {
  body: bodyEl,
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === "button[data-action]") {
      return actionButtonList;
    }
    if (selector === '[role="tab"]') {
      return tabElements;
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
  room: { name: "dojo", phase: "INIT", status: "IDLE", current_round: 0, decisions_rev: 0 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief\\n\\n",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "READY",
      turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: "gemini-4-neon-high",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: ["none", "low", "medium", "high", "xhigh", "max"],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: null,
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

const fetchCalls = [];
let resolveSwr = null;
let resolveManualRefresh = null;
let resolveSaveAgent = null;
const fetch = (url, opts = {}) => {
  const body = opts.body ? JSON.parse(opts.body) : null;
  fetchCalls.push({ url, method: opts.method || "GET", body });
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/models/discover") {
    if (body && body.cache_only) {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          cached: true,
          stale: true,
          discovered_at: null,
          agents: {
            agy: {
              agent_name: "agy",
              adapter: "agy",
              available: true,
              default_model: "gemini-4-neon",
              models: [
                { id: "gemini-4-neon", label: "Gemini 4 Neon", supported_efforts: ["low", "medium", "high", "xhigh"] },
                { id: "gemini-4-carbon", label: "Gemini 4 Carbon", supported_efforts: ["low", "medium", "high"] },
                { id: "gemini-pro-orchestrator", label: "Gemini Pro Orchestrator", supported_efforts: [] },
                { id: "claude-sonnet-4", label: "Claude Sonnet 4", supported_efforts: ["low", "medium", "high"] },
                { id: "gpt-5.3-codex", label: "GPT 5.3 Codex", supported_efforts: ["low", "medium", "high"] },
                { id: "custom-open", label: "Custom Open", supported_efforts: null },
              ],
              detail: "",
            },
          },
        }),
      });
    }
    if (body && body.refresh === false) {
      return new Promise((resolve) => {
        resolveSwr = resolve;
      });
    }
    if (body && body.refresh === true) {
      return new Promise((resolve) => {
        resolveManualRefresh = resolve;
      });
    }
  }
  if (url === "/api/council") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ status: "COMPLETED" }),
    });
  }
  if (url.startsWith("/api/agents/")) {
    return new Promise((resolve) => {
      resolveSaveAgent = resolve;
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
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

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

function findFirstByClass(root, cls) {
  return collectByClass(root, cls)[0] || null;
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 15));

  // 1) Stale cache_only with discovered_at=null fires non-blocking SWR {refresh:false} while #detect-models-btn stays enabled.
  assert.strictEqual(elements["brief-content"].textContent, "No brief loaded.");
  assert.ok(elements["model-cache-badge"].textContent.toLowerCase().includes("stale"));
  assert.strictEqual(elements["detect-models-btn"].disabled, false);
  const swrCalls = fetchCalls.filter((c) => c.url === "/api/models/discover" && c.body && c.body.refresh === false);
  assert.strictEqual(swrCalls.length, 1);

  // Manual refresh during active SWR wins via monotonic discoverySeq even if SWR resolves afterwards!
  elements["detect-models-btn"].dispatchEvent("click");
  assert.strictEqual(elements["detect-models-btn"].disabled, true);
  assert.ok(resolveManualRefresh && resolveSwr);

  resolveManualRefresh({
    ok: true,
    status: 200,
    json: async () => ({
      cached: false,
      stale: false,
      discovered_at: "2026-12-16T01:00:00Z",
      agents: {
        agy: {
          agent_name: "agy",
          adapter: "agy",
          available: true,
          default_model: "gemini-4-neon",
          models: [
            { id: "gemini-4-neon", label: "Gemini 4 Neon", supported_efforts: ["low", "medium", "high", "xhigh"] },
            { id: "gemini-4-carbon", label: "Gemini 4 Carbon", supported_efforts: ["low", "medium", "high"] },
            { id: "gemini-pro-orchestrator", label: "Gemini Pro Orchestrator", supported_efforts: [] },
            { id: "claude-sonnet-4", label: "Claude Sonnet 4", supported_efforts: ["low", "medium", "high"] },
            { id: "gpt-5.3-codex", label: "GPT 5.3 Codex", supported_efforts: ["low", "medium", "high"] },
            { id: "custom-open", label: "Custom Open", supported_efforts: null },
          ],
          detail: "",
        },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(elements["detect-models-btn"].disabled, false);

  resolveSwr({
    ok: true,
    status: 200,
    json: async () => ({
      cached: true,
      stale: false,
      discovered_at: "2026-12-15T00:00:00Z",
      agents: {
        agy: {
          agent_name: "agy",
          adapter: "agy",
          available: true,
          default_model: "stale-swr-model",
          models: [{ id: "stale-swr-model", label: "Stale SWR" }],
          detail: "",
        },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 15));

  // Verify live discovery result was NOT overwritten by late SWR!
  let agyLi = elements["agent-list"].children[0];
  let agyPopover = findFirstByClass(agyLi, "agent-popover");
  let pickerOptions = findFirstByClass(agyPopover, "model-picker-options");
  const optionIds = collectByTag(pickerOptions, "button").map((b) => b.dataset.modelId);
  assert.ok(optionIds.includes("gemini-4-neon") && !optionIds.includes("stale-swr-model"));

  // 2) Legacy suffixed agy normalization + Searchable Grouped Picker ordering + Per-model Effort Guard.
  const agyConfigureBtn = collectByTag(agyLi, "button")[0];
  let triggerFocused = 0;
  let configureFocused = 0;
  agyConfigureBtn.focus = () => { configureFocused += 1; };
  // Simulate near right viewport edge to verify .popover-align-end toggling.
  agyLi.getBoundingClientRect = () => ({ left: 1080, right: 1260, top: 0, bottom: 32, width: 180, height: 32 });
  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false);
  assert.strictEqual(agyPopover.classList.contains("popover-align-end"), true);

  const pickerTrigger = findFirstByClass(agyPopover, "model-picker-trigger");
  pickerTrigger.focus = () => { triggerFocused += 1; };
  const pickerDropdown = findFirstByClass(agyPopover, "model-picker-dropdown");
  const pickerSearch = findFirstByClass(agyPopover, "model-picker-search");
  const effortSelect = collectByTag(agyPopover, "select")[0];

  // Legacy "gemini-4-neon-high" normalized to ("gemini-4-neon", "high")!
  assert.ok(pickerTrigger.textContent.includes("gemini-4-neon"));
  assert.strictEqual(effortSelect.value, "high");
  assert.strictEqual(effortSelect.disabled, false);

  // Verify grouped ordering: Default > Orchestrator > Claude > Gemini > Codex > Other (and gemini-pro-orchestrator under Orchestrator!)
  pickerTrigger.dispatchEvent("click");
  const groupLabels = collectByClass(pickerOptions, "model-picker-group-label").map((el) => el.textContent);
  assert.deepStrictEqual(groupLabels, ["Default", "Orchestrator", "Claude", "Gemini", "Codex", "Other"]);
  const orchGroup = collectByClass(pickerOptions, "model-picker-group").find(
    (g) => findFirstByClass(g, "model-picker-group-label").textContent === "Orchestrator"
  );
  const orchBtns = collectByTag(orchGroup, "button");
  assert.deepStrictEqual(orchBtns.map((b) => b.dataset.modelId), ["gemini-pro-orchestrator"]);
  assert.ok(orchBtns[0].textContent.includes("auto only"));
  const geminiGroup = collectByClass(pickerOptions, "model-picker-group").find(
    (g) => findFirstByClass(g, "model-picker-group-label").textContent === "Gemini"
  );
  const geminiBtns = collectByTag(geminiGroup, "button");
  assert.ok(!geminiBtns.some((b) => b.dataset.modelId === "gemini-pro-orchestrator"));
  assert.ok(geminiBtns.find((b) => b.dataset.modelId === "gemini-4-carbon").textContent.includes("effort ok"));

  // Switch to xhigh on gemini-4-neon, then choose gemini-4-carbon (lacks xhigh) -> clears effortSelect.value while keeping enabled!
  effortSelect.value = "xhigh";
  effortSelect.dispatchEvent("change");
  collectByTag(pickerOptions, "button").find((b) => b.dataset.modelId === "gemini-4-carbon").dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false, "Option selection closed outer popover");
  assert.strictEqual(effortSelect.value, "");
  assert.strictEqual(effortSelect.disabled, false);

  // Choose gemini-pro-orchestrator (supported_efforts: []) -> clears effort and disables select with "CLI auto only"!
  effortSelect.value = "high";
  effortSelect.dispatchEvent("change");
  pickerTrigger.dispatchEvent("click");
  collectByTag(pickerOptions, "button").find((b) => b.dataset.modelId === "gemini-pro-orchestrator").dispatchEvent("click");
  assert.strictEqual(effortSelect.value, "");
  assert.strictEqual(effortSelect.disabled, true);
  assert.strictEqual(effortSelect.children[0].textContent, "CLI auto only");

  // 3) Escape layered dismissal + focus restore + outside-click guard during savingAgents[name].
  pickerTrigger.dispatchEvent("click");
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), false);
  pickerSearch.value = "my-custom-model";
  pickerSearch.dispatchEvent("input");
  const customOption = collectByTag(pickerOptions, "button").find((b) => b.dataset.modelId === "my-custom-model");
  assert.ok(customOption && customOption.textContent.includes("Use custom model: my-custom-model"));
  const beforeEscTriggerFocus = triggerFocused;
  for (const fn of docListeners["keydown"] || []) fn({ key: "Escape", preventDefault() {} });
  assert.strictEqual(pickerDropdown.classList.contains("hidden"), true);
  assert.strictEqual(agyPopover.classList.contains("hidden"), false);
  assert.strictEqual(triggerFocused, beforeEscTriggerFocus + 1);

  const beforeEscConfigureFocus = configureFocused;
  for (const fn of docListeners["keydown"] || []) fn({ key: "Escape", preventDefault() {} });
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);
  assert.strictEqual(configureFocused, beforeEscConfigureFocus + 1);

  // Re-open, click Save (in-flight), outside-click must be ignored while savingAgents.agy === true!
  agyConfigureBtn.dispatchEvent("click");
  const saveBtn = collectByTag(agyPopover, "button").find((b) => b.textContent === "Save");
  saveBtn.dispatchEvent("click");
  elements["room-phase"].dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false, "Outside click closed popover while saving");
  resolveSaveAgent({
    ok: true,
    status: 200,
    json: async () => ({
      agent_name: "agy",
      adapter: "agy",
      enabled: true,
      configured_model: "gemini-4-neon",
      configured_effort: "high",
      session_archived: false,
    }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);

  // Re-open and outside-click while NOT saving closes popover cleanly.
  agyConfigureBtn.dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), false);
  elements["room-phase"].dispatchEvent("click");
  assert.strictEqual(agyPopover.classList.contains("hidden"), true);

  // 4) Placeholder BRIEF.md guard awaits fetchState() re-check and blocks empty submit until non-placeholder.
  elements["council-task"].value = "";
  elements["council-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(fetchCalls.filter((c) => c.url === "/api/council").length, 0);
  assert.strictEqual(elements["action-feedback"].classList.contains("hidden"), false);

  currentState = JSON.parse(JSON.stringify(currentState));
  currentState.brief_md = "# Task\\n\\nImplement Cyber-Dojo studio.";
  elements["council-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(fetchCalls.filter((c) => c.url === "/api/council").length, 1);

  // 5) Replay-safe SSE stage telemetry + is_running-aware 1 Hz snapshot settling.
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "tool",
      text: "write_file",
      timestamp: "2026-12-16T00:00:00Z",
      activity: "coding",
      detail: "old replay line",
      sub_activity: "edit",
      replay: true,
    }),
  });
  let agyStageCard = collectByClass(elements["cyber-dojo-stage"], "cyber-card").find((c) => c.dataset.agent === "agy");
  assert.ok(agyStageCard);
  assert.strictEqual(agyStageCard.classList.contains("state-idle"), true, "Replay line animated idle stage card");

  // Start running + live stream -> coding; 1 Hz snapshot while is_running=true preserves coding.
  const runningSnap = JSON.parse(JSON.stringify(currentState));
  runningSnap.agents[0].is_running = true;
  runningSnap.room.status = "RUNNING";
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningSnap) });

  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "tool",
      text: "write_file",
      timestamp: "2026-12-16T00:00:02Z",
      activity: "coding",
      detail: "write_file",
      sub_activity: "edit",
      replay: false,
    }),
  });
  agyStageCard = collectByClass(elements["cyber-dojo-stage"], "cyber-card").find((c) => c.dataset.agent === "agy");
  assert.strictEqual(agyStageCard.classList.contains("state-coding"), true);
  assert.strictEqual(findFirstByClass(agyStageCard, "stage-activity-ticker").textContent, "write_file");
  assert.strictEqual(findFirstByClass(agyStageCard, "stage-sub-badge").textContent, "edit");

  latestEventSource.emit("snapshot", { data: JSON.stringify(runningSnap) });
  assert.strictEqual(agyStageCard.classList.contains("state-coding"), true, "1 Hz snapshot downgraded active coding");

  // Emit retrying while running, then stop -> settles deterministically to idle (no lingering retrying!).
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "status",
      text: "retry",
      timestamp: "2026-12-16T00:00:03Z",
      activity: "retrying",
      detail: "Retrying...",
      replay: false,
    }),
  });
  const stoppedSnap = JSON.parse(JSON.stringify(currentState));
  stoppedSnap.agents[0].is_running = false;
  stoppedSnap.room.status = "IDLE";
  latestEventSource.emit("snapshot", { data: JSON.stringify(stoppedSnap) });
  agyStageCard = collectByClass(elements["cyber-dojo-stage"], "cyber-card").find((c) => c.dataset.agent === "agy");
  assert.strictEqual(agyStageCard.classList.contains("state-idle"), true);

  // RATE_LIMITED settles to cooldown, ERROR settles to error, completed coding settles to done.
  const cooldownSnap = JSON.parse(JSON.stringify(stoppedSnap));
  cooldownSnap.agents[0].status = "RATE_LIMITED";
  latestEventSource.emit("snapshot", { data: JSON.stringify(cooldownSnap) });
  assert.strictEqual(agyStageCard.classList.contains("state-cooldown"), true);

  const errorSnap = JSON.parse(JSON.stringify(stoppedSnap));
  errorSnap.agents[0].status = "ERROR";
  errorSnap.agents[0].last_error = "Auth failed";
  latestEventSource.emit("snapshot", { data: JSON.stringify(errorSnap) });
  assert.strictEqual(agyStageCard.classList.contains("state-error"), true);

  latestEventSource.emit("snapshot", { data: JSON.stringify(runningSnap) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "tool",
      text: "write_file",
      timestamp: "2026-12-16T00:00:05Z",
      activity: "coding",
      detail: "write_file",
      replay: false,
    }),
  });
  latestEventSource.emit("snapshot", { data: JSON.stringify(stoppedSnap) });
  assert.strictEqual(agyStageCard.classList.contains("state-done"), true);

  // 6) Motion toggle button (no aria-pressed) + ARIA tabs preserving Inspector.
  const motionBtn = elements["motion-toggle-btn"];
  assert.strictEqual(motionBtn.getAttribute("aria-pressed"), null);
  motionBtn.dispatchEvent("click");
  assert.strictEqual(bodyEl.classList.contains("motion-paused"), true);
  assert.strictEqual(motionBtn.textContent, "Play Motion");
  assert.strictEqual(motionBtn.getAttribute("aria-pressed"), null);
  motionBtn.dispatchEvent("click");
  assert.strictEqual(bodyEl.classList.contains("motion-paused"), false);
  assert.strictEqual(motionBtn.textContent, "Pause Motion");

  elements["inspector-title"].textContent = "Artifact: r1_agy.md";
  elements["inspector-output"].textContent = "Persistent inspector text";
  elements["tab-decisions"].dispatchEvent("click");
  assert.strictEqual(elements["tab-decisions"].getAttribute("aria-selected"), "true");
  assert.strictEqual(elements["panel-decisions"].classList.contains("hidden"), false);
  assert.strictEqual(elements["panel-artifacts"].classList.contains("hidden"), true);
  assert.strictEqual(elements["inspector-title"].textContent, "Artifact: r1_agy.md");
  assert.strictEqual(elements["inspector-output"].textContent, "Persistent inspector text");

  elements["tab-decisions"].dispatchEvent("keydown", { key: "ArrowRight" });
  assert.strictEqual(elements["tab-history"].getAttribute("aria-selected"), "true");
  assert.strictEqual(elements["panel-history"].classList.contains("hidden"), false);
  elements["tab-history"].dispatchEvent("keydown", { key: "Home" });
  assert.strictEqual(elements["tab-artifacts"].getAttribute("aria-selected"), "true");
  elements["tab-artifacts"].dispatchEvent("keydown", { key: "End" });
  assert.strictEqual(elements["tab-brief"].getAttribute("aria-selected"), "true");
  assert.strictEqual(elements["panel-brief"].classList.contains("hidden"), false);
  assert.strictEqual(elements["inspector-output"].textContent, "Persistent inspector text");

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def test_app_js_action_feedback_formatting_and_cumulative_turns() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "critique-fresh",
  "critique-allow-partial",
  "retry-form",
  "retry-force",
  "bakeoff-form",
  "bakeoff-spec",
  "bakeoff-allow-dirty",
  "clean-form",
  "clean-all",
  "lock-form",
  "lock-title",
  "lock-body",
  "lock-supersedes",
]) {
  elements[id] = makeElement();
}
elements["action-feedback"].className = "feedback-banner hidden";
const tabElements = makeStudioTabsAndPanels(elements);

const docListeners = {};
const document = {
  body: makeElement("body"),
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') {
      return tabElements;
    }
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

let currentState = {
  room: { name: "dojo", phase: "LOCKED", status: "IDLE", current_round: 2, decisions_rev: 1 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief\\n\\nImplement Task 3.",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "READY",
      turns: 0,
      total_turns: 3,
      cooldown_until: null,
      last_error: null,
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: ["low", "medium", "high"],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 1,
      cooldown_until: null,
      last_error: null,
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: ["low", "medium", "high"],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

const actionResponses = Object.create(null);
const fetch = (url) => {
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  if (Object.prototype.hasOwnProperty.call(actionResponses, url)) {
    const payload = actionResponses[url];
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => payload,
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Number,
  Array,
  Object,
  Promise,
  encodeURIComponent,
};

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

function assertFeedback(expectedText, expectedClass) {
  const banner = elements["action-feedback"];
  assert.strictEqual(banner.textContent, expectedText);
  assert.ok(!banner.textContent.includes("{") && !banner.textContent.includes("}"), "Raw JSON leaked into #action-feedback: " + banner.textContent);
  assert.strictEqual(banner.childNodes.length, 0, "Expected textContent-only banner with zero child nodes");
  assert.strictEqual(banner.classList.contains(expectedClass), true, "Missing class " + expectedClass + ", got " + banner.className);
  assert.strictEqual(banner.classList.contains("feedback-warn"), false, "Forbidden feedback-warn class");
  for (const cls of ["feedback-ok", "feedback-err", "feedback-info"]) {
    if (cls !== expectedClass) {
      assert.strictEqual(banner.classList.contains(cls), false, "Unexpected class " + cls);
    }
  }
}

async function submitForm(formId, endpoint, responsePayload) {
  actionResponses[endpoint] = responsePayload;
  elements[formId].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 15));

  // 1) Council / Critique / Retry payloads
  elements["council-task"].value = "Plan Task 3";
  await submitForm("council-form", "/api/council", {
    round_no: 1,
    attempt_no: 1,
    status: "COMPLETED",
    succeeded_agents: ["agy", "codex"],
    failed_agents: [],
    skipped_agents: [],
  });
  assertFeedback("Council R1: COMPLETED \\u2014 2 ok.", "feedback-ok");

  await submitForm("critique-form", "/api/critique", {
    round_no: 2,
    attempt_no: 2,
    status: "PARTIAL_OK",
    succeeded_agents: ["agy"],
    failed_agents: ["codex"],
    skipped_agents: ["claude"],
  });
  assertFeedback("Critique R2 (attempt 2): PARTIAL_OK \\u2014 1 ok, 1 failed, 1 skipped.", "feedback-info");

  await submitForm("retry-form", "/api/retry", {
    round_no: 2,
    attempt_no: 3,
    status: "QUORUM_NOT_MET",
    succeeded_agents: [],
    failed_agents: ["codex"],
    skipped_agents: [],
  });
  assertFeedback("Retry R2 (attempt 3): QUORUM_NOT_MET \\u2014 0 ok, 1 failed.", "feedback-err");

  // Sparse /api/council mocks (round_no == null)
  await submitForm("council-form", "/api/council", { status: "COMPLETED" });
  assertFeedback("Council completed: COMPLETED.", "feedback-ok");

  await submitForm("council-form", "/api/council", { status: "FAILED" });
  assertFeedback("Council completed: FAILED.", "feedback-err");

  await submitForm("council-form", "/api/council", {});
  assertFeedback("Council completed.", "feedback-ok");

  // 2) /api/lock payloads
  await submitForm("lock-form", "/api/lock", {
    decision_id: 3,
    decisions_rev: 2,
    phase: "LOCKED",
  });
  assertFeedback("Locked Decision D-3 (Rev 2, phase LOCKED).", "feedback-ok");

  await submitForm("lock-form", "/api/lock", {});
  assertFeedback("Lock Decision completed.", "feedback-ok");

  // 3) /api/bakeoff payloads
  await submitForm("bakeoff-form", "/api/bakeoff", { results: [] });
  assertFeedback("Bake-Off completed (0 agents ran).", "feedback-info");

  await submitForm("bakeoff-form", "/api/bakeoff", {
    results: [
      { agent_name: "agy", status: "PASSED" },
      { agent_name: "codex", status: "PASSED" },
    ],
  });
  assertFeedback("Bake-Off 2/2 passed (agy PASSED, codex PASSED) \\u2014 inspect diffs in Bake-Off tab.", "feedback-ok");

  await submitForm("bakeoff-form", "/api/bakeoff", {
    results: [
      { agent_name: "agy", status: "PASSED" },
      { agent_name: "codex", status: "FAILED" },
    ],
  });
  assertFeedback("Bake-Off 1/2 passed (agy PASSED, codex FAILED) \\u2014 inspect diffs in Bake-Off tab.", "feedback-info");

  await submitForm("bakeoff-form", "/api/bakeoff", {
    results: [
      { agent_name: "agy", status: "FAILED" },
      { agent_name: "codex", status: "ERROR" },
    ],
  });
  assertFeedback("Bake-Off 0/2 passed (agy FAILED, codex ERROR) \\u2014 inspect diffs in Bake-Off tab.", "feedback-err");

  const longResults = [];
  for (let i = 1; i <= 15; i += 1) {
    longResults.push({ agent_name: "very_long_agent_name_" + String(i), status: "PASSED" });
  }
  await submitForm("bakeoff-form", "/api/bakeoff", { results: longResults });
  const truncated = elements["action-feedback"].textContent;
  assert.strictEqual(truncated.length, 240);
  assert.strictEqual(truncated.endsWith("..."), true);
  assert.ok(!truncated.includes("{") && !truncated.includes("}"));
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-ok"), true);

  await submitForm("bakeoff-form", "/api/bakeoff", {
    results: [{ agent_name: "<img src=x onerror=alert(1)>", status: "PASSED" }],
  });
  assertFeedback("Bake-Off 1/1 passed (<img src=x onerror=alert(1)> PASSED) \\u2014 inspect diffs in Bake-Off tab.", "feedback-ok");

  await submitForm("bakeoff-form", "/api/bakeoff", []);
  assertFeedback("Bakeoff completed.", "feedback-ok");

  // 4) /api/clean payloads
  await submitForm("clean-form", "/api/clean", {
    removed_worktrees: 2,
    removed_branches: 2,
    pruned_logs: 4,
  });
  assertFeedback("Cleanup done: 2 worktrees, 2 branches, 4 logs removed.", "feedback-ok");

  await submitForm("clean-form", "/api/clean", {});
  assertFeedback("Clean completed.", "feedback-ok");

  await submitForm("clean-form", "/api/clean", null);
  assertFeedback("Clean completed.", "feedback-ok");

  // 5) Cumulative turns (resolveDisplayTurns) in Agent Roster and Cyber-Dojo Stage
  const agentItems = elements["agent-list"].children;
  assert.strictEqual(agentItems.length, 2);
  const agyMeta = collectByClass(agentItems[0], "list-item-meta")[0];
  const codexMeta = collectByClass(agentItems[1], "list-item-meta")[0];
  assert.ok(agyMeta.textContent.includes("turns: 3"), "Expected agy turns: 3, got " + agyMeta.textContent);
  assert.ok(codexMeta.textContent.includes("turns: 1"), "Expected codex turns: 1, got " + codexMeta.textContent);

  const stageCards = collectByClass(elements["cyber-dojo-stage"], "cyber-card");
  const agyCard = stageCards.find((c) => c.dataset.agent === "agy");
  const codexCard = stageCards.find((c) => c.dataset.agent === "codex");
  const agyStageMeta = collectByClass(agyCard, "stage-model-meta")[0];
  const codexStageMeta = collectByClass(codexCard, "stage-model-meta")[0];
  assert.ok(agyStageMeta.textContent.includes("t:3"), "Expected agy t:3, got " + agyStageMeta.textContent);
  assert.ok(codexStageMeta.textContent.includes("t:1"), "Expected codex t:1, got " + codexStageMeta.textContent);

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def _extract_braced_blocks(css: str, header_pattern: str) -> list[tuple[int, int, str, str]]:
    """Extract (start, end, header, body) for each CSS block matching header_pattern."""
    blocks: list[tuple[int, int, str, str]] = []
    for match in re.finditer(header_pattern, css):
        brace_open = css.find("{", match.start())
        if brace_open == -1:
            continue
        depth = 0
        pos = brace_open
        while pos < len(css):
            ch = css[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(
                        (
                            match.start(),
                            pos + 1,
                            css[match.start() : brace_open].strip(),
                            css[brace_open + 1 : pos],
                        )
                    )
                    break
            pos += 1
        assert depth == 0, f"Unbalanced braces for {match.group(0)}"
    return blocks


def test_wave61_stage_phase_banner_and_motion_css_contracts() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    # Banner sits inside .stage-card-shell strictly before #cyber-dojo-stage, and never inside it.
    shell_match = re.search(r'<section\b[^>]*class="[^"]*\bstage-card-shell\b[^"]*"[^>]*>', html)
    assert shell_match is not None, "Missing .stage-card-shell in index.html"
    banner_match = re.search(r'<div\b[^>]*id="stage-phase-banner"[^>]*>', html)
    assert banner_match is not None, "Missing #stage-phase-banner in index.html"
    stage_match = re.search(
        r'<section\b[^>]*id="cyber-dojo-stage"[^>]*>.*?</section>',
        html,
        flags=re.DOTALL,
    )
    assert stage_match is not None, "Missing #cyber-dojo-stage in index.html"
    assert shell_match.end() < banner_match.start() < stage_match.start(), (
        "#stage-phase-banner must be inside .stage-card-shell strictly before #cyber-dojo-stage"
    )
    assert "stage-phase-banner" not in stage_match.group(0), (
        "#stage-phase-banner must NOT be inside #cyber-dojo-stage"
    )

    hidden_match = re.search(r"\.hidden\s*\{\s*display\s*:\s*none\s*;\s*\}", css)
    assert hidden_match is not None, "Missing .hidden { display: none; } rule"
    leading_css = css[: hidden_match.start()]
    assert not re.search(r"\bdisplay\s*:", css[hidden_match.end() :]), (
        "Found display: declaration after .hidden rule in styles.css"
    )

    assert ".mecha-orb-svg" not in css and ".orb-" not in css, (
        "Legacy .mecha-orb-svg / .orb-* selectors must be pruned from styles.css"
    )
    assert 'id="swarm-filter-redo"' in html
    assert "Attention (0)" in html

    for selector in (
        ".stage-phase-banner",
        ".conduit-packet",
        ".chibi-bot-svg",
        ".chibi-role-council",
        ".chibi-role-orchestrator",
        ".chibi-role-worker",
        ".chibi-role-verifier",
        ".chibi-fault-visor",
        ".chibi-think-ring",
        ".chibi-verify-ring",
        ".chibi-fume-1",
        ".chibi-fume-2",
        ".chibi-fume-3",
        ".chibi-smoke-1",
        ".chibi-smoke-2",
        ".chibi-smoke-3",
        ".chibi-spark",
        '[data-bot-active="true"]',
        '[data-bot-state="fault"]',
        ".card-fault-active",
    ):
        assert selector in leading_css, f"Missing {selector} before .hidden in styles.css"

    for cls, expected_delay in (
        (".chibi-fume-1", "0s"),
        (".chibi-fume-2", "0.9s"),
        (".chibi-fume-3", "1.8s"),
        (".chibi-smoke-1", "0s"),
        (".chibi-smoke-2", "1.0s"),
        (".chibi-smoke-3", "2.0s"),
    ):
        pattern = re.escape(cls) + r"\s*\{[^}]*--rika-delay\s*:\s*" + re.escape(expected_delay) + r"\s*;"
        assert re.search(pattern, leading_css), (
            f"Missing --rika-delay: {expected_delay} on {cls} in styles.css"
        )
    assert "var(--rika-delay, 0s)" in leading_css

    paused_match = re.search(r"body\.motion-paused\s+\.rika-anim\s*\{([^}]*)\}", leading_css)
    assert paused_match is not None, "Missing body.motion-paused .rika-anim block"
    assert re.search(
        r"animation-play-state\s*:\s*paused\s*!important\s*;",
        paused_match.group(1),
    ), "body.motion-paused .rika-anim must use animation-play-state: paused !important;"

    # Preserve 5-column stage grid with 26px conduits and <=900px mobile collapse.
    assert re.search(
        r"\.cyber-dojo-stage\s*\{[^}]*grid-template-columns\s*:[^;]*\b26px\b[^;]*\b26px\b",
        leading_css,
    )
    collapse_blocks = _extract_braced_blocks(
        leading_css, r"@media\s*\(\s*max-width\s*:\s*900px\s*\)"
    )
    assert collapse_blocks, "Missing @media (max-width: 900px) block"
    assert any(
        ".cyber-dojo-stage" in body and ".stage-conduit" in body
        for _, _, _, body in collapse_blocks
    )

    # Every @keyframes block may animate strictly compositor-only transform / opacity properties.
    keyframe_blocks = _extract_braced_blocks(leading_css, r"@keyframes\s+[A-Za-z0-9_-]+")
    assert len(keyframe_blocks) >= 8, "Expected atmospheric @keyframes blocks"
    for _, _, header, body in keyframe_blocks:
        stop_blocks = re.findall(r"\{([^}]*)\}", body)
        assert stop_blocks, f"Empty keyframe stops in {header}"
        for stop_body in stop_blocks:
            decls = [d.strip() for d in stop_body.split(";") if d.strip()]
            for decl in decls:
                prop = decl.split(":", 1)[0].strip().lower()
                assert prop in {"transform", "opacity"}, (
                    f"Non-compositor property {prop!r} inside {header}"
                )

    # All `animation:` rules must be inside @media (prefers-reduced-motion: no-preference) and >= 0.5s (<= 2 Hz).
    reduced_motion_blocks = _extract_braced_blocks(
        css, r"@media\s*\(\s*prefers-reduced-motion\s*:\s*no-preference\s*\)"
    )
    assert reduced_motion_blocks, "Missing @media (prefers-reduced-motion: no-preference) block"
    anim_matches = list(re.finditer(r"(?<![a-z-])animation\s*:\s*([^;]+);", css))
    assert anim_matches, "Expected animation declarations in styles.css"
    for anim_match in anim_matches:
        start_pos = anim_match.start()
        assert any(
            blk_start < start_pos < blk_end
            for blk_start, blk_end, _, _ in reduced_motion_blocks
        ), f"Found animation outside prefers-reduced-motion: no-preference: {anim_match.group(0)}"
        time_match = re.search(r"\b(\d+(?:\.\d+)?)(ms|s)\b", anim_match.group(1))
        assert time_match is not None, f"Missing duration in animation: {anim_match.group(0)}"
        val = float(time_match.group(1))
        unit = time_match.group(2)
        duration_sec = val / 1000.0 if unit == "ms" else val
        assert duration_sec >= 0.5, (
            f"Animation faster than 2 Hz ({duration_sec}s < 0.5s): {anim_match.group(0)}"
        )

    # Smoke and sparks must be strictly gated on .card-fault-active inside animations,
    # and never unconditionally visible on .chibi-smoke / .chibi-spark.
    for rule_match in re.finditer(r"([^{}]+)\{([^}]*)\}", leading_css):
        selectors, decls = rule_match.group(1), rule_match.group(2)
        if selectors.strip() in (".chibi-smoke", ".chibi-spark", ".chibi-layer-fault"):
            assert re.search(r"\bopacity\s*:\s*0(?:\.0+)?\b", decls), (
                f"Expected opacity: 0 base rule on {selectors.strip()}"
            )


def test_app_js_phase_aware_stage_banner_and_atmospheric_motion() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "stage-phase-banner",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "retry-form",
  "bakeoff-form",
  "clean-form",
  "lock-form",
]) {
  elements[id] = makeElement();
}
elements["action-feedback"].className = "feedback-banner hidden";
elements["stage-phase-banner"].className = "stage-phase-banner phase-init";
const tabElements = makeStudioTabsAndPanels(elements);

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
  body: makeElement("body"),
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === "button[data-action]") return actionButtonList;
    if (selector === '[role="tab"]') return tabElements;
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
  room: { name: "dojo", phase: "INIT", status: "IDLE", current_round: 0, decisions_rev: 0 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief\\n\\nAtmospheric test",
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
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 1,
      cooldown_until: null,
      last_error: null,
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

const fetch = (url) => {
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Number,
  Array,
  Object,
  Promise,
  encodeURIComponent,
};

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByTag(ch, tag));
  }
  return out;
}

function findFirstByClass(root, cls) {
  return collectByClass(root, cls)[0] || null;
}

const EXPECTED_BANNERS = {
  INIT: "INIT: Domain ready \\u2014 enter a task brief to launch Council",
  COUNCIL: "COUNCIL: Independent drafting",
  CRITIQUE: "CRITIQUE: Cross-examining peer deltas & highlighting risks",
  LOCKED: "LOCKED: Canonical decisions binding \\u2014 ready for Bake-Off",
  BAKEOFF: "BAKEOFF: Forging isolated worktrees & running verification",
};

function assertPhaseClassesAndBanner(phase) {
  const phaseLower = phase.toLowerCase();
  const stageEl = elements["cyber-dojo-stage"];
  const bannerEl = elements["stage-phase-banner"];
  assert.strictEqual(stageEl.className, "cyber-dojo-stage phase-" + phaseLower);
  assert.strictEqual(bannerEl.className, "stage-phase-banner phase-" + phaseLower);
  assert.strictEqual(bannerEl.textContent, EXPECTED_BANNERS[phase]);
  for (const other of Object.keys(EXPECTED_BANNERS)) {
    if (other !== phase) {
      assert.strictEqual(stageEl.classList.contains("phase-" + other.toLowerCase()), false);
      assert.strictEqual(bannerEl.classList.contains("phase-" + other.toLowerCase()), false);
    }
  }
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 15));

  // 1) Initial render in INIT phase + SVG conduit packet & atmospheric Mecha-Orb geometry
  assertPhaseClassesAndBanner("INIT");

  const conduits = collectByClass(elements["cyber-dojo-stage"], "stage-conduit");
  assert.strictEqual(conduits.length, 2);
  for (const conduit of conduits) {
    const packet = findFirstByClass(conduit, "conduit-packet");
    assert.ok(packet, "Missing .conduit-packet inside conduit");
    assert.strictEqual(packet.tagName, "CIRCLE");
    assert.strictEqual(packet.classList.contains("rika-anim"), true);
  }

  const stageCards = collectByClass(elements["cyber-dojo-stage"], "cyber-card");
  assert.strictEqual(stageCards.length, 2);
  for (const card of stageCards) {
    assert.strictEqual(card.getAttribute("data-bot-role"), "council");
    assert.strictEqual(card.getAttribute("data-bot-state"), "idle");
    assert.strictEqual(card.getAttribute("data-bot-active"), "false");
    assert.ok(["agy", "codex"].includes(card.getAttribute("data-adapter")));

    const svg = findFirstByClass(card, "chibi-bot-svg");
    assert.ok(svg, "Missing .chibi-bot-svg");
    assert.strictEqual(svg.getAttribute("viewBox"), "0 0 180 140");
    assert.strictEqual(collectByTag(svg, "defs").length, 0, "Chibi SVG must have 0 <defs> tags");
    assert.strictEqual(svg.getAttribute("data-bot-role"), "council");

    for (const animCls of [
      "chibi-body-group",
      "chibi-core",
      "chibi-think-ring",
      "chibi-verify-ring",
      "chibi-fume-1",
      "chibi-fume-2",
      "chibi-fume-3",
      "chibi-smoke-1",
      "chibi-smoke-2",
      "chibi-smoke-3",
      "chibi-spark",
    ]) {
      const node = findFirstByClass(svg, animCls);
      assert.ok(node, "Missing SVG node ." + animCls);
      assert.strictEqual(node.classList.contains("rika-anim"), true, "." + animCls + " must carry rika-anim");
    }
    for (const roleCls of [
      "chibi-role-council",
      "chibi-role-orchestrator",
      "chibi-role-worker",
      "chibi-role-verifier",
      "chibi-fault-visor",
    ]) {
      assert.ok(findFirstByClass(svg, roleCls), "Missing SVG role/state layer ." + roleCls);
    }
  }

  // 2) In-place reconcile across all 5 phases + full rebuild across phases + unknown/prototype fallback
  for (const phase of ["COUNCIL", "CRITIQUE", "LOCKED", "BAKEOFF", "INIT"]) {
    const snap = JSON.parse(JSON.stringify(currentState));
    snap.room.phase = phase;
    latestEventSource.emit("snapshot", { data: JSON.stringify(snap) });
    assertPhaseClassesAndBanner(phase);
  }

  // Force full stage rebuild (different agent list signature) in BAKEOFF, then back to 2 agents in CRITIQUE
  const rebuildBakeoff = JSON.parse(JSON.stringify(currentState));
  rebuildBakeoff.room.phase = "BAKEOFF";
  rebuildBakeoff.agents.push(Object.assign({}, rebuildBakeoff.agents[0], { name: "claude", adapter: "claude" }));
  latestEventSource.emit("snapshot", { data: JSON.stringify(rebuildBakeoff) });
  assertPhaseClassesAndBanner("BAKEOFF");

  const rebuildCritique = JSON.parse(JSON.stringify(currentState));
  rebuildCritique.room.phase = "CRITIQUE";
  latestEventSource.emit("snapshot", { data: JSON.stringify(rebuildCritique) });
  assertPhaseClassesAndBanner("CRITIQUE");

  // Unknown and prototype-key phases safely fall back to INIT
  for (const badPhase of ["UNKNOWN", "toString"]) {
    const snap = JSON.parse(JSON.stringify(currentState));
    snap.room.phase = badPhase;
    latestEventSource.emit("snapshot", { data: JSON.stringify(snap) });
    assertPhaseClassesAndBanner("INIT");
  }

  // 3) Active vs settled card classes (card-active / card-fault-active)
  const getAgyCard = () =>
    collectByClass(elements["cyber-dojo-stage"], "cyber-card").find((c) => c.dataset.agent === "agy");

  // Active coding -> state-coding, card-active, NOT card-fault-active
  const runningBakeoff = JSON.parse(JSON.stringify(currentState));
  runningBakeoff.room.phase = "BAKEOFF";
  runningBakeoff.room.status = "RUNNING";
  runningBakeoff.agents[0].is_running = true;
  runningBakeoff.agents[0].active_command = "bakeoff";
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningBakeoff) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "tool",
      text: "edit_file",
      timestamp: "2026-12-16T00:00:01Z",
      activity: "coding",
      detail: "edit_file",
      replay: false,
    }),
  });
  let agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-coding"), true);
  assert.strictEqual(agyCard.classList.contains("card-active"), true);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), false);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "coding");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "true");

  // Settled done in BAKEOFF -> state-done, NOT card-active, NOT card-fault-active
  const settledDone = JSON.parse(JSON.stringify(runningBakeoff));
  settledDone.room.status = "IDLE";
  settledDone.agents[0].is_running = false;
  settledDone.agents[0].active_command = null;
  latestEventSource.emit("snapshot", { data: JSON.stringify(settledDone) });
  agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-done"), true);
  assert.strictEqual(agyCard.classList.contains("card-active"), false);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), false);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "done");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "false");

  // Retrying -> state-retrying, card-active, card-fault-active
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningBakeoff) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "status",
      text: "retrying",
      timestamp: "2026-12-16T00:00:02Z",
      activity: "retrying",
      detail: "Retrying...",
      replay: false,
    }),
  });
  agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-retrying"), true);
  assert.strictEqual(agyCard.classList.contains("card-active"), true);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), true);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "true");

  // Active error while room.status === "RUNNING" -> state-error, card-fault-active, NOT card-active
  const activeError = JSON.parse(JSON.stringify(currentState));
  activeError.room.phase = "COUNCIL";
  activeError.room.status = "RUNNING";
  activeError.agents[0].is_running = false;
  activeError.agents[0].status = "ERROR";
  activeError.agents[0].last_error = "Process exited 1";
  latestEventSource.emit("snapshot", { data: JSON.stringify(activeError) });
  agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-error"), true);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), true);
  assert.strictEqual(agyCard.classList.contains("card-active"), false);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "false");

  // Settled error (is_running: false, room.status === "IDLE") -> state-error, NOT card-fault-active, NOT card-active
  const settledError = JSON.parse(JSON.stringify(activeError));
  settledError.room.status = "IDLE";
  latestEventSource.emit("snapshot", { data: JSON.stringify(settledError) });
  agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-error"), true);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), false);
  assert.strictEqual(agyCard.classList.contains("card-active"), false);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "false");

  // Cooldown -> state-cooldown, card-fault-active, NOT card-active
  const cooldownSnap = JSON.parse(JSON.stringify(currentState));
  cooldownSnap.room.phase = "COUNCIL";
  cooldownSnap.room.status = "IDLE";
  cooldownSnap.agents[0].status = "RATE_LIMITED";
  cooldownSnap.agents[0].cooldown_until = "2026-12-16T01:00:00Z";
  latestEventSource.emit("snapshot", { data: JSON.stringify(cooldownSnap) });
  agyCard = getAgyCard();
  assert.strictEqual(agyCard.classList.contains("state-cooldown"), true);
  assert.strictEqual(agyCard.classList.contains("card-fault-active"), true);
  assert.strictEqual(agyCard.classList.contains("card-active"), false);
  assert.strictEqual(agyCard.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(agyCard.getAttribute("data-bot-active"), "false");

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)





def test_app_js_option_c_swarm_cockpit_controls_role_keying_and_draft_preservation() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "stage-phase-banner",
  "stage-mode-toggle-btn",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "check-health-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "critique-fresh",
  "critique-allow-partial",
  "retry-form",
  "retry-force",
  "bakeoff-form",
  "bakeoff-spec",
  "bakeoff-allow-dirty",
  "clean-form",
  "clean-all",
  "lock-form",
  "lock-title",
  "lock-body",
  "lock-supersedes",
  "swarm-form",
  "swarm-goal",
  "swarm-review-plan",
  "swarm-orchestrator-select",
  "swarm-verifier-select",
  "swarm-max-workers",
  "swarm-per-cli-cap",
  "swarm-test-parallel",
  "swarm-concurrency-hint",
  "swarm-controls-bar",
  "swarm-run-meta",
  "swarm-cockpit",
  "swarm-topology",
  "swarm-queue-rail",
  "swarm-tasks-list",
  "swarm-promote-merge",
  "swarm-promote-partial",
  "swarm-attempts-list",
  "swarm-board-pre",
  "swarm-tier1-badge",
  "swarm-inject-form",
  "swarm-inject-title",
  "swarm-inject-desc",
  "swarm-inject-paths",
  "swarm-inject-deps",
  "swarm-inject-preferred",
  "swarm-edit-form",
  "swarm-edit-task-id",
  "swarm-edit-title",
  "swarm-edit-desc",
  "swarm-edit-paths",
  "swarm-edit-priority",
  "swarm-override-form",
  "swarm-override-task-id",
  "swarm-override-status",
  "swarm-override-reason",
  "swarm-override-approve",
]) {
  const tag = id.endsWith("-select") || id === "swarm-inject-preferred" || id === "swarm-override-status"
    ? "select"
    : id === "swarm-max-workers" || id === "swarm-per-cli-cap" || id === "swarm-test-parallel"
      ? "input"
      : id === "swarm-concurrency-hint"
        ? "span"
        : id.endsWith("-form")
          ? "form"
          : id.endsWith("-btn")
            ? "button"
            : "div";
  elements[id] = makeElement(tag);
  elements[id].id = id;
}

elements["swarm-max-workers"].type = "number";
elements["swarm-max-workers"].value = "3";
elements["swarm-per-cli-cap"].type = "number";
elements["swarm-per-cli-cap"].value = "1";
elements["swarm-concurrency-hint"].className = "meta-text swarm-concurrency-hint hidden";

for (const cbId of [
  "swarm-review-plan",
  "swarm-test-parallel",
  "swarm-promote-merge",
  "swarm-promote-partial",
  "swarm-override-approve",
  "council-allow-partial",
  "critique-fresh",
  "critique-allow-partial",
  "retry-force",
  "bakeoff-allow-dirty",
  "clean-all",
]) {
  elements[cbId].type = "checkbox";
}

for (const dlgId of ["swarm-inject-dialog", "swarm-edit-dialog", "swarm-override-dialog"]) {
  const dlg = makeElement("dialog");
  dlg.id = dlgId;
  elements[dlgId] = dlg;
}

for (const [btnId, actionName] of [
  ["swarm-start-btn", "start"],
  ["swarm-config-btn", "config"],
  ["swarm-pause-btn", "pause"],
  ["swarm-pause-now-btn", "pause_immediate"],
  ["swarm-resume-btn", "resume"],
  ["swarm-cancel-btn", "cancel"],
  ["swarm-inject-open-btn", "inject"],
  ["swarm-promote-btn", "promote"],
  ["swarm-clean-btn", "clean"],
  ["swarm-inject-submit-btn", "inject-submit"],
  ["swarm-edit-submit-btn", "edit-submit"],
  ["swarm-override-submit-btn", "override-submit"],
]) {
  const btn = makeElement("button");
  btn.id = btnId;
  btn.setAttribute("data-swarm-action", actionName);
  elements[btnId] = btn;
}

for (const [cancelId] of [
  ["swarm-inject-cancel-btn"],
  ["swarm-edit-cancel-btn"],
  ["swarm-override-cancel-btn"],
]) {
  const btn = makeElement("button");
  btn.id = cancelId;
  elements[cancelId] = btn;
}

for (const [filterId, filterKey] of [
  ["swarm-filter-all", "ALL"],
  ["swarm-filter-active", "ACTIVE"],
  ["swarm-filter-redo", "REDO"],
  ["swarm-filter-queued", "QUEUED"],
  ["swarm-filter-done", "DONE"],
]) {
  const btn = makeElement("button");
  btn.id = filterId;
  btn.setAttribute("data-swarm-filter", filterKey);
  elements[filterId] = btn;
}

elements["action-feedback"].className = "feedback-banner hidden";
elements["stage-phase-banner"].className = "stage-phase-banner phase-init";
elements["swarm-cockpit"].className = "swarm-cockpit hidden";
elements["swarm-controls-bar"].className = "swarm-controls-bar hidden";
elements["motion-toggle-btn"].textContent = "Pause Motion";
const tabElements = makeStudioTabsAndPanels(elements);

const actionButtons = {};
const actionButtonList = [];
for (const action of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
  const btn = makeElement("button");
  btn.dataset.action = action;
  btn.setAttribute("data-action", action);
  actionButtons[action] = btn;
  actionButtonList.push(btn);
}

function collectMatchingFromTrees(selector) {
  const visited = new Set();
  const matches = [];
  function walk(node) {
    if (!node || visited.has(node)) return;
    visited.add(node);
    if (_nodeMatchesSelector(node, selector)) {
      matches.push(node);
    }
    for (const ch of node.childNodes || []) {
      walk(ch);
    }
  }
  for (const key of Object.keys(elements)) {
    walk(elements[key]);
  }
  return matches;
}

const bodyEl = makeElement("body");
const docListeners = {};
const document = {
  body: bodyEl,
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') return tabElements;
    if (selector === "button[data-action]") return actionButtonList;
    return collectMatchingFromTrees(selector);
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
  room: { name: "dojo", phase: "LOCKED", status: "IDLE", current_round: 2, decisions_rev: 1 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief\\n\\nBuild Option C.",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "READY",
      turns: 1,
      total_turns: 2,
      cooldown_until: null,
      last_error: null,
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 1,
      total_turns: 1,
      cooldown_until: null,
      last_error: null,
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

let currentSwarmState = {
  run: null,
  tasks: [],
  controls: [],
  attempts: [],
  board_md: "",
};

const fetchCalls = [];
let return409ForCancel = false;
let pendingCleanPromise = null;
const fetch = (url, opts = {}) => {
  const method = (opts && opts.method) || "GET";
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  fetchCalls.push({ url, method, body, credentials: opts && opts.credentials });

  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentSwarmState)),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/start") {
    return Promise.resolve({
      ok: true,
      status: 202,
      json: async () => ({ run_id: "sw-2", status: "RUNNING" }),
    });
  }
  if (url === "/api/swarm/config") {
    if (method === "GET") {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          orchestrator_agent: "agy",
          verifier_agent: "codex",
          max_concurrent_per_cli: 1,
          max_total_workers: 3,
          test_parallel: false,
        }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: body.orchestrator_agent || "agy",
        verifier_agent: body.verifier_agent || "codex",
        max_concurrent_per_cli: body.max_concurrent_per_cli ?? 1,
        max_total_workers: body.max_total_workers ?? 3,
        test_parallel: Boolean(body.test_parallel),
      }),
    });
  }
  if (url === "/api/agents/health-check" && method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ checked_at: "2026-12-18T00:00:00Z", reset_count: 0, agents: {} }),
    });
  }
  if (url.startsWith("/api/agents/") && url.endsWith("/health-check") && method === "POST") {
    const agName = decodeURIComponent(url.slice("/api/agents/".length, -"/health-check".length));
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        checked_at: "2026-12-18T00:00:00Z",
        reset_count: 0,
        agents: { [agName]: { agent_name: agName, enabled: true, ok: true, reset: false, detail: "" } },
      }),
    });
  }
  if (url === "/api/swarm/pause") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run_id: "sw-1", status: body.immediate ? "PAUSED" : "PAUSING", queued: true, control_id: 10 }),
    });
  }
  if (url === "/api/swarm/resume") {
    return Promise.resolve({
      ok: true,
      status: 202,
      json: async () => ({ run_id: "sw-1", status: "RUNNING" }),
    });
  }
  if (url === "/api/clean" && pendingCleanPromise) {
    return pendingCleanPromise();
  }
  if (url === "/api/swarm/cancel") {
    if (return409ForCancel) {
      return Promise.resolve({
        ok: false,
        status: 409,
        json: async () => ({ error: "Swarm run already finished" }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run_id: "sw-1", status: "CANCELLED", queued: false, control_id: 11 }),
    });
  }
  if (url === "/api/swarm/tasks" && method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run_id: "sw-1", queued: true, control_id: 12, task: null, status: "PENDING" }),
    });
  }
  if (url === "/api/swarm/tasks/2" && method === "PATCH") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        run_id: "sw-1",
        queued: false,
        control_id: 13,
        task: { id: 2, title: body.title || "Edited", status: "QUEUED" },
        status: "APPLIED",
      }),
    });
  }
  if (url === "/api/swarm/tasks/3/override" && method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        run_id: "sw-1",
        queued: false,
        control_id: 14,
        task: { id: 3, title: "Task Three", status: body.to_status },
        status: "APPLIED",
      }),
    });
  }
  if (url === "/api/swarm/tasks/4/diff" && method === "GET") {
    return Promise.resolve({
      ok: true,
      status: 200,
      text: async () => "diff --git a/app.py b/app.py\\n+print('ok')",
    });
  }
  if (url === "/api/swarm/promote") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run_id: "sw-1", target_branch: "main", merged_commit: "abcdef123456", strategy: "ff-only" }),
    });
  }
  if (url === "/api/swarm/clean") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ removed_worktrees: 2, removed_branches: 1, pruned_logs: 3, cleaned_runs: 1, warnings: [] }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + method + " " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Number,
  Array,
  Object,
  Promise,
  encodeURIComponent,
};

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByTag(ch, tag));
  }
  return out;
}

function assertCleanFeedback(expectedSubstring, expectedClass) {
  const banner = elements["action-feedback"];
  assert.ok(banner.textContent.includes(expectedSubstring), "Expected '" + expectedSubstring + "' in '" + banner.textContent + "'");
  assert.ok(!banner.textContent.includes("{") && !banner.textContent.includes("}"), "Braces leaked: " + banner.textContent);
  assert.strictEqual(banner.childNodes.length, 0);
  assert.strictEqual(banner.classList.contains(expectedClass), true);
  assert.strictEqual(banner.classList.contains("feedback-warn"), false);
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 20));

  // 1) Initial fetch includes /api/swarm alongside /api/state; defaults to council when run === null.
  assert.ok(fetchCalls.some((c) => c.url === "/api/state" && c.method === "GET"));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm" && c.method === "GET"));
  assert.strictEqual(elements["cyber-dojo-stage"].classList.contains("hidden"), false);
  assert.strictEqual(elements["swarm-cockpit"].classList.contains("hidden"), true);
  assert.strictEqual(elements["swarm-orchestrator-select"].children.length >= 2, true);
  assert.strictEqual(elements["swarm-verifier-select"].children.length >= 2, true);

  // 2) 6-tab navigation: Bake-Off -> Swarm -> Decisions -> History, Home -> Artifacts, End -> Brief
  elements["tab-bakeoff"].dispatchEvent("click");
  assert.strictEqual(elements["panel-bakeoff"].classList.contains("hidden"), false);
  elements["tab-bakeoff"].dispatchEvent("keydown", { key: "ArrowRight" });
  assert.strictEqual(elements["tab-swarm"].getAttribute("aria-selected"), "true");
  assert.strictEqual(elements["panel-swarm"].classList.contains("hidden"), false);
  elements["tab-swarm"].dispatchEvent("keydown", { key: "ArrowRight" });
  assert.strictEqual(elements["tab-decisions"].getAttribute("aria-selected"), "true");
  elements["tab-decisions"].dispatchEvent("keydown", { key: "ArrowRight" });
  assert.strictEqual(elements["tab-history"].getAttribute("aria-selected"), "true");
  elements["tab-history"].dispatchEvent("keydown", { key: "Home" });
  assert.strictEqual(elements["tab-artifacts"].getAttribute("aria-selected"), "true");
  elements["tab-artifacts"].dispatchEvent("keydown", { key: "End" });
  assert.strictEqual(elements["tab-brief"].getAttribute("aria-selected"), "true");

  // 3) Swarm SSE auto-switches once to "swarm" on RUNNING, and manual #stage-mode-toggle-btn is sticky across 1 Hz SSE!
  const runningSwarm = {
    run: {
      id: "sw-1",
      status: "RUNNING",
      goal_md: "Ship Option C cockpit",
      base_branch: "main",
      integration_branch: "rika/swarm/sw-1/integration",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 3,
      cycle_count: 1,
      no_progress_count: 0,
      total_tasks: 4,
      total_llm_turns: 3,
      cleaned_at: null,
      promoted_at: null,
    },
    tasks: [
      {
        id: 1,
        task_key: "t1",
        priority: 10,
        title: "Task One",
        description: "Worker active task",
        allowed_paths: ["src/worker.py"],
        depends_on: [],
        preferred_agent: "agy",
        assigned_agent: "agy",
        verifier_agent: null,
        cross_cli_verified: null,
        status: "RUNNING",
        retry_count: 0,
        rate_limit_count: 0,
        last_feedback: null,
        last_diff_path: null,
      },
      {
        id: 2,
        task_key: "t2",
        priority: 20,
        title: "Task Two",
        description: "Queued task desc",
        allowed_paths: ["src/queue.py"],
        depends_on: ["t1"],
        preferred_agent: "codex",
        assigned_agent: null,
        verifier_agent: null,
        cross_cli_verified: null,
        status: "QUEUED",
        retry_count: 0,
        rate_limit_count: 0,
        last_feedback: null,
        last_diff_path: null,
      },
      {
        id: 3,
        task_key: "t3",
        priority: 30,
        title: "Task Three",
        description: "Redo task desc",
        allowed_paths: ["src/redo.py"],
        depends_on: [],
        preferred_agent: null,
        assigned_agent: "codex",
        verifier_agent: "agy",
        cross_cli_verified: 1,
        status: "REDO",
        retry_count: 1,
        rate_limit_count: 0,
        last_feedback: "Fix edge case",
        last_diff_path: ".rika/artifacts/swarm_sw-1_t3_a1.diff",
      },
      {
        id: 4,
        task_key: "t4",
        priority: 40,
        title: "Task Four",
        description: "Self verified finished task",
        allowed_paths: ["src/done.py"],
        depends_on: [],
        preferred_agent: "agy",
        assigned_agent: "agy",
        verifier_agent: "agy",
        cross_cli_verified: 0,
        status: "FINISHED",
        retry_count: 0,
        rate_limit_count: 0,
        last_feedback: "[SELF_VERIFIED] looks good",
        last_diff_path: ".rika/artifacts/swarm_sw-1_t4_a1.diff",
      },
    ],
    controls: [{ id: 1, command: "INJECT", status: "PENDING" }],
    attempts: [
      {
        id: 101,
        task_id: 4,
        attempt_no: 1,
        worker_agent: "agy",
        verifier_agent: "agy",
        tier1_checks_configured: 0,
        tier1_status: "NONE_CONFIGURED",
        tier1_summary: "No Tier 1 checks configured",
        tier2_verdict: "FINISHED",
        tier2_summary: "Verified cleanly",
        diff_path: ".rika/artifacts/swarm_sw-1_t4_a1.diff",
        outcome: "OK",
      },
    ],
    board_md: "# Swarm Board\\n- **Tier 1 Checks:** `NONE_CONFIGURED`\\n- #4 `t4` [FINISHED] [SELF_VERIFIED]",
  };
  currentSwarmState = JSON.parse(JSON.stringify(runningSwarm));
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });

  assert.strictEqual(elements["swarm-cockpit"].classList.contains("hidden"), false);
  assert.strictEqual(elements["cyber-dojo-stage"].classList.contains("hidden"), true);
  assert.strictEqual(elements["swarm-controls-bar"].classList.contains("hidden"), false);

  // User clicks toggle -> switches to council and stays there across 1 Hz RUNNING swarm SSE!
  elements["stage-mode-toggle-btn"].dispatchEvent("click");
  assert.strictEqual(elements["cyber-dojo-stage"].classList.contains("hidden"), false);
  assert.strictEqual(elements["swarm-cockpit"].classList.contains("hidden"), true);

  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  assert.strictEqual(elements["cyber-dojo-stage"].classList.contains("hidden"), false, "1 Hz SSE snapped back against manual stage selection");
  assert.strictEqual(elements["swarm-cockpit"].classList.contains("hidden"), true);

  // Toggle back to swarm
  elements["stage-mode-toggle-btn"].dispatchEvent("click");
  assert.strictEqual(elements["swarm-cockpit"].classList.contains("hidden"), false);

  // 4) Active room lease: live swarm keeps pause/pause-now/cancel/inject enabled,
  //    while external lease (run.status !== "RUNNING" && !== "PAUSING") locks mutating controls (diff stays enabled!).
  const leasedState = JSON.parse(JSON.stringify(currentState));
  leasedState.lease_active = true;
  latestEventSource.emit("snapshot", { data: JSON.stringify(leasedState) });

  for (const a of ["council", "critique", "retry", "lock", "bakeoff", "clean"]) {
    assert.strictEqual(actionButtons[a].disabled, true);
    assert.strictEqual(actionButtons[a].title, "Domain lease active");
  }
  for (const btnId of ["swarm-pause-btn", "swarm-pause-now-btn", "swarm-cancel-btn", "swarm-inject-open-btn"]) {
    assert.strictEqual(elements[btnId].disabled, false, btnId + " must NOT lock during live RUNNING swarm");
  }

  const externalLeaseSwarm = JSON.parse(JSON.stringify(currentSwarmState));
  externalLeaseSwarm.run.status = "PAUSED";
  latestEventSource.emit("swarm", { data: JSON.stringify(externalLeaseSwarm) });
  for (const btnId of [
    "swarm-start-btn",
    "swarm-config-btn",
    "swarm-pause-btn",
    "swarm-pause-now-btn",
    "swarm-resume-btn",
    "swarm-cancel-btn",
    "swarm-inject-open-btn",
    "swarm-promote-btn",
    "swarm-clean-btn",
  ]) {
    assert.strictEqual(elements[btnId].disabled, true, btnId + " must lock under external lease");
  }
  const extT4Btns = collectByTag(
    elements["swarm-tasks-list"].children.find((r) => r.dataset.taskId === "4"),
    "button"
  );
  assert.strictEqual(extT4Btns.find((b) => b.dataset.swarmAction === "diff").disabled, false, "diff must stay enabled under external lease");

  // ERROR room.status locks swarm-start-btn when not leased
  const errSnap = JSON.parse(JSON.stringify(currentState));
  errSnap.room.status = "ERROR";
  const idleSwarmForErr = JSON.parse(JSON.stringify(currentSwarmState));
  idleSwarmForErr.run.status = "COMPLETED";
  latestEventSource.emit("swarm", { data: JSON.stringify(idleSwarmForErr) });
  latestEventSource.emit("snapshot", { data: JSON.stringify(errSnap) });
  assert.strictEqual(elements["swarm-start-btn"].disabled, true, "swarm-start-btn must lock when room.status === ERROR");

  // Restore runningSwarm + leasedState for task row action checks
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  latestEventSource.emit("snapshot", { data: JSON.stringify(leasedState) });

  const taskRows = elements["swarm-tasks-list"].children;
  assert.strictEqual(taskRows.length, 4);
  const rowByTaskId = {};
  for (const row of taskRows) {
    rowByTaskId[row.dataset.taskId] = row;
  }
  const t1Btns = collectByTag(rowByTaskId["1"], "button");
  const t2Btns = collectByTag(rowByTaskId["2"], "button");
  const t3Btns = collectByTag(rowByTaskId["3"], "button");
  const t4Btns = collectByTag(rowByTaskId["4"], "button");
  assert.strictEqual(t1Btns.find((b) => b.dataset.swarmAction === "edit").disabled, true);
  assert.strictEqual(t1Btns.find((b) => b.dataset.swarmAction === "override").disabled, true);
  assert.strictEqual(t2Btns.find((b) => b.dataset.swarmAction === "edit").disabled, false);
  assert.strictEqual(t2Btns.find((b) => b.dataset.swarmAction === "override").disabled, false);
  assert.strictEqual(t3Btns.find((b) => b.dataset.swarmAction === "edit").disabled, false);
  assert.strictEqual(t4Btns.find((b) => b.dataset.swarmAction === "diff").disabled, false);

  // Disabled task-cancel for CANCELLED/INVALID while override stays enabled
  const terminalTaskSwarm = JSON.parse(JSON.stringify(currentSwarmState));
  terminalTaskSwarm.tasks.push(
    {
      id: 5,
      task_key: "t5",
      priority: 50,
      title: "Cancelled Task",
      description: "",
      allowed_paths: ["src/c.py"],
      depends_on: [],
      preferred_agent: null,
      assigned_agent: null,
      verifier_agent: null,
      cross_cli_verified: null,
      status: "CANCELLED",
      retry_count: 0,
      rate_limit_count: 0,
      last_feedback: null,
      last_diff_path: null,
    },
    {
      id: 6,
      task_key: "t6",
      priority: 60,
      title: "Invalid Task",
      description: "",
      allowed_paths: ["src/i.py"],
      depends_on: [],
      preferred_agent: null,
      assigned_agent: null,
      verifier_agent: null,
      cross_cli_verified: null,
      status: "INVALID",
      retry_count: 0,
      rate_limit_count: 0,
      last_feedback: null,
      last_diff_path: null,
    }
  );
  latestEventSource.emit("swarm", { data: JSON.stringify(terminalTaskSwarm) });
  const updatedRows = elements["swarm-tasks-list"].children;
  const t5Row = updatedRows.find((r) => r.dataset.taskId === "5");
  const t6Row = updatedRows.find((r) => r.dataset.taskId === "6");
  const t5Btns = collectByTag(t5Row, "button");
  const t6Btns = collectByTag(t6Row, "button");
  assert.strictEqual(t5Btns.find((b) => b.dataset.swarmAction === "task-cancel").disabled, true);
  assert.strictEqual(t5Btns.find((b) => b.dataset.swarmAction === "override").disabled, false);
  assert.strictEqual(t6Btns.find((b) => b.dataset.swarmAction === "task-cancel").disabled, true);
  assert.strictEqual(t6Btns.find((b) => b.dataset.swarmAction === "override").disabled, false);
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });

  // 5) Role+task_id telemetry isolation: agy orchestrator vs agy worker(task 1) vs non-swarm agy
  const runningCouncilSnap = JSON.parse(JSON.stringify(leasedState));
  runningCouncilSnap.agents[0].is_running = true;
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningCouncilSnap) });

  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      kind: "status",
      text: "Planning",
      timestamp: "2026-12-16T00:00:01Z",
      activity: "thinking",
      detail: "Planning cycle 1",
      replay: false,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "worker",
      task_id: 1,
      kind: "tool",
      text: "edit_file",
      timestamp: "2026-12-16T00:00:02Z",
      activity: "coding",
      detail: "Editing worker.py",
      replay: false,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      kind: "tool",
      text: "read_file",
      timestamp: "2026-12-16T00:00:03Z",
      activity: "reading",
      detail: "Council read",
      replay: false,
    }),
  });

  const orchNode = collectByClass(elements["swarm-topology"], "swarm-node-orchestrator")[0];
  const workerCard1 = collectByClass(elements["swarm-topology"], "swarm-worker-card").find(
    (el) => el.dataset.taskId === "1"
  );
  const councilAgyCard = collectByClass(elements["cyber-dojo-stage"], "cyber-card").find(
    (el) => el.dataset.agent === "agy"
  );
  assert.ok(orchNode && orchNode.textContent.includes("Planning cycle 1"), "Orchestrator telemetry clobbered");
  assert.ok(!orchNode.textContent.includes("Editing worker.py"), "Worker leaked into orchestrator");
  assert.ok(workerCard1 && workerCard1.textContent.includes("Editing worker.py"));
  assert.ok(councilAgyCard && councilAgyCard.textContent.includes("Council read"));

  // 6) SELF_VERIFIED, NONE_CONFIGURED, REDO SVG arc .rika-anim + Pause Motion, and queue filter chips
  assert.ok(elements["swarm-topology"].textContent.includes("NONE_CONFIGURED"));
  assert.ok(elements["swarm-topology"].textContent.includes("SELF_VERIFIED"));
  assert.ok(rowByTaskId["4"].textContent.includes("SELF_VERIFIED"));
  assert.ok(elements["swarm-attempts-list"].textContent.includes("NONE_CONFIGURED"));
  assert.ok(elements["swarm-attempts-list"].textContent.includes("SELF_VERIFIED"));

  const redoPacket = collectByClass(elements["swarm-topology"], "swarm-redo-packet")[0];
  assert.ok(redoPacket && redoPacket.classList.contains("rika-anim"), "RE-DO arc packet must carry .rika-anim");
  elements["motion-toggle-btn"].dispatchEvent("click");
  assert.strictEqual(bodyEl.classList.contains("motion-paused"), true);
  elements["motion-toggle-btn"].dispatchEvent("click");
  assert.strictEqual(bodyEl.classList.contains("motion-paused"), false);

  elements["swarm-filter-redo"].dispatchEvent("click");
  assert.deepStrictEqual(elements["swarm-tasks-list"].children.map((c) => c.dataset.taskId), ["3"]);
  elements["swarm-filter-queued"].dispatchEvent("click");
  assert.deepStrictEqual(elements["swarm-tasks-list"].children.map((c) => c.dataset.taskId), ["2"]);
  elements["swarm-filter-done"].dispatchEvent("click");
  assert.deepStrictEqual(elements["swarm-tasks-list"].children.map((c) => c.dataset.taskId), ["4"]);
  elements["swarm-filter-active"].dispatchEvent("click");
  assert.deepStrictEqual(elements["swarm-tasks-list"].children.map((c) => c.dataset.taskId), ["1"]);
  elements["swarm-filter-all"].dispatchEvent("click");
  assert.strictEqual(elements["swarm-tasks-list"].children.length, 4);

  // 7) Persistent <dialog> modals + draft preservation across 1 Hz SSE swarm updates
  const injectDlg = elements["swarm-inject-dialog"];
  elements["swarm-inject-open-btn"].dispatchEvent("click");
  assert.strictEqual(injectDlg.open, true);
  assert.strictEqual(injectDlg.classList.contains("hidden"), false);
  elements["swarm-inject-title"].value = "Draft inject title";
  elements["swarm-inject-desc"].value = "Draft inject desc";
  elements["swarm-inject-paths"].value = "src/new.py, tests/test_new.py";
  elements["swarm-inject-deps"].value = "t1";
  elements["swarm-inject-preferred"].value = "codex";
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  assert.strictEqual(injectDlg.open, true);
  assert.strictEqual(elements["swarm-inject-title"].value, "Draft inject title");
  assert.strictEqual(elements["swarm-inject-paths"].value, "src/new.py, tests/test_new.py");
  assert.strictEqual(elements["swarm-inject-preferred"].value, "codex");

  elements["swarm-inject-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  const injectCall = fetchCalls.find((c) => c.url === "/api/swarm/tasks" && c.method === "POST");
  assert.ok(injectCall);
  assert.deepStrictEqual(injectCall.body.allowed_paths, ["src/new.py", "tests/test_new.py"]);
  assert.deepStrictEqual(injectCall.body.depends_on, ["t1"]);
  assert.strictEqual(injectDlg.open, false);
  assertCleanFeedback("queued", "feedback-info");

  // Edit dialog draft preservation & PATCH
  const editDlg = elements["swarm-edit-dialog"];
  t2Btns.find((b) => b.dataset.swarmAction === "edit").dispatchEvent("click");
  assert.strictEqual(editDlg.open, true);
  assert.strictEqual(elements["swarm-edit-task-id"].value, "2");
  elements["swarm-edit-title"].value = "Updated Task Two";
  elements["swarm-edit-priority"].value = "5";
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  assert.strictEqual(editDlg.open, true);
  assert.strictEqual(elements["swarm-edit-title"].value, "Updated Task Two");
  assert.strictEqual(elements["swarm-edit-priority"].value, "5");
  elements["swarm-edit-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  const patchCall = fetchCalls.find((c) => c.url === "/api/swarm/tasks/2" && c.method === "PATCH");
  assert.ok(patchCall && patchCall.body.title === "Updated Task Two" && patchCall.body.priority === 5);
  assert.strictEqual(editDlg.open, false);
  assertCleanFeedback("Updated Task Two", "feedback-ok");

  // Override dialog draft preservation & POST
  const ovrDlg = elements["swarm-override-dialog"];
  t3Btns.find((b) => b.dataset.swarmAction === "override").dispatchEvent("click");
  assert.strictEqual(ovrDlg.open, true);
  elements["swarm-override-status"].value = "FINISHED";
  elements["swarm-override-reason"].value = "Human checked";
  elements["swarm-override-approve"].checked = true;
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  assert.strictEqual(ovrDlg.open, true);
  assert.strictEqual(elements["swarm-override-reason"].value, "Human checked");
  assert.strictEqual(elements["swarm-override-approve"].checked, true);
  elements["swarm-override-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  const ovrCall = fetchCalls.find((c) => c.url === "/api/swarm/tasks/3/override");
  assert.ok(ovrCall && ovrCall.body.to_status === "FINISHED" && ovrCall.body.approve_external === true);
  assert.strictEqual(ovrDlg.open, false);
  assertCleanFeedback("overridden", "feedback-ok");

  // 8) Diff Inspector + Pause / Pause Now / Resume (202) / Cancel / Config / Promote / Clean / Start (202)
  t4Btns.find((b) => b.dataset.swarmAction === "diff").dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(elements["inspector-output"].textContent.includes("print('ok')"));

  elements["swarm-pause-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/pause" && c.body.immediate === false));
  assertCleanFeedback("PAUSING", "feedback-info");

  elements["swarm-pause-now-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/pause" && c.body.immediate === true));
  assertCleanFeedback("PAUSED", "feedback-ok");

  currentSwarmState.run.status = "PAUSED";
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  elements["swarm-resume-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/resume"));
  assertCleanFeedback("RUNNING", "feedback-ok");

  elements["swarm-cancel-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/cancel"));

  currentSwarmState.run.status = "COMPLETED";
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  elements["swarm-config-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  const cfgPostCall = fetchCalls.find((c) => c.url === "/api/swarm/config" && c.method === "POST");
  assert.ok(cfgPostCall);
  assert.strictEqual(cfgPostCall.body.max_total_workers, 3);
  assert.strictEqual(cfgPostCall.body.max_concurrent_per_cli, 1);
  assert.strictEqual(cfgPostCall.body.test_parallel, false);
  assertCleanFeedback("workers: 3, per-CLI: 1, parallel Tier-1: off", "feedback-ok");

  elements["swarm-promote-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/promote"));
  assertCleanFeedback("Promoted", "feedback-ok");

  elements["swarm-clean-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm/clean"));
  assertCleanFeedback("Swarm cleanup", "feedback-ok");

  elements["swarm-goal"].value = "Build next feature";
  elements["swarm-review-plan"].checked = true;
  elements["swarm-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 15));
  const startCall = fetchCalls.find((c) => c.url === "/api/swarm/start");
  assert.ok(startCall && startCall.body.goal === "Build next feature" && startCall.body.review_plan === true);
  assertCleanFeedback("RUNNING", "feedback-ok");

  // 9) Disabled agents are excluded from #swarm-orchestrator-select, #swarm-verifier-select, and #swarm-inject-preferred;
  //    zero enabled agents renders a disabled placeholder option (value === "").
  const mixedAgentsSnap = JSON.parse(JSON.stringify(currentState));
  mixedAgentsSnap.agents.unshift({
    name: "claude",
    adapter: "claude",
    enabled: false,
    status: "DISABLED",
    turns: 0,
    total_turns: 0,
    cooldown_until: null,
    last_error: null,
    configured_model: "claude-sonnet",
    configured_effort: null,
    reported_model: null,
    configurable: true,
    effort_options: [],
    is_running: false,
    active_command: null,
  });
  latestEventSource.emit("snapshot", { data: JSON.stringify(mixedAgentsSnap) });
  const orchOpts = elements["swarm-orchestrator-select"].children.map((o) => o.value);
  const verOpts = elements["swarm-verifier-select"].children.map((o) => o.value);
  const prefOpts = elements["swarm-inject-preferred"].children.map((o) => o.value);
  assert.strictEqual(orchOpts.includes("claude"), false, "Disabled agent must be excluded from #swarm-orchestrator-select");
  assert.strictEqual(verOpts.includes("claude"), false, "Disabled agent must be excluded from #swarm-verifier-select");
  assert.strictEqual(prefOpts.includes("claude"), false, "Disabled agent must be excluded from #swarm-inject-preferred");
  assert.strictEqual(elements["swarm-orchestrator-select"].value, "agy");

  const allDisabledSnap = JSON.parse(JSON.stringify(mixedAgentsSnap));
  for (const ag of allDisabledSnap.agents) {
    ag.enabled = false;
  }
  latestEventSource.emit("snapshot", { data: JSON.stringify(allDisabledSnap) });
  const emptyOrchChildren = elements["swarm-orchestrator-select"].children;
  assert.strictEqual(emptyOrchChildren.length, 1);
  assert.strictEqual(emptyOrchChildren[0].value, "");
  assert.strictEqual(emptyOrchChildren[0].disabled, true);
  assert.strictEqual(elements["swarm-orchestrator-select"].value, "");
  assert.strictEqual(elements["swarm-verifier-select"].value, "");

  // 10) Wave 8 Chibi SVGs, .swarm-node-verifier host+ticker+badges, and in-place _topoRefs identity
  currentSwarmState.run.status = "RUNNING";
  latestEventSource.emit("snapshot", { data: JSON.stringify(currentState) });
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  const allSvgs = collectByTag(elements["cyber-dojo-stage"], "svg").concat(
    collectByTag(elements["swarm-topology"], "svg")
  );
  let chibiSvgCount = 0;
  for (const svgEl of allSvgs) {
    if (svgEl.classList && svgEl.classList.contains("chibi-bot-svg")) {
      chibiSvgCount += 1;
      assert.strictEqual(svgEl.getAttribute("viewBox"), "0 0 180 140");
      assert.strictEqual(collectByTag(svgEl, "defs").length, 0);
    }
  }
  assert.strictEqual(chibiSvgCount >= 5, true, "Expected Chibi SVGs across council + orch + worker + verifier");

  const verNode = collectByClass(elements["swarm-topology"], "swarm-node-verifier")[0];
  assert.ok(verNode && collectByClass(verNode, "chibi-bot-svg").length === 1);
  assert.ok(collectByClass(verNode, "swarm-activity-ticker").length === 1);
  assert.strictEqual(verNode.getAttribute("data-bot-role"), "verifier");

  const initialWorkerSvg = collectByClass(elements["swarm-topology"], "swarm-worker-card").map(
    (c) => collectByClass(c, "chibi-bot-svg")[0]
  )[0];
  currentSwarmState.tasks[0].status = "VERIFYING";
  currentSwarmState.tasks[0].verifier_agent = "claude";
  currentSwarmState.run.cycle_count += 1;
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  const afterWorkerCard = collectByClass(elements["swarm-topology"], "swarm-worker-card")[0];
  const afterWorkerSvg = collectByClass(afterWorkerCard, "chibi-bot-svg")[0];
  assert.strictEqual(afterWorkerSvg, initialWorkerSvg, "SVG DOM must reconcile in place");
  assert.strictEqual(afterWorkerCard.getAttribute("data-bot-role"), "worker");
  assert.strictEqual(afterWorkerCard.getAttribute("data-bot-state"), "handoff");
  assert.strictEqual(afterWorkerCard.getAttribute("data-bot-active"), "false");
  assert.ok(afterWorkerCard.textContent.includes("Handed off"), "VERIFYING worker slot must show Handed off caption");
  assert.strictEqual(
    collectMatchingFromTrees('[data-bot-role="verifier"]').filter((n) => n.tagName !== "SVG").length,
    1,
    ".swarm-node-verifier must be the sole host with data-bot-role=verifier"
  );
  assert.ok(verNode.textContent.includes("claude"), "Verifier precedence chain must reflect primaryTask.verifier_agent");
  assert.strictEqual(verNode.getAttribute("data-bot-role"), "verifier");
  assert.strictEqual(verNode.getAttribute("data-bot-state"), "verifying");

  // Verifier live telemetry precedence & ownership checks
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "claude",
      role: "verifier",
      task_id: 1,
      kind: "status",
      text: "Running peer check",
      timestamp: "2026-12-16T00:01:00Z",
      activity: "retrying",
      detail: "Retrying verifier turn",
      replay: false,
    }),
  });
  assert.strictEqual(verNode.getAttribute("data-bot-state"), "fault");
  assert.ok(verNode.textContent.includes("Retrying verifier turn"));

  // Mismatched agent on task 1 verifier is rejected unconditionally
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "verifier",
      task_id: 1,
      kind: "status",
      text: "Wrong agent",
      timestamp: "2026-12-16T00:01:01Z",
      activity: "validating",
      detail: "Should be ignored",
      replay: false,
    }),
  });
  assert.ok(!verNode.textContent.includes("Should be ignored"));

  // 11) Wave 8 delta stream coalescing, 512-char wrap, clear-stream reset
  const feedEl = elements["sse-stream-feed"];
  const beforeLen = feedEl.children.length;
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "hel", delta: true, timestamp: "12:00:00Z", replay: false }) });
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "lo\\n", delta: true, timestamp: "12:00:01Z", replay: false }) });
  assert.strictEqual(feedEl.children.length, beforeLen + 1);
  assert.ok(feedEl.children[feedEl.children.length - 1].textContent.includes("hello"));
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "x".repeat(600), delta: true, timestamp: "12:00:02Z", replay: false }) });
  assert.strictEqual(feedEl.children.length >= beforeLen + 3, true);
  elements["clear-stream-btn"].dispatchEvent("click");
  assert.strictEqual(feedEl.children.length, 0);
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "fresh", delta: true, timestamp: "12:00:03Z", replay: false }) });
  assert.strictEqual(feedEl.children.length, 1);

  // 12) Wave 8 resolveActiveStagePhase, "Attention" label & arc, and 409 dual-refresh
  const runningCritSnap = JSON.parse(JSON.stringify(currentState));
  runningCritSnap.room.phase = "COUNCIL";
  runningCritSnap.rounds.push({ round_no: 2, mode: "CRITIQUE", status: "RUNNING" });
  latestEventSource.emit("swarm", { data: JSON.stringify({ run: null, tasks: currentSwarmState.tasks, controls: currentSwarmState.controls, attempts: currentSwarmState.attempts, board_md: currentSwarmState.board_md }) });
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningCritSnap) });
  assert.ok(elements["stage-phase-banner"].textContent.includes("CRITIQUE"));
  assert.ok(elements["swarm-filter-redo"].textContent.startsWith("Attention"));
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  const redoLbl = collectByClass(elements["swarm-topology"], "swarm-redo-label")[0];
  assert.ok(redoLbl.textContent.includes("RE-DO / ATTENTION") && redoLbl.textContent.includes("stalled:"));

  fetchCalls.length = 0;
  return409ForCancel = true;
  elements["swarm-cancel-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  return409ForCancel = false;
  assert.ok(fetchCalls.some((c) => c.url === "/api/state" && c.method === "GET"), "409 must trigger fetchState()");
  assert.ok(fetchCalls.some((c) => c.url === "/api/swarm" && c.method === "GET"), "409 must trigger fetchSwarmState()");

  // 13) setActionsDisabled syncs Swarm availability immediately on start and finally() on non-409/network failure
  const unlockedSwarm = JSON.parse(JSON.stringify(currentSwarmState));
  unlockedSwarm.run.status = "COMPLETED";
  latestEventSource.emit("snapshot", { data: JSON.stringify(currentState) });
  latestEventSource.emit("swarm", { data: JSON.stringify(unlockedSwarm) });
  assert.strictEqual(elements["swarm-start-btn"].disabled, false);
  assert.strictEqual(elements["swarm-config-btn"].disabled, false);
  assert.strictEqual(elements["swarm-clean-btn"].disabled, false);

  let resolveCleanHttp500 = null;
  pendingCleanPromise = () => new Promise((resolve) => {
    resolveCleanHttp500 = resolve;
  });
  elements["clean-form"].dispatchEvent("submit");
  assert.strictEqual(elements["swarm-start-btn"].disabled, true, "postAction start must lock swarm-start-btn immediately");
  assert.strictEqual(elements["swarm-start-btn"].title, "Action in progress");
  assert.strictEqual(elements["swarm-config-btn"].disabled, true);
  assert.strictEqual(elements["swarm-clean-btn"].disabled, true);

  // Mid-flight SSE update keeps mutating swarm controls locked while actionInFlight is true
  latestEventSource.emit("snapshot", { data: JSON.stringify(currentState) });
  assert.strictEqual(elements["swarm-start-btn"].disabled, true);
  assert.strictEqual(elements["swarm-start-btn"].title, "Action in progress");

  // Non-409 HTTP 500 skips fetchState/fetchSwarmState; finally() must unlock swarm buttons without another SSE tick
  resolveCleanHttp500({
    ok: false,
    status: 500,
    json: async () => ({ error: "Clean failed" }),
  });
  await new Promise((r) => setTimeout(r, 15));
  pendingCleanPromise = null;
  assert.strictEqual(elements["swarm-start-btn"].disabled, false, "finally() must unlock swarm-start-btn after 500");
  assert.strictEqual(elements["swarm-config-btn"].disabled, false, "finally() must unlock swarm-config-btn after 500");
  assert.strictEqual(elements["swarm-clean-btn"].disabled, false, "finally() must unlock swarm-clean-btn after 500");

  // Network rejection after mid-flight SSE must also unlock via finally()
  let rejectCleanNet = null;
  pendingCleanPromise = () => new Promise((_, reject) => {
    rejectCleanNet = reject;
  });
  elements["clean-form"].dispatchEvent("submit");
  assert.strictEqual(elements["swarm-start-btn"].disabled, true);
  latestEventSource.emit("swarm", { data: JSON.stringify(unlockedSwarm) });
  assert.strictEqual(elements["swarm-start-btn"].disabled, true);
  rejectCleanNet(new Error("Network down"));
  await new Promise((r) => setTimeout(r, 15));
  pendingCleanPromise = null;
  assert.strictEqual(elements["swarm-start-btn"].disabled, false, "finally() must unlock swarm-start-btn after network error");
  assert.strictEqual(elements["swarm-config-btn"].disabled, false);
  assert.strictEqual(elements["swarm-clean-btn"].disabled, false);

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def test_app_js_task4_topbar_swarm_config_and_health_recovery() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "stage-phase-banner",
  "stage-mode-toggle-btn",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "check-health-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "critique-fresh",
  "critique-allow-partial",
  "retry-form",
  "retry-force",
  "bakeoff-form",
  "bakeoff-spec",
  "bakeoff-allow-dirty",
  "clean-form",
  "clean-all",
  "lock-form",
  "lock-title",
  "lock-body",
  "lock-supersedes",
  "swarm-form",
  "swarm-goal",
  "swarm-review-plan",
  "swarm-orchestrator-select",
  "swarm-verifier-select",
  "swarm-max-workers",
  "swarm-per-cli-cap",
  "swarm-test-parallel",
  "swarm-concurrency-hint",
  "swarm-controls-bar",
  "swarm-run-meta",
  "swarm-cockpit",
  "swarm-topology",
  "swarm-queue-rail",
  "swarm-tasks-list",
  "swarm-promote-merge",
  "swarm-promote-partial",
  "swarm-attempts-list",
  "swarm-board-pre",
  "swarm-tier1-badge",
  "swarm-inject-form",
  "swarm-inject-title",
  "swarm-inject-desc",
  "swarm-inject-paths",
  "swarm-inject-deps",
  "swarm-inject-preferred",
  "swarm-edit-form",
  "swarm-edit-task-id",
  "swarm-edit-title",
  "swarm-edit-desc",
  "swarm-edit-paths",
  "swarm-edit-priority",
  "swarm-override-form",
  "swarm-override-task-id",
  "swarm-override-status",
  "swarm-override-reason",
  "swarm-override-approve",
]) {
  const tag = id.endsWith("-select") || id === "swarm-inject-preferred" || id === "swarm-override-status"
    ? "select"
    : id === "swarm-max-workers" || id === "swarm-per-cli-cap" || id === "swarm-test-parallel"
      ? "input"
      : id === "swarm-concurrency-hint"
        ? "span"
        : id.endsWith("-form")
          ? "form"
          : id.endsWith("-btn")
            ? "button"
            : "div";
  elements[id] = makeElement(tag);
  elements[id].id = id;
}

elements["swarm-max-workers"].type = "number";
elements["swarm-max-workers"].value = "3";
elements["swarm-per-cli-cap"].type = "number";
elements["swarm-per-cli-cap"].value = "1";
elements["swarm-test-parallel"].type = "checkbox";
elements["swarm-concurrency-hint"].className = "meta-text swarm-concurrency-hint hidden";
elements["room-phase"].textContent = "INIT_SENTINEL";
elements["room-round"].textContent = "9";
elements["action-feedback"].className = "feedback-banner hidden";
elements["stage-phase-banner"].className = "stage-phase-banner phase-init";
elements["swarm-cockpit"].className = "swarm-cockpit hidden";
elements["swarm-controls-bar"].className = "swarm-controls-bar hidden";

for (const [btnId, actionName] of [
  ["swarm-start-btn", "start"],
  ["swarm-config-btn", "config"],
  ["swarm-pause-btn", "pause"],
  ["swarm-pause-now-btn", "pause_immediate"],
  ["swarm-resume-btn", "resume"],
  ["swarm-cancel-btn", "cancel"],
  ["swarm-inject-open-btn", "inject"],
  ["swarm-promote-btn", "promote"],
  ["swarm-clean-btn", "clean"],
]) {
  const btn = makeElement("button");
  btn.id = btnId;
  btn.setAttribute("data-swarm-action", actionName);
  elements[btnId] = btn;
}

const tabElements = makeStudioTabsAndPanels(elements);

function collectMatchingFromTrees(selector) {
  const visited = new Set();
  const matches = [];
  function walk(node) {
    if (!node || visited.has(node)) return;
    visited.add(node);
    if (_nodeMatchesSelector(node, selector)) {
      matches.push(node);
    }
    for (const ch of node.childNodes || []) {
      walk(ch);
    }
  }
  for (const key of Object.keys(elements)) {
    walk(elements[key]);
  }
  return matches;
}

const bodyEl = makeElement("body");
const docListeners = {};
const document = {
  body: bodyEl,
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') return tabElements;
    if (selector === "button[data-action]") return [];
    return collectMatchingFromTrees(selector);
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
  room: { name: "dojo", phase: "LOCKED", status: "IDLE", current_round: 2, decisions_rev: 1 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "ERROR",
      turns: 1,
      total_turns: 2,
      cooldown_until: null,
      last_error: "Timed out",
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "RATE_LIMITED",
      turns: 1,
      total_turns: 1,
      cooldown_until: "2026-12-30T00:00:00Z",
      last_error: "429 rate limited",
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "claude",
      adapter: "claude",
      enabled: true,
      status: "READY",
      turns: 0,
      total_turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: "sonnet",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "disabled_bot",
      adapter: "claude",
      enabled: false,
      status: "ERROR",
      turns: 0,
      total_turns: 0,
      cooldown_until: null,
      last_error: "Disabled error",
      configured_model: null,
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

let currentSwarmConfig = {
  orchestrator_agent: "codex",
  verifier_agent: "claude",
  max_concurrent_per_cli: 2,
  max_total_workers: 4,
  test_parallel: true,
};
let holdStateResolve = null;
let holdHealthAllResolve = null;
let holdHealthSingleResolve = null;
let nextHealthSingleResult = {
  checked_at: "2026-12-18T00:00:00Z",
  reset_count: 1,
  agents: { agy: { agent_name: "agy", enabled: true, ok: true, reset: true, detail: "" } },
};
const fetchCalls = [];

const fetch = (url, opts = {}) => {
  const method = (opts && opts.method) || "GET";
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  fetchCalls.push({ url, method, body });

  if (url === "/api/state") {
    if (holdStateResolve) {
      return new Promise((resolve) => {
        const resolver = holdStateResolve;
        holdStateResolve = null;
        resolver(() => resolve({
          ok: true,
          status: 200,
          json: async () => JSON.parse(JSON.stringify(currentState)),
        }));
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/config") {
    if (method === "GET") {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => JSON.parse(JSON.stringify(currentSwarmConfig)),
      });
    }
    currentSwarmConfig = {
      orchestrator_agent: body.orchestrator_agent || currentSwarmConfig.orchestrator_agent,
      verifier_agent: body.verifier_agent || currentSwarmConfig.verifier_agent,
      max_concurrent_per_cli: body.max_concurrent_per_cli ?? currentSwarmConfig.max_concurrent_per_cli,
      max_total_workers: body.max_total_workers ?? currentSwarmConfig.max_total_workers,
      test_parallel: body.test_parallel !== undefined ? Boolean(body.test_parallel) : currentSwarmConfig.test_parallel,
    };
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentSwarmConfig)),
    });
  }
  if (url === "/api/swarm/start") {
    return Promise.resolve({
      ok: true,
      status: 202,
      json: async () => ({ run_id: "sw-9", status: "RUNNING" }),
    });
  }
  if (url === "/api/agents/health-check" && method === "POST") {
    return new Promise((resolve) => {
      holdHealthAllResolve = resolve;
    });
  }
  if (url === "/api/agents/agy/health-check" && method === "POST") {
    return new Promise((resolve) => {
      holdHealthSingleResolve = resolve;
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + method + " " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Number,
  Boolean,
  Array,
  Object,
  Promise,
  encodeURIComponent,
  decodeURIComponent,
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

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

(async () => {
  let releaseInitialState = null;
  holdStateResolve = (fn) => {
    releaseInitialState = fn;
  };

  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 15));

  // 1) fetchSwarmConfig({ silent: true }) resolved before /api/state: feedback stays hidden
  assert.strictEqual(elements["action-feedback"].classList.contains("hidden"), true);
  assert.strictEqual(elements["swarm-max-workers"].value, "4");
  assert.strictEqual(elements["swarm-per-cli-cap"].value, "2");
  assert.strictEqual(elements["swarm-test-parallel"].checked, true);

  // 2) Early "swarm" SSE before first snapshot: renderRoomState(null, runningSwarm) must not throw or clobber room fields
  const earlySwarm = {
    run: { id: "sw-early", status: "RUNNING", orchestrator_agent: "codex", verifier_agent: "claude", max_total_workers: 4, cycle_count: 1, total_llm_turns: 0 },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(earlySwarm) });
  assert.strictEqual(elements["room-status"].textContent, "SWARM RUNNING");
  assert.strictEqual(elements["room-status"].classList.contains("status-live-swarm"), true);
  assert.strictEqual(elements["room-phase"].textContent, "INIT_SENTINEL");
  assert.strictEqual(elements["room-round"].textContent, "9");

  // Resolve initial /api/state -> role selects keep lastSwarmConfig ("codex"/"claude"), NOT names[0]/names[1]
  releaseInitialState();
  await new Promise((r) => setTimeout(r, 15));

  assert.strictEqual(elements["room-phase"].textContent, "LOCKED");
  assert.strictEqual(elements["room-status"].textContent, "SWARM RUNNING");
  assert.strictEqual(elements["room-status"].classList.contains("status-live-swarm"), true);
  assert.strictEqual(elements["swarm-orchestrator-select"].value, "codex");
  assert.strictEqual(elements["swarm-verifier-select"].value, "claude");
  assert.strictEqual(elements["swarm-config-btn"].disabled, true);
  assert.ok(elements["swarm-config-btn"].title.includes("Pause or finish swarm before saving config"));

  // PAUSING keeps SWARM PAUSING + .status-live-swarm; COMPLETED reverts to room.status (IDLE)
  earlySwarm.run.status = "PAUSING";
  latestEventSource.emit("swarm", { data: JSON.stringify(earlySwarm) });
  assert.strictEqual(elements["room-status"].textContent, "SWARM PAUSING");
  assert.strictEqual(elements["room-status"].classList.contains("status-live-swarm"), true);

  earlySwarm.run.status = "COMPLETED";
  latestEventSource.emit("swarm", { data: JSON.stringify(earlySwarm) });
  assert.strictEqual(elements["room-status"].textContent, "IDLE");
  assert.strictEqual(elements["room-status"].classList.contains("status-live-swarm"), false);
  assert.strictEqual(elements["swarm-config-btn"].disabled, false);

  // 3) Dirty preservation on refresh + strict /^\\d+$/ validation + concurrency hint + legacy pass-through
  elements["swarm-max-workers"].value = "6";
  elements["swarm-max-workers"].dispatchEvent("input");
  elements["swarm-per-cli-cap"].value = "1";
  elements["swarm-per-cli-cap"].dispatchEvent("input");
  assert.strictEqual(elements["swarm-concurrency-hint"].classList.contains("hidden"), false);
  assert.ok(elements["swarm-concurrency-hint"].textContent.includes("Max 3 concurrent worker LLM turns"));
  assert.ok(elements["swarm-concurrency-hint"].textContent.includes("3 CLIs x 1 per-CLI"));
  assert.ok(elements["swarm-concurrency-hint"].textContent.includes("6 pipelined slots"));

  elements["refresh-state-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(elements["swarm-max-workers"].value, "6", "Dirty input overwritten by refresh");

  // Reject invalid integers on #swarm-config-btn with zero POST
  fetchCalls.length = 0;
  for (const badVal of ["0", "7", "1.5", "3e0", ""]) {
    elements["swarm-max-workers"].value = badVal;
    elements["swarm-max-workers"].dispatchEvent("input");
    elements["swarm-config-btn"].dispatchEvent("click");
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(elements["action-feedback"].classList.contains("feedback-err"), true, "Expected err for " + JSON.stringify(badVal));
    assert.strictEqual(fetchCalls.some((c) => c.url === "/api/swarm/config" && c.method === "POST"), false);
  }

  // Reject invalid #swarm-max-workers on #swarm-form submit with zero POST
  elements["swarm-max-workers"].value = "1.5";
  elements["swarm-form"].dispatchEvent("submit");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-err"), true);
  assert.strictEqual(fetchCalls.some((c) => c.url === "/api/swarm/start"), false);

  // Reject invalid #swarm-per-cli-cap
  elements["swarm-max-workers"].value = "3";
  for (const badCap of ["0", "5", "1.5", "2e0"]) {
    elements["swarm-per-cli-cap"].value = badCap;
    elements["swarm-per-cli-cap"].dispatchEvent("input");
    elements["swarm-config-btn"].dispatchEvent("click");
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(elements["action-feedback"].classList.contains("feedback-err"), true);
    assert.strictEqual(fetchCalls.some((c) => c.url === "/api/swarm/config" && c.method === "POST"), false);
  }

  // Hint hides when workers <= enabledCount * perCliCap and within caps
  elements["swarm-per-cli-cap"].value = "1";
  elements["swarm-per-cli-cap"].dispatchEvent("input");
  assert.strictEqual(elements["swarm-concurrency-hint"].classList.contains("hidden"), true);

  // Legacy out-of-range pass-through: refresh loads legacy 10 / 8, user toggles test_parallel -> POST omits out-of-range bounds
  // Save valid config first to reset swarmConfigDirty, then load legacy 10 / 8 on refresh
  elements["swarm-config-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  currentSwarmConfig = {
    orchestrator_agent: "agy",
    verifier_agent: "codex",
    max_concurrent_per_cli: 8,
    max_total_workers: 10,
    test_parallel: false,
  };
  elements["refresh-state-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(elements["swarm-max-workers"].value, "10");
  assert.strictEqual(elements["swarm-per-cli-cap"].value, "8");
  assert.strictEqual(elements["swarm-concurrency-hint"].classList.contains("hidden"), false);
  assert.ok(elements["swarm-concurrency-hint"].textContent.includes("Legacy config exceeds 1..6 / 1..4 caps"));

  fetchCalls.length = 0;
  elements["swarm-test-parallel"].checked = true;
  elements["swarm-test-parallel"].dispatchEvent("change");
  elements["swarm-config-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 15));
  const legacySaveCall = fetchCalls.find((c) => c.url === "/api/swarm/config" && c.method === "POST");
  assert.ok(legacySaveCall, "Legacy pass-through save should succeed");
  assert.strictEqual(Object.prototype.hasOwnProperty.call(legacySaveCall.body, "max_total_workers"), false);
  assert.strictEqual(Object.prototype.hasOwnProperty.call(legacySaveCall.body, "max_concurrent_per_cli"), false);
  assert.strictEqual(legacySaveCall.body.test_parallel, true);

  // 4) #check-health-btn & .agent-reprobe-btn visibility, button order, mutual exclusion, and feedback
  const rows = elements["agent-list"].children;
  const agyLi = rows.find((r) => r.dataset.agent === "agy");
  const codexLi = rows.find((r) => r.dataset.agent === "codex");
  const claudeLi = rows.find((r) => r.dataset.agent === "claude");
  const disabledLi = rows.find((r) => r.dataset.agent === "disabled_bot");

  const agyButtons = collectByTag(agyLi, "button");
  assert.strictEqual(agyButtons[0].textContent, "Configure", "Configure button must stay at index 0");
  const agyReprobe = collectByClass(agyLi, "agent-reprobe-btn")[0];
  const codexReprobe = collectByClass(codexLi, "agent-reprobe-btn")[0];
  const claudeReprobe = collectByClass(claudeLi, "agent-reprobe-btn")[0];
  const disabledReprobe = collectByClass(disabledLi, "agent-reprobe-btn")[0];

  assert.strictEqual(agyReprobe.classList.contains("hidden"), false);
  assert.strictEqual(codexReprobe.classList.contains("hidden"), true, "Active cooldown_until must hide Re-probe");
  assert.strictEqual(claudeReprobe.classList.contains("hidden"), true, "READY without last_error must hide Re-probe");
  assert.strictEqual(disabledReprobe.classList.contains("hidden"), true, "Disabled agent must hide Re-probe");

  // Open agy editor to verify saveBtn mutual exclusion
  agyButtons[0].dispatchEvent("click");
  const agySaveBtn = collectByTag(agyLi, "button").find((b) => b.textContent === "Save");
  assert.ok(agySaveBtn);

  // Click #check-health-btn -> locks check-health-btn, reprobeBtn, saveBtn, swarm-config-btn, swarm-start-btn
  assert.strictEqual(elements["check-health-btn"].disabled, false);
  elements["check-health-btn"].dispatchEvent("click");
  assert.strictEqual(elements["check-health-btn"].disabled, true);
  assert.strictEqual(elements["check-health-btn"].textContent, "Checking...");
  assert.strictEqual(agyReprobe.disabled, true);
  assert.strictEqual(agySaveBtn.disabled, true);
  assert.strictEqual(elements["swarm-config-btn"].disabled, true);
  assert.strictEqual(elements["swarm-start-btn"].disabled, true);

  holdHealthAllResolve({
    ok: true,
    status: 200,
    json: async () => ({
      checked_at: "2026-12-18T00:00:00Z",
      reset_count: 1,
      agents: {
        agy: { agent_name: "agy", enabled: true, ok: true, reset: true, detail: "" },
        codex: { agent_name: "codex", enabled: true, ok: true, reset: false, detail: "" },
        claude: { agent_name: "claude", enabled: true, ok: true, reset: false, detail: "" },
        disabled_bot: { agent_name: "disabled_bot", enabled: false, ok: false, reset: false, detail: "Disabled in config.toml" },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(elements["check-health-btn"].disabled, false);
  assert.strictEqual(elements["check-health-btn"].textContent, "Check Health");
  assert.strictEqual(agyReprobe.disabled, false);
  assert.strictEqual(agySaveBtn.disabled, false);
  assert.strictEqual(elements["action-feedback"].textContent, "Health check ok: reset 1 agent(s) to READY.");
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-ok"), true);

  // Single-agent Re-probe failure -> feedback-err, keeps Re-probe visible
  agyReprobe.dispatchEvent("click");
  assert.strictEqual(agyReprobe.disabled, true);
  assert.strictEqual(agyReprobe.textContent, "Checking...");
  assert.strictEqual(elements["check-health-btn"].disabled, true);
  assert.strictEqual(agySaveBtn.disabled, true);
  assert.strictEqual(elements["swarm-config-btn"].disabled, true);

  holdHealthSingleResolve({
    ok: true,
    status: 200,
    json: async () => ({
      checked_at: "2026-12-18T00:00:00Z",
      reset_count: 0,
      agents: {
        agy: { agent_name: "agy", enabled: true, ok: false, reset: false, detail: "Auth expired" },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(agyReprobe.textContent, "Re-probe");
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-err"), true);
  assert.ok(elements["action-feedback"].textContent.includes("Health check failed for agy: Auth expired"));

  // Single-agent Re-probe success -> resets agy to READY and hides Re-probe after state refresh
  currentState.agents[0].status = "READY";
  currentState.agents[0].last_error = null;
  agyReprobe.dispatchEvent("click");
  holdHealthSingleResolve({
    ok: true,
    status: 200,
    json: async () => nextHealthSingleResult,
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(elements["action-feedback"].textContent, "Health check ok: reset agy to READY.");
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-ok"), true);
  assert.strictEqual(agyReprobe.classList.contains("hidden"), true);

  // Active lease disables #check-health-btn
  const leasedSnap = JSON.parse(JSON.stringify(currentState));
  leasedSnap.lease_active = true;
  latestEventSource.emit("snapshot", { data: JSON.stringify(leasedSnap) });
  assert.strictEqual(elements["check-health-btn"].disabled, true);

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def test_wave9_task5_role_chassis_and_css_contracts() -> None:
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    hidden_match = re.search(r"\.hidden\s*\{\s*display\s*:\s*none\s*;\s*\}", css)
    assert hidden_match is not None, "Missing .hidden { display: none; } rule"
    trailing_css = css[hidden_match.end() :]
    assert not re.search(r"\bdisplay\s*:", trailing_css), (
        "Found display: declaration after .hidden rule in styles.css"
    )
    leading_css = css[: hidden_match.start()]

    for selector in (
        ".chibi-orch-wing",
        ".chibi-orch-holo",
        ".chibi-orch-baton",
        ".chibi-monitor-visor",
        ".chibi-worker-brow",
        ".chibi-worker-pauldron",
        ".chibi-handoff-visor",
        ".chibi-verifier-hood",
        ".chibi-verifier-chevron",
        ".chibi-verifier-tablet",
        ".swarm-worker-card.is-handoff",
        ".swarm-worker-card.is-empty-slot",
        ".swarm-queue-badge",
        '[data-bot-state="monitoring"]',
        '[data-bot-state="handoff"]',
    ):
        assert selector in leading_css, f"Missing {selector} before .hidden in styles.css"

    for kf_name in (
        "rika-orch-hover",
        "rika-baton-wave",
        "rika-forge-bob",
        "rika-forge-swing",
        "rika-verify-sway",
        "rika-quill-sway",
    ):
        assert re.search(rf"@keyframes\s+{re.escape(kf_name)}\b", leading_css), (
            f"Missing @keyframes {kf_name} before .hidden in styles.css"
        )


def test_app_js_task5_fixed_slot_bay_monitoring_replay_and_choreography() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "stage-phase-banner",
  "stage-mode-toggle-btn",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "check-health-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "critique-fresh",
  "critique-allow-partial",
  "retry-form",
  "retry-force",
  "bakeoff-form",
  "bakeoff-spec",
  "bakeoff-allow-dirty",
  "clean-form",
  "clean-all",
  "lock-form",
  "lock-title",
  "lock-body",
  "lock-supersedes",
  "swarm-form",
  "swarm-goal",
  "swarm-review-plan",
  "swarm-orchestrator-select",
  "swarm-verifier-select",
  "swarm-max-workers",
  "swarm-per-cli-cap",
  "swarm-test-parallel",
  "swarm-concurrency-hint",
  "swarm-controls-bar",
  "swarm-run-meta",
  "swarm-cockpit",
  "swarm-topology",
  "swarm-queue-rail",
  "swarm-tasks-list",
  "swarm-promote-merge",
  "swarm-promote-partial",
  "swarm-attempts-list",
  "swarm-board-pre",
  "swarm-tier1-badge",
  "swarm-inject-form",
  "swarm-inject-title",
  "swarm-inject-desc",
  "swarm-inject-paths",
  "swarm-inject-deps",
  "swarm-inject-preferred",
  "swarm-edit-form",
  "swarm-edit-task-id",
  "swarm-edit-title",
  "swarm-edit-desc",
  "swarm-edit-paths",
  "swarm-edit-priority",
  "swarm-override-form",
  "swarm-override-task-id",
  "swarm-override-status",
  "swarm-override-reason",
  "swarm-override-approve",
]) {
  const tag = id.endsWith("-select") || id === "swarm-inject-preferred" || id === "swarm-override-status"
    ? "select"
    : id === "swarm-max-workers" || id === "swarm-per-cli-cap" || id === "swarm-test-parallel"
      ? "input"
      : id === "swarm-concurrency-hint"
        ? "span"
        : id.endsWith("-form")
          ? "form"
          : id.endsWith("-btn")
            ? "button"
            : "div";
  elements[id] = makeElement(tag);
  elements[id].id = id;
}

elements["swarm-max-workers"].type = "number";
elements["swarm-max-workers"].value = "3";
elements["swarm-per-cli-cap"].type = "number";
elements["swarm-per-cli-cap"].value = "1";
elements["swarm-test-parallel"].type = "checkbox";
elements["swarm-concurrency-hint"].className = "meta-text swarm-concurrency-hint hidden";
elements["action-feedback"].className = "feedback-banner hidden";
elements["stage-phase-banner"].className = "stage-phase-banner phase-init";
elements["swarm-cockpit"].className = "swarm-cockpit hidden";
elements["swarm-controls-bar"].className = "swarm-controls-bar hidden";

for (const [btnId, actionName] of [
  ["swarm-start-btn", "start"],
  ["swarm-config-btn", "config"],
  ["swarm-pause-btn", "pause"],
  ["swarm-pause-now-btn", "pause_immediate"],
  ["swarm-resume-btn", "resume"],
  ["swarm-cancel-btn", "cancel"],
  ["swarm-inject-open-btn", "inject"],
  ["swarm-promote-btn", "promote"],
  ["swarm-clean-btn", "clean"],
]) {
  const btn = makeElement("button");
  btn.id = btnId;
  btn.setAttribute("data-swarm-action", actionName);
  elements[btnId] = btn;
}

const tabElements = makeStudioTabsAndPanels(elements);

function collectMatchingFromTrees(selector) {
  const visited = new Set();
  const matches = [];
  function walk(node) {
    if (!node || visited.has(node)) return;
    visited.add(node);
    if (_nodeMatchesSelector(node, selector)) {
      matches.push(node);
    }
    for (const ch of node.childNodes || []) {
      walk(ch);
    }
  }
  for (const key of Object.keys(elements)) {
    walk(elements[key]);
  }
  return matches;
}

const bodyEl = makeElement("body");
const docListeners = {};
const document = {
  body: bodyEl,
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') return tabElements;
    if (selector === "button[data-action]") return [];
    return collectMatchingFromTrees(selector);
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
  room: { name: "dojo", phase: "LOCKED", status: "IDLE", current_round: 2, decisions_rev: 1 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: true,
  brief_md: "# Brief",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "READY",
      turns: 1,
      total_turns: 2,
      cooldown_until: null,
      last_error: null,
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: true,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "READY",
      turns: 1,
      total_turns: 1,
      cooldown_until: null,
      last_error: null,
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "claude",
      adapter: "claude",
      enabled: true,
      status: "READY",
      turns: 0,
      total_turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: "sonnet",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

let initialSwarmPayload = { run: null, tasks: [], controls: [], attempts: [], board_md: "" };

const fetch = (url) => {
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(initialSwarmPayload)),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/config") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  Date,
  JSON,
  String,
  Number,
  Boolean,
  Array,
  Object,
  Promise,
  encodeURIComponent,
  decodeURIComponent,
};

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

function collectByClass(root, cls) {
  const out = [];
  if (root.classList && root.classList.contains(cls)) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByClass(ch, cls));
  }
  return out;
}

function collectByTag(root, tag) {
  const out = [];
  if (root.tagName === tag.toUpperCase()) out.push(root);
  for (const ch of root.childNodes || []) {
    out.push(...collectByTag(ch, tag));
  }
  return out;
}

function findFirstByClass(root, cls) {
  return collectByClass(root, cls)[0] || null;
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 20));

  // 1) Distinct role chassis SVG classes retained alongside all 16 Wave 8 classes
  const councilSvgs = collectByClass(elements["cyber-dojo-stage"], "chibi-bot-svg");
  assert.strictEqual(councilSvgs.length, 3);
  for (const svg of councilSvgs) {
    assert.strictEqual(svg.getAttribute("viewBox"), "0 0 180 140");
    assert.strictEqual(collectByTag(svg, "defs").length, 0);
    for (const cls of [
      "chibi-body-group",
      "chibi-core",
      "chibi-think-ring",
      "chibi-verify-ring",
      "chibi-fume-1",
      "chibi-fume-2",
      "chibi-fume-3",
      "chibi-smoke-1",
      "chibi-smoke-2",
      "chibi-smoke-3",
      "chibi-spark",
      "chibi-role-council",
      "chibi-role-orchestrator",
      "chibi-role-worker",
      "chibi-role-verifier",
      "chibi-fault-visor",
      "chibi-orch-wing",
      "chibi-orch-holo",
      "chibi-orch-baton",
      "chibi-monitor-visor",
      "chibi-worker-brow",
      "chibi-worker-pauldron",
      "chibi-handoff-visor",
      "chibi-verifier-hood",
      "chibi-verifier-chevron",
      "chibi-verifier-tablet",
    ]) {
      assert.ok(findFirstByClass(svg, cls), "Missing SVG class ." + cls);
    }
  }

  // Council role-locked states & captions
  const agyCouncilCard = collectByClass(elements["cyber-dojo-stage"], "cyber-card").find((c) => c.dataset.agent === "agy");
  for (const [act, rawDetail, expectedState, expectedCaption] of [
    ["reading", "read_file", "thinking", "Reading repo"],
    ["thinking", "mcp_tool_call", "thinking", "Inspecting context"],
    ["testing", "command_execution", "verifying", "Checking repo"],
    ["thinking", "reasoning", "thinking", "Reasoning..."],
    ["validating", "Checks passed (exit 0)", "verifying", "Checks passed (exit 0)"],
  ]) {
    latestEventSource.emit("stream", {
      data: JSON.stringify({
        agent_name: "agy",
        kind: "tool",
        text: rawDetail,
        timestamp: "2026-12-18T00:00:01Z",
        activity: act,
        detail: rawDetail,
        replay: false,
      }),
    });
    assert.strictEqual(agyCouncilCard.getAttribute("data-bot-state"), expectedState);
    assert.strictEqual(findFirstByClass(agyCouncilCard, "stage-activity-ticker").textContent, expectedCaption);
  }

  // 2) Fixed Slot Bay: sanitized sessionStorage restoration, duplicate/bad entry rejection, empty-slot attributes, and SVG identity
  sessionStorage.setItem(
    "rika.swarmSlots.sw-bay",
    JSON.stringify({
      "1": 1,
      "2": 1,
      "99": 0,
      "bad": 2,
      "3": -1,
      "4": 9,
      "5": 1.5,
      "6": "0",
    })
  );

  const baySwarm = {
    run: {
      id: "sw-bay",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 3,
      cycle_count: 2,
      total_llm_turns: 4,
      integration_branch: "rika/swarm/sw-bay/integration",
    },
    tasks: [
      { id: 1, task_key: "t1", status: "RUNNING", assigned_agent: "agy", verifier_agent: null, allowed_paths: ["src/a.py"] },
      { id: 2, task_key: "t2", status: "RUNNING", assigned_agent: "codex", verifier_agent: null, allowed_paths: ["src/b.py"] },
      { id: 5, task_key: "t5", status: "QUEUED", assigned_agent: null, verifier_agent: null, allowed_paths: ["src/c.py"] },
    ],
    controls: [],
    attempts: [
      { id: 12, task_id: 1, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:02Z" },
      { id: 10, task_id: 2, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:01Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(baySwarm) });

  let slotCards = collectByClass(elements["swarm-topology"], "swarm-worker-card");
  assert.strictEqual(slotCards.length, 3, "Fixed Slot Bay must render max_total_workers=3 slots");
  // Task 1 restored to Slot 1 (index 1); duplicate Task 2 reassigned to lowest unoccupied Slot 0; Slot 2 is empty
  assert.strictEqual(slotCards[1].dataset.taskId, "1");
  assert.strictEqual(slotCards[1].getAttribute("data-task-id"), "1");
  assert.strictEqual(slotCards[0].dataset.taskId, "2");
  assert.strictEqual(slotCards[0].getAttribute("data-task-id"), "2");
  assert.strictEqual(slotCards[2].dataset.taskId, undefined);
  assert.strictEqual(slotCards[2].getAttribute("data-task-id"), null);
  assert.strictEqual(slotCards[2].classList.contains("is-empty-slot"), true);
  assert.ok(slotCards[2].textContent.includes("Waiting for queued task"));
  assert.ok(slotCards[2].textContent.includes("1 queued | 3 total"));

  // Worker role-locked states & captions
  for (const [act, rawDetail, expectedState, expectedCaption] of [
    ["thinking", "Reasoning...", "coding", "Analyzing task"],
    ["reading", "read_file", "coding", "Reading files"],
    ["coding", "edit_file", "coding", "Editing code"],
    ["coding", "mcp_tool_call", "coding", "Using tool"],
    ["coding", "Drafting output", "coding", "Writing changes"],
    ["thinking", "Turn started", "coding", "Starting task"],
    ["testing", "command_execution", "verifying", "Running checks"],
    ["coding", "   ", "coding", "coding"],
    ["retrying", "Retrying worker turn", "fault", "Retrying worker turn"],
  ]) {
    latestEventSource.emit("stream", {
      data: JSON.stringify({
        agent_name: "agy",
        role: "worker",
        task_id: 1,
        kind: "tool",
        text: rawDetail,
        timestamp: "2026-12-18T00:00:10Z",
        activity: act,
        detail: rawDetail,
        replay: false,
      }),
    });
    assert.strictEqual(slotCards[1].getAttribute("data-bot-role"), "worker");
    assert.strictEqual(slotCards[1].getAttribute("data-bot-state"), expectedState);
    assert.strictEqual(findFirstByClass(slotCards[1], "stage-activity-ticker").textContent, expectedCaption);
  }

  // Transition Task 1 RUNNING -> VERIFYING: same slot 1, same SVG node, handoff pose, empty slot stays IDLE despite stalled task while live
  const slot1SvgBefore = findFirstByClass(slotCards[1], "chibi-bot-svg");
  baySwarm.tasks[0].status = "VERIFYING";
  baySwarm.tasks[0].verifier_agent = "claude";
  baySwarm.tasks.push({ id: 6, task_key: "t6", status: "UNFINISHED", assigned_agent: "claude", verifier_agent: null, allowed_paths: ["src/d.py"] });
  latestEventSource.emit("swarm", { data: JSON.stringify(baySwarm) });

  slotCards = collectByClass(elements["swarm-topology"], "swarm-worker-card");
  assert.strictEqual(findFirstByClass(slotCards[1], "chibi-bot-svg"), slot1SvgBefore, "Slot SVG must reconcile in place");
  assert.strictEqual(slotCards[1].getAttribute("data-bot-role"), "worker");
  assert.strictEqual(slotCards[1].getAttribute("data-bot-state"), "handoff");
  assert.strictEqual(slotCards[1].getAttribute("data-bot-active"), "false");
  assert.strictEqual(slotCards[1].classList.contains("is-handoff"), true);
  assert.ok(slotCards[1].textContent.includes("Handed off \\u2192 claude"));
  assert.ok(!slotCards[1].textContent.includes("Turn completed"));
  assert.strictEqual(slotCards[2].getAttribute("data-bot-state"), "idle", "Empty slot must stay idle while run is live despite stalled task");

  // 3) Live Orchestrator monitoring via replay terminal settling (Cycle 0 thinking -> done)
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "step",
      timestamp: "2026-12-18T00:00:01Z",
      activity: "thinking",
      detail: "Planning cycle 0",
      replay: true,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "done",
      timestamp: "2026-12-18T00:00:02Z",
      activity: "done",
      detail: "Turn completed",
      replay: true,
    }),
  });
  const orchNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(orchNode.getAttribute("data-bot-role"), "orchestrator");
  assert.strictEqual(orchNode.getAttribute("data-bot-state"), "monitoring");
  assert.strictEqual(orchNode.getAttribute("data-bot-active"), "true");
  assert.ok(orchNode.textContent.includes("Monitoring cycle 2 (1 coding, 1 verifying)"));

  // PAUSING updates monitoring caption
  baySwarm.run.status = "PAUSING";
  latestEventSource.emit("swarm", { data: JSON.stringify(baySwarm) });
  assert.strictEqual(orchNode.getAttribute("data-bot-state"), "monitoring");
  assert.ok(orchNode.textContent.includes("Pausing after active batch..."));

  // PAUSED with stalledCount > 0 gates empty slot to FAULT
  baySwarm.run.status = "PAUSED";
  latestEventSource.emit("swarm", { data: JSON.stringify(baySwarm) });
  assert.strictEqual(slotCards[2].getAttribute("data-bot-state"), "fault");
  assert.ok(slotCards[2].textContent.includes("Run halted"));

  // All FINISHED + COMPLETED clears active slots, removes data-task-id, shows DONE
  for (const t of baySwarm.tasks) {
    t.status = "FINISHED";
  }
  baySwarm.run.status = "COMPLETED";
  latestEventSource.emit("swarm", { data: JSON.stringify(baySwarm) });
  for (const sc of collectByClass(elements["swarm-topology"], "swarm-worker-card")) {
    assert.strictEqual(sc.getAttribute("data-task-id"), null);
    assert.strictEqual(sc.dataset.taskId, undefined);
    assert.strictEqual(sc.getAttribute("data-bot-state"), "done");
    assert.ok(sc.textContent.includes("All tasks verified"));
  }

  // 4) Unassigned ordering by earliest open attempt + 200-line eviction monitoring + multi-verifying queue badge + failover fault preservation
  const orderSwarm = {
    run: {
      id: "sw-order",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 4,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-order/integration",
    },
    tasks: [
      { id: 10, task_key: "t10", status: "RUNNING", assigned_agent: "agy", verifier_agent: null, allowed_paths: ["src/x.py"] },
      { id: 11, task_key: "t11", status: "RUNNING", assigned_agent: "codex", verifier_agent: null, allowed_paths: ["src/y.py"] },
      { id: 21, task_key: "t21", status: "VERIFYING", assigned_agent: "agy", verifier_agent: "codex", allowed_paths: ["src/v1.py"] },
      { id: 22, task_key: "t22", status: "VERIFYING", assigned_agent: "codex", verifier_agent: "claude", allowed_paths: ["src/v2.py"] },
    ],
    controls: [],
    attempts: [
      { id: 20, task_id: 10, outcome: "OK", finished_at: "2026-12-18T00:00:01Z", started_at: "2026-12-18T00:00:00Z" },
      { id: 21, task_id: 10, outcome: "REDO", finished_at: null, started_at: "2026-12-18T00:00:00Z" },
      { id: 30, task_id: 10, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:05Z" },
      { id: 25, task_id: 11, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:02Z" },
      { id: 41, task_id: 21, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:04Z" },
      { id: 40, task_id: 22, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:03Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(orderSwarm) });

  const orderSlots = collectByClass(elements["swarm-topology"], "swarm-worker-card");
  assert.strictEqual(orderSlots.length, 4);
  // Ordered by earliest open attempt (!finished_at && outcome === RUNNING): 11 (02Z), 22 (03Z), 21 (04Z), 10 (05Z)
  assert.strictEqual(orderSlots[0].dataset.taskId, "11");
  assert.strictEqual(orderSlots[1].dataset.taskId, "22");
  assert.strictEqual(orderSlots[2].dataset.taskId, "21");
  assert.strictEqual(orderSlots[3].dataset.taskId, "10");

  // No orchestrator telemetry emitted (simulates >200-line SSE eviction -> orchRec == null): must show monitoring!
  const orchOrderNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(orchOrderNode.getAttribute("data-bot-state"), "monitoring");
  assert.ok(orchOrderNode.textContent.includes("Monitoring cycle 1 (2 coding, 2 verifying)"));

  // Orchestrator role-locked pose + captions + fault preservation until non-fault active event
  for (const [act, rawDetail, expectedCap] of [
    ["reading", "read_file", "Inspecting repo"],
    ["validating", "mcp_tool_call", "Inspecting repo"],
    ["thinking", "Reasoning...", "Planning cycle"],
    ["coding", "Drafting output", "Drafting task DAG"],
    ["thinking", "Processing prompt", "Starting planner"],
  ]) {
    latestEventSource.emit("stream", {
      data: JSON.stringify({
        agent_name: "agy",
        role: "orchestrator",
        task_id: 0,
        kind: "status",
        text: rawDetail,
        timestamp: "2026-12-18T00:01:00Z",
        activity: act,
        detail: rawDetail,
        replay: false,
      }),
    });
    assert.strictEqual(orchOrderNode.getAttribute("data-bot-state"), "thinking");
    assert.strictEqual(findFirstByClass(orchOrderNode, "swarm-activity-ticker").textContent, expectedCap);
  }
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "Planner crashed",
      timestamp: "2026-12-18T00:01:01Z",
      activity: "error",
      detail: "Planner timed out",
      replay: false,
    }),
  });
  assert.strictEqual(orchOrderNode.getAttribute("data-bot-state"), "fault");
  assert.ok(orchOrderNode.textContent.includes("Planner timed out"));
  latestEventSource.emit("swarm", { data: JSON.stringify(orderSwarm) });
  assert.strictEqual(orchOrderNode.getAttribute("data-bot-state"), "fault", "Orchestrator fault must persist across snapshots");
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "Recovered",
      timestamp: "2026-12-18T00:01:02Z",
      activity: "thinking",
      detail: "Planning cycle 2",
      replay: false,
    }),
  });
  assert.strictEqual(orchOrderNode.getAttribute("data-bot-state"), "thinking");

  // Verifier primary selection by earliest open attempt (#22) + queue badge, then live telemetry preemption (#21), then failover fault preservation
  const verOrderNode = findFirstByClass(elements["swarm-topology"], "swarm-node-verifier");
  const verQueueBadge = findFirstByClass(verOrderNode, "swarm-queue-badge");
  assert.ok(verQueueBadge, "Missing .swarm-queue-badge");
  assert.strictEqual(verQueueBadge.classList.contains("hidden"), false);
  assert.strictEqual(verQueueBadge.textContent, "#22 active (+1 queued)");
  assert.ok(verOrderNode.textContent.includes("claude"));

  // Emit live verifier telemetry for #21 (codex) -> #21 becomes primary, role-locked verifying + human-readable captions
  for (const [act, rawDetail, expectedCap] of [
    ["thinking", "Reasoning...", "Reviewing diff"],
    ["reading", "read_file", "Inspecting diff"],
    ["coding", "mcp_tool_call", "Inspecting diff"],
    ["testing", "run_command", "Checking diff"],
    ["validating", "Drafting output", "Writing verdict"],
    ["validating", "Session initialized", "Starting verification"],
  ]) {
    latestEventSource.emit("stream", {
      data: JSON.stringify({
        agent_name: "codex",
        role: "verifier",
        task_id: 21,
        kind: "tool",
        text: rawDetail,
        timestamp: "2026-12-18T00:02:00Z",
        activity: act,
        detail: rawDetail,
        replay: false,
      }),
    });
    assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "verifying");
    assert.strictEqual(findFirstByClass(verOrderNode, "swarm-activity-ticker").textContent, expectedCap);
  }
  assert.strictEqual(verQueueBadge.textContent, "#21 active (+1 queued)");

  // Verifier fault preservation across failover peer reset (codex errors -> verifier_agent resets to null -> claude succeeds and evicts codex fault)
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "verifier",
      task_id: 21,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T00:02:01Z",
      activity: "error",
      detail: "Codex verifier error",
      replay: false,
    }),
  });
  assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "fault");
  assert.ok(verOrderNode.textContent.includes("Codex verifier error"));

  orderSwarm.tasks[2].verifier_agent = null;
  latestEventSource.emit("swarm", { data: JSON.stringify(orderSwarm) });
  assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "fault", "Verifier fault must survive verifier_agent=null gap");
  assert.ok(verOrderNode.textContent.includes("Codex verifier error"));

  orderSwarm.tasks[2].verifier_agent = "claude";
  latestEventSource.emit("swarm", { data: JSON.stringify(orderSwarm) });
  assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "fault", "Verifier fault must survive peer swap until new peer emits active event");

  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "claude",
      role: "verifier",
      task_id: 21,
      kind: "tool",
      text: "mcp_tool_call",
      timestamp: "2026-12-18T00:02:02Z",
      activity: "validating",
      detail: "mcp_tool_call",
      replay: false,
    }),
  });
  assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "verifying");
  assert.strictEqual(findFirstByClass(verOrderNode, "swarm-activity-ticker").textContent, "Inspecting diff");

  // Subsequent snapshot must NOT resurrect evicted codex fault
  latestEventSource.emit("swarm", { data: JSON.stringify(orderSwarm) });
  assert.strictEqual(verOrderNode.getAttribute("data-bot-state"), "verifying");
  assert.ok(!verOrderNode.textContent.includes("Codex verifier error"));

  // 5) Terminal FAILED / INTERRUPTED / PAUSED reconciliation clears non-fault stale details while preserving genuine faults
  // 5a) Cycle 0 orchestrator settled normally ("Turn completed", settledReason: "done"), then run transitions to FAILED
  const failStaleSwarm = {
    run: {
      id: "sw-fail-stale",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 0,
      total_llm_turns: 1,
      integration_branch: "rika/swarm/sw-fail-stale/integration",
    },
    tasks: [
      { id: 30, task_key: "t30", status: "RUNNING", assigned_agent: "agy", verifier_agent: null, allowed_paths: ["src/a.py"] },
    ],
    controls: [],
    attempts: [
      { id: 50, task_id: 30, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:00:01Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(failStaleSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "step",
      timestamp: "2026-12-18T00:03:00Z",
      activity: "thinking",
      detail: "Planning cycle 0",
      replay: false,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "done",
      timestamp: "2026-12-18T00:03:01Z",
      activity: "done",
      detail: "Turn completed",
      replay: false,
    }),
  });
  const orchFailStaleNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(orchFailStaleNode.getAttribute("data-bot-state"), "monitoring");
  assert.ok(orchFailStaleNode.textContent.includes("Monitoring cycle 0 (1 coding, 0 verifying)"));

  failStaleSwarm.run.status = "FAILED";
  failStaleSwarm.tasks[0].status = "UNFINISHED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failStaleSwarm) });
  assert.strictEqual(orchFailStaleNode.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(findFirstByClass(orchFailStaleNode, "swarm-activity-ticker").textContent, "Status: FAILED");
  assert.ok(!orchFailStaleNode.textContent.includes("Turn completed"), "Must not display stale 'Turn completed' on FAILED run");

  // 5b) Mid-planning orchestrator ("Planning cycle 1", settledReason: null) transitions to INTERRUPTED
  const failMidSwarm = {
    run: {
      id: "sw-fail-mid",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 1,
      integration_branch: "rika/swarm/sw-fail-mid/integration",
    },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(failMidSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "step",
      timestamp: "2026-12-18T00:04:00Z",
      activity: "thinking",
      detail: "Planning cycle 1",
      replay: false,
    }),
  });
  failMidSwarm.run.status = "INTERRUPTED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failMidSwarm) });
  const orchFailMidNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(orchFailMidNode.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(findFirstByClass(orchFailMidNode, "swarm-activity-ticker").textContent, "Status: INTERRUPTED");
  assert.ok(!orchFailMidNode.textContent.includes("Planning cycle 1"), "Must not display stale 'Planning cycle 1' on INTERRUPTED run");

  // 5c) Orchestrator that genuinely failed with settledReason: "fault" preserves and displays its error detail
  const failGenuineSwarm = {
    run: {
      id: "sw-fail-genuine",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 1,
      integration_branch: "rika/swarm/sw-fail-genuine/integration",
    },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(failGenuineSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T00:05:00Z",
      activity: "error",
      detail: "Planner crashed: API 503",
      replay: false,
    }),
  });
  failGenuineSwarm.run.status = "FAILED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failGenuineSwarm) });
  const orchGenuineNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(orchGenuineNode.getAttribute("data-bot-state"), "fault");
  assert.strictEqual(findFirstByClass(orchGenuineNode, "swarm-activity-ticker").textContent, "Planner crashed: API 503");

  // 5d) Worker and verifier records coerced under !isLiveRun do not retain stale non-fault details
  const failWorkerVerSwarm = {
    run: {
      id: "sw-fail-wv",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-fail-wv/integration",
    },
    tasks: [
      { id: 40, task_key: "t40", status: "RUNNING", assigned_agent: "agy", verifier_agent: null, allowed_paths: ["src/a.py"] },
      { id: 41, task_key: "t41", status: "VERIFYING", assigned_agent: "codex", verifier_agent: "claude", allowed_paths: ["src/b.py"] },
    ],
    controls: [],
    attempts: [
      { id: 60, task_id: 40, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:06:00Z" },
      { id: 61, task_id: 41, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T00:06:01Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(failWorkerVerSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "worker",
      task_id: 40,
      kind: "status",
      text: "done",
      timestamp: "2026-12-18T00:06:02Z",
      activity: "done",
      detail: "Turn completed",
      replay: false,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "claude",
      role: "verifier",
      task_id: 41,
      kind: "tool",
      text: "read_file",
      timestamp: "2026-12-18T00:06:03Z",
      activity: "validating",
      detail: "Inspecting diff",
      replay: false,
    }),
  });
  failWorkerVerSwarm.run.status = "PAUSED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failWorkerVerSwarm) });
  const pausedWorkerCard = collectByClass(elements["swarm-topology"], "swarm-worker-card").find(
    (el) => el.dataset.taskId === "40"
  );
  const pausedVerNode = findFirstByClass(elements["swarm-topology"], "swarm-node-verifier");
  assert.ok(pausedWorkerCard);
  assert.strictEqual(pausedWorkerCard.getAttribute("data-bot-state"), "idle");
  assert.strictEqual(pausedWorkerCard.getAttribute("data-bot-active"), "false");
  assert.ok(!pausedWorkerCard.textContent.includes("Turn completed"), "Coerced worker slot must not leak stale 'Turn completed'");
  assert.ok(pausedVerNode && !pausedVerNode.textContent.includes("Inspecting diff"), "Coerced verifier must not leak stale 'Inspecting diff'");

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)


def test_wave10_task5_attempt_trail_css_and_hidden_order() -> None:
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    hidden_match = re.search(r"\.hidden\s*\{\s*display\s*:\s*none\s*;\s*\}", css)
    assert hidden_match is not None, "Missing .hidden { display: none; } rule"
    leading_css = css[: hidden_match.start()]
    trailing_css = css[hidden_match.end() :].strip()
    assert trailing_css == "", ".hidden { display: none; } must be the very last rule in styles.css"
    for cls in (".swarm-attempt-trail", ".swarm-attempt-pills", ".swarm-attempt-error"):
        assert cls in leading_css, f"Missing {cls} above .hidden in styles.css"


def test_app_js_wave10_task5_attempt_trails_xss_and_wave9_polish() -> None:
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
  "motion-toggle-btn",
  "model-cache-badge",
  "stage-phase-banner",
  "stage-mode-toggle-btn",
  "cyber-dojo-stage",
  "sse-console-details",
  "inspector-title",
  "inspector-output",
  "detect-models-btn",
  "check-health-btn",
  "refresh-state-btn",
  "toggle-decisions-view-btn",
  "clear-stream-btn",
  "inspector-clear-btn",
  "council-form",
  "council-task",
  "council-allow-partial",
  "critique-form",
  "critique-fresh",
  "critique-allow-partial",
  "retry-form",
  "retry-force",
  "bakeoff-form",
  "bakeoff-spec",
  "bakeoff-allow-dirty",
  "clean-form",
  "clean-all",
  "lock-form",
  "lock-title",
  "lock-body",
  "lock-supersedes",
  "swarm-form",
  "swarm-goal",
  "swarm-review-plan",
  "swarm-orchestrator-select",
  "swarm-verifier-select",
  "swarm-max-workers",
  "swarm-per-cli-cap",
  "swarm-test-parallel",
  "swarm-concurrency-hint",
  "swarm-controls-bar",
  "swarm-run-meta",
  "swarm-cockpit",
  "swarm-topology",
  "swarm-queue-rail",
  "swarm-tasks-list",
  "swarm-promote-merge",
  "swarm-promote-partial",
  "swarm-attempts-list",
  "swarm-board-pre",
  "swarm-tier1-badge",
  "swarm-inject-form",
  "swarm-inject-title",
  "swarm-inject-desc",
  "swarm-inject-paths",
  "swarm-inject-deps",
  "swarm-inject-preferred",
  "swarm-edit-form",
  "swarm-edit-task-id",
  "swarm-edit-title",
  "swarm-edit-desc",
  "swarm-edit-paths",
  "swarm-edit-priority",
  "swarm-override-form",
  "swarm-override-task-id",
  "swarm-override-status",
  "swarm-override-reason",
  "swarm-override-approve",
]) {
  const tag = id.endsWith("-select") || id === "swarm-inject-preferred" || id === "swarm-override-status"
    ? "select"
    : id === "swarm-max-workers" || id === "swarm-per-cli-cap" || id === "swarm-test-parallel"
      ? "input"
      : id === "swarm-concurrency-hint"
        ? "span"
        : id.endsWith("-form")
          ? "form"
          : id.endsWith("-btn")
            ? "button"
            : "div";
  elements[id] = makeElement(tag);
  elements[id].id = id;
}

elements["swarm-max-workers"].type = "number";
elements["swarm-max-workers"].value = "3";
elements["swarm-per-cli-cap"].type = "number";
elements["swarm-per-cli-cap"].value = "1";
elements["swarm-test-parallel"].type = "checkbox";
elements["swarm-concurrency-hint"].className = "meta-text swarm-concurrency-hint hidden";
elements["action-feedback"].className = "feedback-banner hidden";
elements["stage-phase-banner"].className = "stage-phase-banner phase-init";
elements["swarm-cockpit"].className = "swarm-cockpit hidden";
elements["swarm-controls-bar"].className = "swarm-controls-bar hidden";

for (const [btnId, actionName] of [
  ["swarm-start-btn", "start"],
  ["swarm-config-btn", "config"],
  ["swarm-pause-btn", "pause"],
  ["swarm-pause-now-btn", "pause_immediate"],
  ["swarm-resume-btn", "resume"],
  ["swarm-cancel-btn", "cancel"],
  ["swarm-inject-open-btn", "inject"],
  ["swarm-promote-btn", "promote"],
  ["swarm-clean-btn", "clean"],
]) {
  const btn = makeElement("button");
  btn.id = btnId;
  btn.setAttribute("data-swarm-action", actionName);
  elements[btnId] = btn;
}

const tabElements = makeStudioTabsAndPanels(elements);

function collectMatchingFromTrees(selector) {
  const visited = new Set();
  const matches = [];
  function walk(node) {
    if (!node || visited.has(node)) return;
    visited.add(node);
    if (_nodeMatchesSelector(node, selector)) {
      matches.push(node);
    }
    for (const ch of node.childNodes || []) {
      walk(ch);
    }
  }
  for (const key of Object.keys(elements)) {
    walk(elements[key]);
  }
  return matches;
}

const bodyEl = makeElement("body");
const docListeners = {};
const document = {
  body: bodyEl,
  getElementById(id) {
    if (!elements[id]) elements[id] = makeElement();
    return elements[id];
  },
  createElement(tag) {
    return makeElement(tag);
  },
  createElementNS(ns, tag) {
    return makeElement(tag);
  },
  querySelectorAll(selector) {
    if (selector === '[role="tab"]') return tabElements;
    if (selector === "button[data-action]") return [];
    return collectMatchingFromTrees(selector);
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
  room: { name: "dojo", phase: "LOCKED", status: "IDLE", current_round: 2, decisions_rev: 1 },
  quorum: { min_quorum: 2, effective_quorum: 2 },
  lease_active: false,
  brief_md: "# Brief",
  decisions_md: "",
  decisions: [],
  agents: [
    {
      name: "agy",
      adapter: "agy",
      enabled: true,
      status: "ERROR",
      turns: 1,
      total_turns: 2,
      cooldown_until: null,
      last_error: "Previous failure",
      configured_model: "gemini-4-neon",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "codex",
      adapter: "codex",
      enabled: true,
      status: "ERROR",
      turns: 1,
      total_turns: 1,
      cooldown_until: null,
      last_error: "Codex failure",
      configured_model: "gpt-5.3-codex",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
    {
      name: "claude",
      adapter: "claude",
      enabled: true,
      status: "READY",
      turns: 0,
      total_turns: 0,
      cooldown_until: null,
      last_error: null,
      configured_model: "sonnet",
      configured_effort: null,
      reported_model: null,
      configurable: true,
      effort_options: [],
      is_running: false,
      active_command: null,
    },
  ],
  rounds: [],
  events: [],
  artifacts: [],
  worktrees: [],
};

const fetchCalls = [];
let swarmConfigOk = false;
let holdSaveResolve = null;
let nextBulkHealthResponse = null;

const fetch = (url, opts) => {
  fetchCalls.push({ url, method: (opts && opts.method) || "GET", body: opts && opts.body });
  if (url === "/api/state") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => JSON.parse(JSON.stringify(currentState)),
    });
  }
  if (url === "/api/swarm") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ run: null, tasks: [], controls: [], attempts: [], board_md: "" }),
    });
  }
  if (url === "/api/models/discover") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ cached: false, discovered_at: null, agents: null }),
    });
  }
  if (url === "/api/swarm/config" && (!opts || opts.method !== "POST")) {
    if (!swarmConfigOk) {
      return Promise.resolve({
        ok: false,
        status: 500,
        json: async () => ({ error: "Config unavailable" }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        orchestrator_agent: "agy",
        verifier_agent: "codex",
        max_concurrent_per_cli: 1,
        max_total_workers: 3,
        test_parallel: false,
      }),
    });
  }
  if (url === "/api/swarm/config" && opts && opts.method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
    });
  }
  if (url === "/api/agents/agy" && opts && opts.method === "POST") {
    return new Promise((resolve) => {
      holdSaveResolve = resolve;
    });
  }
  if (url === "/api/agents/health-check" && opts && opts.method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => nextBulkHealthResponse,
    });
  }
  if (url.endsWith("/health-check") && opts && opts.method === "POST") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ checked_at: "2026-12-18T00:00:00Z", reset_count: 0, agents: {} }),
    });
  }
  return Promise.reject(new Error("Unexpected fetch: " + url));
};

const sessionStorage = makeSessionStorageStub();

const context = {
  document,
  window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 },
  navigator: {},
  location: { origin: "http://127.0.0.1:8765", pathname: "/" },
  sessionStorage,
  EventSource: FakeEventSource,
  fetch,
  URLSearchParams,
  console,
  setTimeout,
  clearTimeout,
};
vm.createContext(context);
const appJsCode = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(appJsCode, context, { filename: "app.js" });

function findFirstByClass(root, cls) {
  let found = null;
  function walk(node) {
    if (!node || found) return;
    if (node.classList && node.classList.contains(cls)) {
      found = node;
      return;
    }
    for (const ch of node.childNodes || []) walk(ch);
  }
  walk(root);
  return found;
}

function collectByClass(root, cls) {
  const out = [];
  function walk(node) {
    if (!node) return;
    if (node.classList && node.classList.contains(cls)) out.push(node);
    for (const ch of node.childNodes || []) walk(ch);
  }
  walk(root);
  return out;
}

function collectByTag(root, tag) {
  const out = [];
  const want = String(tag).toUpperCase();
  function walk(node) {
    if (!node) return;
    if (String(node.tagName || "").toUpperCase() === want) out.push(node);
    for (const ch of node.childNodes || []) walk(ch);
  }
  walk(root);
  return out;
}

(async () => {
  for (const fn of docListeners["DOMContentLoaded"] || []) fn();
  await new Promise((r) => setTimeout(r, 20));

  // 1) Startup call ordering: fetchState before fetchSwarmConfig
  const stateIdx = fetchCalls.findIndex((c) => c.url === "/api/state");
  const cfgIdx = fetchCalls.findIndex((c) => c.url === "/api/swarm/config");
  assert.ok(stateIdx >= 0 && cfgIdx >= 0, "Expected both /api/state and /api/swarm/config startup fetches");
  assert.ok(stateIdx < cfgIdx, "fetchState must run before fetchSwarmConfig on startup");

  // 2) #swarm-config-btn empty validation fires when swarmConfigDirty=true even if lastSwarmConfig === null
  elements["swarm-max-workers"].value = "";
  elements["swarm-max-workers"].dispatchEvent("input");
  const postsBeforeCfg = fetchCalls.filter((c) => c.method === "POST").length;
  elements["swarm-config-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(
    fetchCalls.filter((c) => c.method === "POST").length,
    postsBeforeCfg,
    "Empty Max Workers must block POST even when lastSwarmConfig === null"
  );
  assert.strictEqual(elements["action-feedback"].textContent, "Max Workers must be an integer between 1 and 6.");

  elements["swarm-max-workers"].value = "3";
  elements["swarm-per-cli-cap"].value = "";
  elements["swarm-per-cli-cap"].dispatchEvent("input");
  elements["swarm-config-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(
    fetchCalls.filter((c) => c.method === "POST").length,
    postsBeforeCfg,
    "Empty Per-CLI Cap must block POST even when lastSwarmConfig === null"
  );
  assert.strictEqual(elements["action-feedback"].textContent, "Per-CLI Cap must be an integer between 1 and 4.");

  // Restore valid values
  elements["swarm-per-cli-cap"].value = "1";

  // 3) Bulk partial-failure and all-failure health toast formatting
  nextBulkHealthResponse = {
    checked_at: "2026-12-18T00:00:00Z",
    reset_count: 0,
    agents: {
      agy: { agent_name: "agy", enabled: true, ok: true, reset: false, detail: "" },
      claude: { agent_name: "claude", enabled: true, ok: true, reset: false, detail: "" },
      codex: { agent_name: "codex", enabled: true, ok: false, reset: false, detail: "Timeout" },
    },
  };
  elements["check-health-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(
    elements["action-feedback"].textContent,
    "Health check complete: 2 healthy, 1 failed (codex)."
  );
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-info"), true);

  nextBulkHealthResponse = {
    checked_at: "2026-12-18T00:00:00Z",
    reset_count: 0,
    agents: {
      agy: { agent_name: "agy", enabled: true, ok: false, reset: false, detail: "Fail 1" },
      codex: { agent_name: "codex", enabled: true, ok: false, reset: false, detail: "Fail 2" },
    },
  };
  elements["check-health-btn"].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(
    elements["action-feedback"].textContent,
    "Health check complete: 0 healthy, 2 failed (agy, codex)."
  );
  assert.strictEqual(elements["action-feedback"].classList.contains("feedback-err"), true);

  // 4) Task card attempt trail, XSS safety, pre-truncation dedup, error cap (latest 3), and #swarm-attempts-list error_detail
  const longPrefix = "E".repeat(218);
  const fullSameError = longPrefix + "   TAIL_ALPHA\\n  END";
  const fullSameFeedback = longPrefix + " TAIL_ALPHA END";
  const fullDiffError = longPrefix + "   TAIL_BRAVO_DIFFERENT";
  const fullDiffFeedback = longPrefix + "   TAIL_CHARLIE_OTHER";
  const xss1 = "Worker failed <script>alert(1)</script>";
  const xss2 = "Boom <img src=x onerror=alert(2)>   " + "X".repeat(230);
  const xssSkipped = "Tier1 skipped <img src=x onerror=alert(3)> " + "S".repeat(220);

  const trailSwarm = {
    run: {
      id: "sw-trails",
      status: "COMPLETED",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 3,
      cycle_count: 2,
      total_llm_turns: 4,
      integration_branch: "rika/swarm/sw-trails/integration",
    },
    tasks: [
      { id: 1, task_key: "t-ok", title: "Single OK", status: "FINISHED", allowed_paths: ["a.py"], last_feedback: "" },
      { id: 2, task_key: "t-run", title: "Single RUNNING", status: "RUNNING", allowed_paths: ["b.py"], last_feedback: "" },
      { id: 3, task_key: "t-retry", title: "Retried XSS", status: "FINISHED", allowed_paths: ["c.py"], last_feedback: "" },
      { id: 4, task_key: "t-cap", title: "Capped 4 Errors", status: "REDO", allowed_paths: ["d.py"], last_feedback: "" },
      { id: 5, task_key: "t-dedup-skip", title: "Dedup Same >220", status: "REDO", allowed_paths: ["e.py"], last_feedback: fullSameFeedback },
      { id: 6, task_key: "t-dedup-keep", title: "Dedup Diff >220", status: "REDO", allowed_paths: ["f.py"], last_feedback: fullDiffFeedback },
    ],
    controls: [],
    attempts: [
      { id: 10, task_id: 1, attempt_no: 1, worker_agent: "agy", verifier_agent: "codex", outcome: "OK", error_detail: null },
      { id: 11, task_id: 2, attempt_no: 1, worker_agent: "codex", verifier_agent: null, outcome: "RUNNING", error_detail: null },
      { id: 12, task_id: 3, attempt_no: 1, worker_agent: "agy", verifier_agent: "codex", outcome: "ERROR", error_detail: xss1, tier1_status: "SKIPPED" },
      { id: 13, task_id: 3, attempt_no: 2, worker_agent: "codex", verifier_agent: "claude", outcome: "OK", error_detail: null },
      { id: 14, task_id: 4, attempt_no: 1, worker_agent: "agy", verifier_agent: null, outcome: "ERROR", error_detail: "Old error one" },
      { id: 15, task_id: 4, attempt_no: 2, worker_agent: "codex", verifier_agent: null, outcome: "ERROR", error_detail: "Second error two" },
      { id: 16, task_id: 4, attempt_no: 3, worker_agent: "claude", verifier_agent: null, outcome: "TIMEOUT", error_detail: "Third error three" },
      { id: 17, task_id: 4, attempt_no: 4, worker_agent: "agy", verifier_agent: null, outcome: "ERROR", error_detail: xss2 },
      { id: 18, task_id: 4, attempt_no: 5, worker_agent: "codex", verifier_agent: "claude", outcome: "OK", error_detail: null },
      { id: 19, task_id: 5, attempt_no: 1, worker_agent: "agy", verifier_agent: null, outcome: "ERROR", error_detail: fullSameError },
      { id: 20, task_id: 6, attempt_no: 1, worker_agent: "codex", verifier_agent: null, outcome: "ERROR", error_detail: fullDiffError, tier1_status: "SKIPPED" },
      { id: 21, task_id: 6, attempt_no: 1, worker_agent: "claude", verifier_agent: null, outcome: "ERROR", error_detail: xssSkipped, tier1_status: "SKIPPED" },
    ],
    board_md: "",
  };
  // Adjust task 6 to have a single attempt for pre-truncation dedup check; move xssSkipped to task 7
  trailSwarm.tasks.push({ id: 7, task_key: "t-skip", title: "Skipped Tier1 XSS", status: "REDO", allowed_paths: ["g.py"], last_feedback: "" });
  trailSwarm.attempts[trailSwarm.attempts.length - 1].task_id = 7;

  latestEventSource.emit("swarm", { data: JSON.stringify(trailSwarm) });

  const taskRows = collectByClass(elements["swarm-tasks-list"], "swarm-task-card");
  const rowById = (id) => taskRows.find((r) => r.dataset.taskId === String(id));

  // Single OK and Single RUNNING keep .swarm-attempt-trail.hidden
  const okTrail = findFirstByClass(rowById(1), "swarm-attempt-trail");
  const runTrail = findFirstByClass(rowById(2), "swarm-attempt-trail");
  assert.ok(okTrail && okTrail.classList.contains("hidden"), "Single OK must keep .swarm-attempt-trail hidden");
  assert.ok(runTrail && runTrail.classList.contains("hidden"), "Single RUNNING must keep .swarm-attempt-trail hidden");

  // Retried task reveals .swarm-attempt-trail with badge-err / badge-ok and literal XSS text
  const retryRow = rowById(3);
  const retryTrail = findFirstByClass(retryRow, "swarm-attempt-trail");
  assert.ok(retryTrail && !retryTrail.classList.contains("hidden"));
  const retryPills = collectByClass(findFirstByClass(retryTrail, "swarm-attempt-pills"), "badge");
  assert.strictEqual(retryPills.length, 2);
  assert.strictEqual(retryPills[0].classList.contains("badge-err"), true);
  assert.strictEqual(retryPills[0].textContent, "#1 agy ERROR");
  assert.strictEqual(retryPills[1].classList.contains("badge-ok"), true);
  assert.strictEqual(retryPills[1].textContent, "#2 codex OK");
  const retryErrs = collectByClass(retryTrail, "swarm-attempt-error");
  assert.strictEqual(retryErrs.length, 1);
  assert.strictEqual(retryErrs[0].textContent, "#1 (agy): Worker failed <script>alert(1)</script>");
  assert.strictEqual(collectByTag(retryRow, "script").length, 0);
  assert.strictEqual(collectByTag(retryRow, "img").length, 0);

  // Capped to latest 3 chronological failed attempts + truncation <= 220 + XSS safe
  const capTrail = findFirstByClass(rowById(4), "swarm-attempt-trail");
  const capErrs = collectByClass(capTrail, "swarm-attempt-error");
  assert.strictEqual(capErrs.length, 3, "Must cap displayed errors to latest 3 failed attempts");
  assert.strictEqual(capErrs[0].textContent, "#2 (codex): Second error two");
  assert.strictEqual(capErrs[1].textContent, "#3 (claude): Third error three");
  assert.ok(capErrs[2].textContent.startsWith("#4 (agy): Boom <img src=x onerror=alert(2)> "));
  assert.ok(capErrs[2].textContent.endsWith("..."));
  const capMsg = capErrs[2].textContent.slice("#4 (agy): ".length);
  assert.ok(capMsg.length <= 220, "Error detail must be truncated to <= 220 chars");
  assert.strictEqual(collectByTag(capTrail, "img").length, 0);

  // Pre-truncation deduplication: identical >220 skips error line, differing >220 keeps error line
  const dedupSkipTrail = findFirstByClass(rowById(5), "swarm-attempt-trail");
  assert.strictEqual(collectByClass(dedupSkipTrail, "swarm-attempt-error").length, 0, "Matching full normalized >220 error_detail must be deduplicated");
  const dedupKeepTrail = findFirstByClass(rowById(6), "swarm-attempt-trail");
  const dedupKeepErrs = collectByClass(dedupKeepTrail, "swarm-attempt-error");
  assert.strictEqual(dedupKeepErrs.length, 1, "Error differing past char 220 must NOT be deduplicated");
  assert.ok(dedupKeepErrs[0].textContent.endsWith("..."));
  assert.ok(dedupKeepErrs[0].textContent.slice("#1 (codex): ".length).length <= 220);

  // #swarm-attempts-list renders .list-item-error for SKIPPED tier1 attempts safely via textContent
  const attList = elements["swarm-attempts-list"];
  const attErrs = collectByClass(attList, "list-item-error");
  assert.ok(attErrs.some((el) => el.textContent === "Worker failed <script>alert(1)</script>"));
  const skippedErrEl = attErrs.find((el) => el.textContent.startsWith("Tier1 skipped <img src=x onerror=alert(3)> "));
  assert.ok(skippedErrEl, "SKIPPED attempt must show error_detail in .list-item-error");
  assert.ok(skippedErrEl.textContent.length <= 220 && skippedErrEl.textContent.endsWith("..."));
  assert.strictEqual(collectByTag(attList, "script").length, 0);
  assert.strictEqual(collectByTag(attList, "img").length, 0);

  // Dedup must NOT suppress error line when taskAttempts.length > 1 even if error_detail equals task.last_feedback
  const dedupRetryCheck = JSON.parse(JSON.stringify(trailSwarm));
  dedupRetryCheck.tasks.push({ id: 8, task_key: "t-dedup-retry", title: "Retried Same Feedback", status: "REDO", allowed_paths: ["h.py"], last_feedback: "Repeated exact error" });
  dedupRetryCheck.attempts.push({ id: 22, task_id: 8, attempt_no: 1, worker_agent: "agy", verifier_agent: null, outcome: "ERROR", error_detail: "Repeated exact error" });
  dedupRetryCheck.attempts.push({ id: 23, task_id: 8, attempt_no: 2, worker_agent: "codex", verifier_agent: null, outcome: "RUNNING", error_detail: null });
  // (a) Single ERROR attempt with error_detail: null reveals .swarm-attempt-trail with badge-err pill
  dedupRetryCheck.tasks.push({ id: 9, task_key: "t-err-null", title: "Single ERROR Null Detail", status: "REDO", allowed_paths: ["i.py"], last_feedback: "" });
  dedupRetryCheck.attempts.push({ id: 24, task_id: 9, attempt_no: 1, worker_agent: "agy", verifier_agent: null, outcome: "ERROR", error_detail: null });
  // (b) Two OK/RUNNING-only attempts (even with stale non-empty error_detail) keep .swarm-attempt-trail hidden
  dedupRetryCheck.tasks.push({ id: 10, task_key: "t-ok-running-stale", title: "Two OK Running Stale Error", status: "RUNNING", allowed_paths: ["j.py"], last_feedback: "" });
  dedupRetryCheck.attempts.push({ id: 25, task_id: 10, attempt_no: 1, worker_agent: "agy", verifier_agent: "codex", outcome: "OK", error_detail: "Stale error on OK attempt" });
  dedupRetryCheck.attempts.push({ id: 26, task_id: 10, attempt_no: 2, worker_agent: "codex", verifier_agent: null, outcome: "RUNNING", error_detail: "Stale error on RUNNING attempt" });
  latestEventSource.emit("swarm", { data: JSON.stringify(dedupRetryCheck) });
  const dedupRetryRow = collectByClass(elements["swarm-tasks-list"], "swarm-task-card").find((r) => r.dataset.taskId === "8");
  const dedupRetryErrs = collectByClass(findFirstByClass(dedupRetryRow, "swarm-attempt-trail"), "swarm-attempt-error");
  assert.strictEqual(dedupRetryErrs.length, 1, "Dedup must apply only when taskAttempts.length === 1");
  assert.strictEqual(dedupRetryErrs[0].textContent, "#1 (agy): Repeated exact error");

  const errNullRow = collectByClass(elements["swarm-tasks-list"], "swarm-task-card").find((r) => r.dataset.taskId === "9");
  const errNullTrail = findFirstByClass(errNullRow, "swarm-attempt-trail");
  assert.ok(errNullTrail && !errNullTrail.classList.contains("hidden"), "Single ERROR with null error_detail must reveal .swarm-attempt-trail");
  const errNullPills = collectByClass(findFirstByClass(errNullTrail, "swarm-attempt-pills"), "badge");
  assert.strictEqual(errNullPills.length, 1);
  assert.strictEqual(errNullPills[0].classList.contains("badge-err"), true);
  assert.strictEqual(errNullPills[0].textContent, "#1 agy ERROR");
  assert.strictEqual(collectByClass(errNullTrail, "swarm-attempt-error").length, 0);

  const okRunStaleRow = collectByClass(elements["swarm-tasks-list"], "swarm-task-card").find((r) => r.dataset.taskId === "10");
  const okRunStaleTrail = findFirstByClass(okRunStaleRow, "swarm-attempt-trail");
  assert.ok(okRunStaleTrail && okRunStaleTrail.classList.contains("hidden"), "Strictly OK/RUNNING attempts must keep .swarm-attempt-trail hidden even with stale error_detail");

  // 5) Terminal FAILED & INTERRUPTED backup-orchestrator failover + primary tie-breaks
  const failoverFailed = {
    run: {
      id: "sw-fo-failed",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-fo-failed/integration",
    },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(failoverFailed) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "thinking",
      timestamp: "2026-12-18T01:00:00Z",
      activity: "thinking",
      detail: "Backup planner active",
      replay: false,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:00:01Z",
      activity: "error",
      detail: "Backup codex crashed: 503",
      replay: false,
    }),
  });
  failoverFailed.run.status = "FAILED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failoverFailed) });
  const foFailNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(findFirstByClass(foFailNode, "badge").textContent, "codex");
  assert.strictEqual(findFirstByClass(foFailNode, "swarm-activity-ticker").textContent, "Backup codex crashed: 503");

  // Also preserve backup fault on terminal INTERRUPTED when primary has no record
  failoverFailed.run.status = "INTERRUPTED";
  latestEventSource.emit("swarm", { data: JSON.stringify(failoverFailed) });
  assert.strictEqual(findFirstByClass(foFailNode, "badge").textContent, "codex");
  assert.strictEqual(findFirstByClass(foFailNode, "swarm-activity-ticker").textContent, "Backup codex crashed: 503");

  // Terminal INTERRUPTED (max_cycles) after earlier failover fault MUST NOT resurrect stale backup fault when baseOrchAgent has non-fault settled record
  const intrAfterFailover = {
    run: {
      id: "sw-intr-stale-fo",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 5,
      total_llm_turns: 8,
      integration_branch: "rika/swarm/sw-intr-stale-fo/integration",
    },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(intrAfterFailover) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "status",
      text: "done",
      timestamp: "2026-12-18T01:02:00Z",
      activity: "done",
      detail: "Cycle 5 complete",
      replay: true,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:01:00Z",
      activity: "error",
      detail: "Stale cycle 1 backup fault",
      replay: true,
    }),
  });
  intrAfterFailover.run.status = "INTERRUPTED";
  latestEventSource.emit("swarm", { data: JSON.stringify(intrAfterFailover) });
  const intrNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(findFirstByClass(intrNode, "badge").textContent, "agy");
  assert.strictEqual(findFirstByClass(intrNode, "swarm-activity-ticker").textContent, "Status: INTERRUPTED");
  assert.ok(!intrNode.textContent.includes("Stale cycle 1 backup fault"));

  // Primary-agent fault tie-break in findActiveOrchestratorTelemetryAgent()
  const tieOrchSwarm = {
    run: {
      id: "sw-tie-orch",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-tie-orch/integration",
    },
    tasks: [],
    controls: [],
    attempts: [],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(tieOrchSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:03:00Z",
      activity: "error",
      detail: "Backup codex fault",
      replay: true,
    }),
  });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "agy",
      role: "orchestrator",
      task_id: 0,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:03:01Z",
      activity: "error",
      detail: "Primary agy fault",
      replay: true,
    }),
  });
  tieOrchSwarm.run.status = "FAILED";
  latestEventSource.emit("swarm", { data: JSON.stringify(tieOrchSwarm) });
  const tieOrchNode = findFirstByClass(elements["swarm-topology"], "swarm-node-orchestrator");
  assert.strictEqual(findFirstByClass(tieOrchNode, "badge").textContent, "agy");
  assert.strictEqual(findFirstByClass(tieOrchNode, "swarm-activity-ticker").textContent, "Primary agy fault");

  // Primary-agent fault tie-break in findLiveVerifierEntry()
  const tieVerSwarm = {
    run: {
      id: "sw-tie-ver",
      status: "RUNNING",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-tie-ver/integration",
    },
    tasks: [
      { id: 80, task_key: "t80", status: "VERIFYING", assigned_agent: "agy", verifier_agent: "claude", allowed_paths: ["x.py"] },
    ],
    controls: [],
    attempts: [
      { id: 90, task_id: 80, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T01:04:00Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(tieVerSwarm) });
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "claude",
      role: "verifier",
      task_id: 80,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:04:01Z",
      activity: "error",
      detail: "Old peer claude fault",
      replay: true,
    }),
  });
  const tieVerNode = findFirstByClass(elements["swarm-topology"], "swarm-node-verifier");
  assert.strictEqual(findFirstByClass(tieVerNode, "badge").textContent, "claude");
  assert.strictEqual(findFirstByClass(tieVerNode, "swarm-activity-ticker").textContent, "Old peer claude fault");

  // Reassign verifier_agent to codex: claude's fault stays stored as fallbackFault until codex emits its own event
  tieVerSwarm.tasks[0].verifier_agent = "codex";
  latestEventSource.emit("swarm", { data: JSON.stringify(tieVerSwarm) });
  assert.strictEqual(findFirstByClass(tieVerNode, "badge").textContent, "claude");
  assert.strictEqual(findFirstByClass(tieVerNode, "swarm-activity-ticker").textContent, "Old peer claude fault");

  // Emit codex's fault so both claude (inserted first) and codex coexist; primary verifier codex must win tie-break
  latestEventSource.emit("stream", {
    data: JSON.stringify({
      agent_name: "codex",
      role: "verifier",
      task_id: 80,
      kind: "stderr",
      text: "error",
      timestamp: "2026-12-18T01:04:02Z",
      activity: "error",
      detail: "Primary verifier codex fault",
      replay: true,
    }),
  });
  assert.strictEqual(findFirstByClass(tieVerNode, "badge").textContent, "codex");
  assert.strictEqual(findFirstByClass(tieVerNode, "swarm-activity-ticker").textContent, "Primary verifier codex fault");

  // 6) PAUSED empty-detail fallback displays "Paused on #<id>" / "Paused verifying #<id>"
  const pausedSwarm = {
    run: {
      id: "sw-paused-copy",
      status: "PAUSED",
      orchestrator_agent: "agy",
      verifier_agent: "codex",
      max_total_workers: 2,
      cycle_count: 1,
      total_llm_turns: 2,
      integration_branch: "rika/swarm/sw-paused-copy/integration",
    },
    tasks: [
      { id: 40, task_key: "t40", status: "RUNNING", assigned_agent: "agy", verifier_agent: null, allowed_paths: ["src/a.py"] },
      { id: 41, task_key: "t41", status: "VERIFYING", assigned_agent: "codex", verifier_agent: "claude", allowed_paths: ["src/b.py"] },
    ],
    controls: [],
    attempts: [
      { id: 60, task_id: 40, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T01:05:00Z" },
      { id: 61, task_id: 41, outcome: "RUNNING", finished_at: null, started_at: "2026-12-18T01:05:01Z" },
    ],
    board_md: "",
  };
  latestEventSource.emit("swarm", { data: JSON.stringify(pausedSwarm) });
  const pausedWorkerCard = collectByClass(elements["swarm-topology"], "swarm-worker-card").find(
    (el) => el.dataset.taskId === "40"
  );
  const pausedVerNode = findFirstByClass(elements["swarm-topology"], "swarm-node-verifier");
  assert.strictEqual(findFirstByClass(pausedWorkerCard, "stage-activity-ticker").textContent, "Paused on #40");
  assert.strictEqual(findFirstByClass(pausedVerNode, "swarm-activity-ticker").textContent, "Paused verifying #41 t41");

  // 7) syncHealthButtons() & reprobeAgentHealth() guard during live RUNNING/PAUSING swarm (including renderAgents rebuild) AND savingAgents
  const agentList = elements["agent-list"];
  const getReprobes = () => collectByClass(agentList, "agent-reprobe-btn");
  assert.strictEqual(elements["check-health-btn"].disabled, false);
  assert.ok(getReprobes().every((btn) => btn.disabled === false));

  // Emit RUNNING swarm -> immediately locks #check-health-btn and all .agent-reprobe-btn
  const liveSwarm = JSON.parse(JSON.stringify(pausedSwarm));
  liveSwarm.run.status = "RUNNING";
  latestEventSource.emit("swarm", { data: JSON.stringify(liveSwarm) });
  assert.strictEqual(elements["check-health-btn"].disabled, true, "RUNNING swarm must disable #check-health-btn");
  assert.ok(getReprobes().every((btn) => btn.disabled === true), "RUNNING swarm must disable .agent-reprobe-btn");

  const healthPostsBeforeLive = fetchCalls.filter((c) => c.url.includes("health-check")).length;
  elements["check-health-btn"].dispatchEvent("click");
  getReprobes()[0].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(
    fetchCalls.filter((c) => c.url.includes("health-check")).length,
    healthPostsBeforeLive,
    "reprobeAgentHealth() must reject while swarm is RUNNING"
  );

  // Trigger renderAgents() rebuild branch (change agent count) while swarm is RUNNING
  const expandedState = JSON.parse(JSON.stringify(currentState));
  expandedState.agents.push({
    name: "backup",
    adapter: "codex",
    enabled: true,
    status: "ERROR",
    turns: 0,
    total_turns: 0,
    cooldown_until: null,
    last_error: "Needs probe",
    configured_model: "gpt-5.3-codex",
    configured_effort: null,
    reported_model: null,
    configurable: true,
    effort_options: [],
    is_running: false,
    active_command: null,
  });
  latestEventSource.emit("snapshot", { data: JSON.stringify(expandedState) });
  assert.strictEqual(elements["check-health-btn"].disabled, true);
  assert.ok(getReprobes().every((btn) => btn.disabled === true), "renderAgents rebuild branch must call syncHealthButtons()");

  // Switch to PAUSING -> stays disabled
  liveSwarm.run.status = "PAUSING";
  latestEventSource.emit("swarm", { data: JSON.stringify(liveSwarm) });
  assert.strictEqual(elements["check-health-btn"].disabled, true);
  assert.ok(getReprobes().every((btn) => btn.disabled === true));

  // Switch to COMPLETED -> unlocks
  liveSwarm.run.status = "COMPLETED";
  latestEventSource.emit("swarm", { data: JSON.stringify(liveSwarm) });
  assert.strictEqual(elements["check-health-btn"].disabled, false);
  assert.ok(getReprobes().every((btn) => btn.disabled === false));

  // Start saving agy -> locks #check-health-btn AND ALL .agent-reprobe-btn (including codex's)
  const agyRow = Array.from(agentList.children).find((li) => li.dataset.agent === "agy");
  const agyBtns = collectByTag(agyRow, "button");
  const agyCfgBtn = agyBtns.find((b) => b.textContent === "Configure");
  agyCfgBtn.dispatchEvent("click");
  const agySaveBtn = collectByTag(agyRow, "button").find((b) => b.textContent === "Save");
  agySaveBtn.dispatchEvent("click");
  assert.strictEqual(elements["check-health-btn"].disabled, true, "savingAgents must disable #check-health-btn");
  assert.ok(getReprobes().every((btn) => btn.disabled === true), "savingAgents must disable all .agent-reprobe-btn");
  const healthPostsBeforeSave = fetchCalls.filter((c) => c.url.includes("health-check")).length;
  elements["check-health-btn"].dispatchEvent("click");
  getReprobes()[1].dispatchEvent("click");
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(
    fetchCalls.filter((c) => c.url.includes("health-check")).length,
    healthPostsBeforeSave,
    "reprobeAgentHealth() must reject while savingAgents is active"
  );
  holdSaveResolve({ ok: true, status: 200, json: async () => ({ ok: true }) });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(elements["check-health-btn"].disabled, false);
  assert.ok(getReprobes().every((btn) => btn.disabled === false));

  console.log("PASS");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    _run_app_js_in_node(node_script)
