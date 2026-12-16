"use strict";

(function () {
  const MAX_STREAM_LINES = 250;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const MODEL_GROUP_ORDER = [
    "Default",
    "Orchestrator",
    "Claude",
    "Gemini",
    "Codex",
    "Other",
  ];
  const DEFAULT_TAB_ID = "tab-artifacts";
  const ANIMATED_WORK_STATES = {
    thinking: true,
    reading: true,
    coding: true,
    testing: true,
    validating: true,
    retrying: true,
  };
  const PHASE_BANNER_COPY = {
    INIT: "INIT: Domain ready \u2014 enter a task brief to launch Council",
    COUNCIL: "COUNCIL: Independent drafting",
    CRITIQUE: "CRITIQUE: Cross-examining peer deltas & highlighting risks",
    LOCKED: "LOCKED: Canonical decisions binding \u2014 ready for Bake-Off",
    BAKEOFF: "BAKEOFF: Forging isolated worktrees & running verification",
  };

  function normalizeStagePhase(rawPhase) {
    const upper = String(rawPhase || "INIT").trim().toUpperCase();
    return Object.prototype.hasOwnProperty.call(PHASE_BANNER_COPY, upper)
      ? upper
      : "INIT";
  }

  let actionInFlight = false;
  let councilPrecheckInFlight = false;
  let discoverInFlight = false;
  let swrInFlight = false;
  let discoverySeq = 0;
  let hasLiveDiscovery = false;
  let showDecisionsMarkdown = false;
  let motionPaused = false;
  let lastSnapshot = null;
  let eventSource = null;
  let inspectorSeq = 0;
  let agentRowSeq = 0;
  let discoveredModels = Object.create(null);
  let openEditors = Object.create(null);
  let editorDrafts = Object.create(null);
  let savingAgents = Object.create(null);
  let openPickers = Object.create(null);
  let pickerQueries = Object.create(null);
  let renderedPickerKeys = Object.create(null);
  let renderedEffortKeys = Object.create(null);
  let liveActivity = Object.create(null);

  function byId(id) {
    return document.getElementById(id);
  }

  function clearChildren(el) {
    while (el && el.firstChild) {
      el.removeChild(el.firstChild);
    }
  }

  function createSvgEl(tag) {
    if (typeof document.createElementNS === "function") {
      return document.createElementNS(SVG_NS, tag);
    }
    return document.createElement(tag);
  }

  function focusEl(el) {
    if (el && typeof el.focus === "function") {
      el.focus();
    }
  }

  function containsEl(parent, target) {
    return Boolean(
      parent &&
        target &&
        typeof parent.contains === "function" &&
        parent.contains(target)
    );
  }

  function getWinWidth() {
    if (
      typeof window !== "undefined" &&
      window !== null &&
      typeof window.innerWidth === "number"
    ) {
      return window.innerWidth;
    }
    return 1280;
  }

  function makeBadge(text, variant) {
    const span = document.createElement("span");
    span.className = "badge " + variant;
    span.textContent = text;
    return span;
  }

  function statusBadgeVariant(status) {
    const normalized = String(status || "").toUpperCase();
    if (
      normalized === "READY" ||
      normalized === "PASSED" ||
      normalized === "COMPLETED" ||
      normalized === "CONNECTED"
    ) {
      return "badge-ok";
    }
    if (
      normalized === "RATE_LIMITED" ||
      normalized === "PARTIAL_OK" ||
      normalized === "RUNNING" ||
      normalized === "ACTIVE" ||
      normalized === "CONNECTING"
    ) {
      return "badge-warn";
    }
    if (
      normalized === "ERROR" ||
      normalized === "FAILED" ||
      normalized === "QUORUM_NOT_MET"
    ) {
      return "badge-err";
    }
    return "badge-neutral";
  }

  function isPlaceholderBrief(text) {
    if (typeof text !== "string") {
      return true;
    }
    const cleaned = text.replace(/^\uFEFF/, "").trim();
    if (!cleaned) {
      return true;
    }
    return /^#+\s*brief\s*:?$/i.test(cleaned);
  }

  function truncateFeedbackText(text, maxLen) {
    const limit = typeof maxLen === "number" && maxLen > 3 ? maxLen : 240;
    const str = String(text || "")
      .replace(/[\r\n\t]+/g, " ")
      .trim();
    if (str.length > limit) {
      return str.slice(0, limit - 3) + "...";
    }
    return str;
  }

  function roundFeedbackKind(statusStr) {
    if (statusStr === "COMPLETED") {
      return "ok";
    }
    if (statusStr === "FAILED" || statusStr === "QUORUM_NOT_MET") {
      return "err";
    }
    return "info";
  }

  function formatActionFeedback(endpoint, label, data) {
    const safeLabel = label ? String(label).trim() : "Action";
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      return {
        text: truncateFeedbackText(safeLabel + " completed."),
        kind: "ok",
      };
    }

    if (
      endpoint === "/api/council" ||
      endpoint === "/api/critique" ||
      endpoint === "/api/retry"
    ) {
      if (data.round_no === undefined || data.round_no === null) {
        if (
          data.status !== undefined &&
          data.status !== null &&
          String(data.status).trim()
        ) {
          const st = String(data.status).trim();
          return {
            text: truncateFeedbackText(safeLabel + " completed: " + st + "."),
            kind: roundFeedbackKind(st),
          };
        }
        return {
          text: truncateFeedbackText(safeLabel + " completed."),
          kind: "ok",
        };
      }
      const attemptNo = Number(data.attempt_no || 1);
      const attemptSuffix =
        attemptNo > 1 ? " (attempt " + String(attemptNo) + ")" : "";
      const status =
        data.status !== undefined &&
        data.status !== null &&
        String(data.status).trim()
          ? String(data.status).trim()
          : "UNKNOWN";
      const okCount = Array.isArray(data.succeeded_agents)
        ? data.succeeded_agents.length
        : 0;
      const failCount = Array.isArray(data.failed_agents)
        ? data.failed_agents.length
        : 0;
      const skipCount = Array.isArray(data.skipped_agents)
        ? data.skipped_agents.length
        : 0;
      const parts = [String(okCount) + " ok"];
      if (failCount > 0) {
        parts.push(String(failCount) + " failed");
      }
      if (skipCount > 0) {
        parts.push(String(skipCount) + " skipped");
      }
      return {
        text: truncateFeedbackText(
          safeLabel +
            " R" +
            String(data.round_no) +
            attemptSuffix +
            ": " +
            status +
            " \u2014 " +
            parts.join(", ") +
            "."
        ),
        kind: roundFeedbackKind(status),
      };
    }

    if (endpoint === "/api/lock") {
      if (data.decision_id !== undefined && data.decision_id !== null) {
        const rev =
          data.decisions_rev !== undefined && data.decisions_rev !== null
            ? String(data.decisions_rev)
            : "?";
        const phase =
          data.phase !== undefined &&
          data.phase !== null &&
          String(data.phase).trim()
            ? String(data.phase).trim()
            : "?";
        return {
          text: truncateFeedbackText(
            "Locked Decision D-" +
              String(data.decision_id) +
              " (Rev " +
              rev +
              ", phase " +
              phase +
              ")."
          ),
          kind: "ok",
        };
      }
      return {
        text: truncateFeedbackText(safeLabel + " completed."),
        kind: "ok",
      };
    }

    if (endpoint === "/api/bakeoff") {
      const results = Array.isArray(data.results) ? data.results : [];
      if (results.length === 0) {
        return {
          text: "Bake-Off completed (0 agents ran).",
          kind: "info",
        };
      }
      let passed = 0;
      const agentParts = [];
      for (let i = 0; i < results.length; i += 1) {
        const r = results[i];
        if (r && r.status === "PASSED") {
          passed += 1;
        }
        agentParts.push(
          String((r && r.agent_name) || "agent") +
            " " +
            String((r && r.status) || "UNKNOWN")
        );
      }
      const total = results.length;
      const kind =
        passed > 0 && passed === total ? "ok" : passed === 0 ? "err" : "info";
      return {
        text: truncateFeedbackText(
          "Bake-Off " +
            String(passed) +
            "/" +
            String(total) +
            " passed (" +
            agentParts.join(", ") +
            ") \u2014 inspect diffs in Bake-Off tab."
        ),
        kind: kind,
      };
    }

    if (endpoint === "/api/clean") {
      if (
        typeof data.removed_worktrees === "number" &&
        Number.isFinite(data.removed_worktrees) &&
        typeof data.removed_branches === "number" &&
        Number.isFinite(data.removed_branches) &&
        typeof data.pruned_logs === "number" &&
        Number.isFinite(data.pruned_logs)
      ) {
        return {
          text: truncateFeedbackText(
            "Cleanup done: " +
              String(data.removed_worktrees) +
              " worktrees, " +
              String(data.removed_branches) +
              " branches, " +
              String(data.pruned_logs) +
              " logs removed."
          ),
          kind: "ok",
        };
      }
      return {
        text: truncateFeedbackText(safeLabel + " completed."),
        kind: "ok",
      };
    }

    return {
      text: truncateFeedbackText(safeLabel + " completed."),
      kind: "ok",
    };
  }

  function resolveDisplayTurns(agent) {
    if (
      agent &&
      agent.total_turns !== undefined &&
      agent.total_turns !== null
    ) {
      const total = Number(agent.total_turns);
      if (!Number.isNaN(total)) {
        return total;
      }
    }
    const raw = Number((agent && agent.turns) || 0);
    return Number.isNaN(raw) ? 0 : raw;
  }

  function setFeedback(text, kind) {
    const banner = byId("action-feedback");
    if (!banner) {
      return;
    }
    banner.classList.remove("hidden", "feedback-info", "feedback-ok", "feedback-err");
    if (!text) {
      banner.classList.add("hidden");
      banner.textContent = "";
      return;
    }
    if (kind === "ok") {
      banner.classList.add("feedback-ok");
    } else if (kind === "err") {
      banner.classList.add("feedback-err");
    } else {
      banner.classList.add("feedback-info");
    }
    banner.textContent = text;
  }

  function updateModelCacheBadge(data) {
    const badge = byId("model-cache-badge");
    if (!badge) {
      return;
    }
    if (!data) {
      badge.className = "badge badge-neutral";
      badge.textContent = "Cache: idle";
      badge.title = "";
      return;
    }
    const ts =
      typeof data.discovered_at === "string" && data.discovered_at.trim()
        ? data.discovered_at.trim()
        : "";
    badge.title = ts ? "Discovered: " + ts : "";
    if (data.cached === false && !data.agents) {
      badge.className = "badge badge-neutral";
      badge.textContent = "Cache: empty";
      return;
    }
    if (data.stale === true) {
      badge.className = "badge badge-warn";
      badge.textContent = "Cache: stale";
      return;
    }
    if (data.cached === true) {
      badge.className = "badge badge-ok";
      badge.textContent = "Cache: warm";
      return;
    }
    badge.className = "badge badge-ok";
    badge.textContent = "Cache: fresh";
  }

  function setActionButtonState(btn, enabled, disabledHint) {
    btn.disabled = !enabled;
    btn.title = enabled ? "" : disabledHint;
  }

  function evaluatePhaseAction(
    action,
    phase,
    roomStatus,
    currentRound,
    effectiveQuorum,
    latestStatus
  ) {
    if (action === "council") {
      if (
        phase === "INIT" &&
        currentRound === 0 &&
        latestStatus !== "QUORUM_NOT_MET" &&
        effectiveQuorum >= 1
      ) {
        return { enabled: true, hint: "" };
      }
      if (effectiveQuorum < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      if (latestStatus === "QUORUM_NOT_MET") {
        return { enabled: false, hint: "Use Retry Round after QUORUM_NOT_MET" };
      }
      return {
        enabled: false,
        hint: "Council is only available in INIT phase before round 1",
      };
    }
    if (action === "critique") {
      if (
        (phase === "COUNCIL" || phase === "CRITIQUE" || phase === "LOCKED") &&
        latestStatus !== "QUORUM_NOT_MET" &&
        effectiveQuorum >= 1
      ) {
        return { enabled: true, hint: "" };
      }
      if (effectiveQuorum < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      if (latestStatus === "QUORUM_NOT_MET") {
        return { enabled: false, hint: "Use Retry Round after QUORUM_NOT_MET" };
      }
      return {
        enabled: false,
        hint: "Critique requires COUNCIL, CRITIQUE, or LOCKED phase",
      };
    }
    if (action === "retry") {
      if (
        (latestStatus === "PARTIAL_OK" || latestStatus === "QUORUM_NOT_MET") &&
        phase !== "BAKEOFF" &&
        !(phase === "LOCKED" && latestStatus === "PARTIAL_OK") &&
        effectiveQuorum >= 1
      ) {
        return { enabled: true, hint: "" };
      }
      if (effectiveQuorum < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      if (phase === "BAKEOFF") {
        return { enabled: false, hint: "Retry is unavailable in BAKEOFF phase" };
      }
      if (phase === "LOCKED" && latestStatus === "PARTIAL_OK") {
        return {
          enabled: false,
          hint: "Retry is unavailable in LOCKED phase after PARTIAL_OK",
        };
      }
      return {
        enabled: false,
        hint: "Retry requires PARTIAL_OK or QUORUM_NOT_MET latest round",
      };
    }
    if (action === "lock") {
      const ok = phase !== "INIT";
      return {
        enabled: ok,
        hint: ok ? "" : "Lock Decision requires leaving INIT phase",
      };
    }
    if (action === "bakeoff") {
      if (
        (phase === "LOCKED" || phase === "BAKEOFF") &&
        roomStatus !== "ERROR" &&
        effectiveQuorum >= 1
      ) {
        return { enabled: true, hint: "" };
      }
      if (effectiveQuorum < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      return {
        enabled: false,
        hint: "Bake-off requires LOCKED or BAKEOFF phase and non-ERROR status",
      };
    }
    if (action === "clean") {
      return { enabled: true, hint: "" };
    }
    return null;
  }

  function updateActionAvailability(state) {
    const buttons = document.querySelectorAll("button[data-action]");
    if (!buttons || buttons.length === 0) {
      return;
    }

    if (!state || typeof state !== "object") {
      for (let i = 0; i < buttons.length; i += 1) {
        setActionButtonState(buttons[i], false, "Waiting for domain state");
      }
      return;
    }

    if (actionInFlight) {
      for (let i = 0; i < buttons.length; i += 1) {
        setActionButtonState(buttons[i], false, "Action in progress");
      }
      return;
    }

    if (Boolean(state.lease_active)) {
      for (let i = 0; i < buttons.length; i += 1) {
        setActionButtonState(buttons[i], false, "Domain lease active");
      }
      return;
    }

    const room = state.room || {};
    const phase = room.phase;
    const roomStatus = room.status;
    const currentRound = Number(room.current_round || 0);
    const quorum = state.quorum || {};
    const effectiveQuorum = Number(quorum.effective_quorum || 0);
    const rounds = Array.isArray(state.rounds) ? state.rounds : [];
    const latestStatus = rounds.length > 0 ? rounds[rounds.length - 1].status : null;

    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const action =
        (btn.dataset && btn.dataset.action) ||
        (typeof btn.getAttribute === "function" ? btn.getAttribute("data-action") : "") ||
        "";
      const result = evaluatePhaseAction(
        action,
        phase,
        roomStatus,
        currentRound,
        effectiveQuorum,
        latestStatus
      );
      if (result) {
        setActionButtonState(btn, result.enabled, result.hint);
      }
    }
  }

  function setActionsDisabled(disabled) {
    actionInFlight = Boolean(disabled);
    updateActionAvailability(lastSnapshot);
  }

  function setSseStatus(label, variant) {
    const badge = byId("sse-badge");
    if (!badge) {
      return;
    }
    badge.className = "badge " + variant;
    badge.textContent = label;
  }

  function renderRoomState(state) {
    const room = state.room || {};
    const quorum = state.quorum || {};
    const nameBadge = byId("room-name-badge");
    if (nameBadge) {
      nameBadge.textContent = room.name ? String(room.name) : "default";
    }
    const phaseEl = byId("room-phase");
    if (phaseEl) {
      phaseEl.textContent = room.phase ? String(room.phase) : "-";
    }
    const statusEl = byId("room-status");
    if (statusEl) {
      statusEl.textContent = room.status ? String(room.status) : "-";
    }
    const roundEl = byId("room-round");
    if (roundEl) {
      roundEl.textContent = String(
        room.current_round !== undefined && room.current_round !== null
          ? room.current_round
          : 0
      );
    }
    const revEl = byId("room-decisions-rev");
    if (revEl) {
      revEl.textContent = String(
        room.decisions_rev !== undefined && room.decisions_rev !== null
          ? room.decisions_rev
          : 0
      );
    }
    const quorumEl = byId("room-quorum");
    if (quorumEl) {
      const eff = quorum.effective_quorum !== undefined ? quorum.effective_quorum : 0;
      const minQ = quorum.min_quorum !== undefined ? quorum.min_quorum : 0;
      quorumEl.textContent = String(eff) + " / " + String(minQ);
    }
  }

  function extractAgyEffortSuffix(modelId) {
    const trimmed = String(modelId || "").trim();
    const match = /^(.+)-(none|low|medium|high|xhigh|max)$/i.exec(trimmed);
    if (!match) {
      return null;
    }
    const baseId = match[1];
    if (!baseId.replace(/-/g, "")) {
      return null;
    }
    return {
      baseId: baseId,
      tier: match[2].toLowerCase(),
    };
  }

  function normalizeDraftForAgent(name, draft, agent) {
    const out = {
      enabled: Boolean(draft && draft.enabled),
      model: draft && draft.model ? String(draft.model) : "",
      effort: draft && draft.effort ? String(draft.effort) : "",
    };
    const adapter = String((agent && agent.adapter) || "").trim().toLowerCase();
    if (adapter !== "agy" || !out.model) {
      return out;
    }
    const discovery = discoveredModels[name] || null;
    const models = discovery && Array.isArray(discovery.models) ? discovery.models : [];
    if (models.length === 0) {
      return out;
    }
    let hasExact = false;
    for (let i = 0; i < models.length; i += 1) {
      if (models[i] && models[i].id === out.model) {
        hasExact = true;
        break;
      }
    }
    if (hasExact) {
      return out;
    }
    const suffix = extractAgyEffortSuffix(out.model);
    if (!suffix) {
      return out;
    }
    let hasBase = false;
    for (let i = 0; i < models.length; i += 1) {
      if (models[i] && models[i].id === suffix.baseId) {
        hasBase = true;
        break;
      }
    }
    if (hasBase) {
      out.model = suffix.baseId;
      if (!out.effort) {
        out.effort = suffix.tier;
      }
    }
    return out;
  }

  function snapshotDraftForAgent(name, agent) {
    const raw = {
      enabled: Boolean(agent && agent.enabled),
      model: agent && agent.configured_model ? String(agent.configured_model) : "",
      effort: agent && agent.configured_effort ? String(agent.configured_effort) : "",
    };
    return normalizeDraftForAgent(name, raw, agent);
  }

  function formatAgentMeta(name, agent) {
    const configuredModel =
      agent && agent.configured_model ? String(agent.configured_model) : "";
    const reportedModel =
      agent && agent.reported_model ? String(agent.reported_model) : "";
    const configuredEffort =
      agent && agent.configured_effort ? String(agent.configured_effort) : "";
    const discovery = discoveredModels[name] || null;
    const detectedDefault =
      discovery && discovery.default_model ? String(discovery.default_model) : "";

    let modelPart = "";
    if (configuredModel && reportedModel && configuredModel !== reportedModel) {
      modelPart =
        "model: " + configuredModel + " (reported: " + reportedModel + ")";
    } else if (configuredModel) {
      modelPart = "model: " + configuredModel;
    } else if (reportedModel) {
      modelPart = "model: CLI default (reported: " + reportedModel + ")";
    } else {
      modelPart =
        "model: CLI default" +
        (detectedDefault ? " (detected: " + detectedDefault + ")" : "");
    }

    const parts = [modelPart];
    if (configuredEffort) {
      parts.push("effort: " + configuredEffort);
    }
    parts.push("turns: " + String(resolveDisplayTurns(agent)));
    if (agent && agent.cooldown_until) {
      parts.push("cooldown_until: " + String(agent.cooldown_until));
    }
    return parts.join(" | ");
  }

  function classifyModelGroup(opt) {
    if (!opt || opt.isCliDefault || opt.isDefaultOnly) {
      return "Default";
    }
    const hay = (String(opt.id || "") + " " + String(opt.label || "")).toLowerCase();
    if (hay.indexOf("orchestrator") !== -1) {
      return "Orchestrator";
    }
    if (
      hay.indexOf("claude") !== -1 ||
      hay.indexOf("sonnet") !== -1 ||
      hay.indexOf("opus") !== -1 ||
      hay.indexOf("haiku") !== -1 ||
      hay.indexOf("fable") !== -1
    ) {
      return "Claude";
    }
    if (hay.indexOf("gemini") !== -1) {
      return "Gemini";
    }
    if (hay.indexOf("codex") !== -1 || hay.indexOf("gpt-") !== -1) {
      return "Codex";
    }
    return "Other";
  }

  function buildModelCatalog(name, agent) {
    const discovery = discoveredModels[name] || null;
    const models =
      discovery && Array.isArray(discovery.models) ? discovery.models : [];
    const defaultModel =
      discovery && typeof discovery.default_model === "string"
        ? discovery.default_model
        : "";
    const adapterEfforts =
      agent && Array.isArray(agent.effort_options) ? agent.effort_options : [];

    const items = [];
    const seen = Object.create(null);

    items.push({
      id: "",
      label: defaultModel ? "CLI default (" + defaultModel + ")" : "CLI default",
      supported_efforts: null,
      isCliDefault: true,
      isDefaultOnly: false,
      group: "Default",
    });

    if (defaultModel) {
      let defaultInModels = false;
      for (let i = 0; i < models.length; i += 1) {
        if (models[i] && models[i].id === defaultModel) {
          defaultInModels = true;
          break;
        }
      }
      if (!defaultInModels && !seen[defaultModel]) {
        seen[defaultModel] = true;
        items.push({
          id: defaultModel,
          label: defaultModel + " (CLI default)",
          supported_efforts: null,
          isCliDefault: false,
          isDefaultOnly: true,
          group: "Default",
        });
      }
    }

    for (let i = 0; i < models.length; i += 1) {
      const m = models[i];
      if (m && typeof m.id === "string" && m.id && !seen[m.id]) {
        seen[m.id] = true;
        const opt = {
          id: m.id,
          label: typeof m.label === "string" && m.label ? m.label : m.id,
          supported_efforts: Array.isArray(m.supported_efforts)
            ? m.supported_efforts.slice()
            : null,
          isCliDefault: false,
          isDefaultOnly: false,
          group: "Other",
        };
        opt.group = classifyModelGroup(opt);
        items.push(opt);
      }
    }

    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      if (Array.isArray(item.supported_efforts)) {
        item.autoOnly = item.supported_efforts.length === 0;
      } else {
        item.autoOnly = adapterEfforts.length === 0;
      }
    }

    return items;
  }

  function resolveEffortState(name, selectedModel, agent) {
    const discovery = discoveredModels[name] || null;
    const models =
      discovery && Array.isArray(discovery.models) ? discovery.models : [];
    let selectedOpt = null;
    if (selectedModel) {
      for (let i = 0; i < models.length; i += 1) {
        if (models[i] && models[i].id === selectedModel) {
          selectedOpt = models[i];
          break;
        }
      }
    }

    if (selectedOpt && Array.isArray(selectedOpt.supported_efforts)) {
      if (selectedOpt.supported_efforts.length === 0) {
        return {
          autoOnly: true,
          options: [],
          allowedSet: Object.create(null),
        };
      }
      const allowedSet = Object.create(null);
      const options = [];
      for (let i = 0; i < selectedOpt.supported_efforts.length; i += 1) {
        const tier = String(selectedOpt.supported_efforts[i] || "").trim().toLowerCase();
        if (tier && !allowedSet[tier]) {
          allowedSet[tier] = true;
          options.push(tier);
        }
      }
      return {
        autoOnly: false,
        options: options,
        allowedSet: allowedSet,
      };
    }

    const rawOptions =
      agent && Array.isArray(agent.effort_options) ? agent.effort_options : [];
    const options = [];
    const allowedSet = Object.create(null);
    for (let i = 0; i < rawOptions.length; i += 1) {
      const val = String(rawOptions[i] || "");
      if (val && !allowedSet[val]) {
        allowedSet[val] = true;
        options.push(val);
      }
    }
    const configuredModel =
      agent && agent.configured_model ? String(agent.configured_model) : "";
    const configuredEffort =
      agent && agent.configured_effort ? String(agent.configured_effort) : "";
    if (
      configuredEffort &&
      selectedModel === configuredModel &&
      !allowedSet[configuredEffort]
    ) {
      allowedSet[configuredEffort] = true;
      options.push(configuredEffort);
    }
    return {
      autoOnly: false,
      options: options,
      allowedSet: allowedSet,
    };
  }

  function syncAgentEffortOptions(name, effortSelect, agent, selectedModel, draft) {
    const effortState = resolveEffortState(name, selectedModel, agent);
    const signature = JSON.stringify({
      autoOnly: effortState.autoOnly,
      options: effortState.options,
    });
    const rebuilt = renderedEffortKeys[name] !== signature;
    if (rebuilt) {
      renderedEffortKeys[name] = signature;
      clearChildren(effortSelect);
      const defaultOpt = document.createElement("option");
      defaultOpt.value = "";
      defaultOpt.textContent = effortState.autoOnly
        ? "CLI auto only"
        : "CLI default";
      effortSelect.appendChild(defaultOpt);
      if (!effortState.autoOnly) {
        for (let i = 0; i < effortState.options.length; i += 1) {
          const opt = document.createElement("option");
          opt.value = effortState.options[i];
          opt.textContent = effortState.options[i];
          effortSelect.appendChild(opt);
        }
      }
    }

    effortSelect.disabled = effortState.autoOnly || Boolean(savingAgents[name]);

    const currentVal = draft
      ? String(draft.effort || "")
      : String(effortSelect.value || "");
    if (effortState.autoOnly) {
      effortSelect.value = "";
      if (draft) {
        draft.effort = "";
      }
    } else if (currentVal && !effortState.allowedSet[currentVal]) {
      effortSelect.value = "";
      if (draft) {
        draft.effort = "";
      }
    } else if (rebuilt) {
      effortSelect.value = currentVal;
    }

    return rebuilt;
  }

  function updatePickerTriggerLabel(name, refs, selectedModel) {
    const discovery = discoveredModels[name] || null;
    const detectedDefault =
      discovery && discovery.default_model ? String(discovery.default_model) : "";
    if (selectedModel) {
      refs.modelTriggerBtn.textContent = selectedModel;
    } else if (detectedDefault) {
      refs.modelTriggerBtn.textContent = "CLI default (" + detectedDefault + ")";
    } else {
      refs.modelTriggerBtn.textContent = "CLI default";
    }
  }

  function selectAgentModel(name, li, refs, modelId) {
    if (!editorDrafts[name]) {
      editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
    }
    editorDrafts[name].model = modelId;
    delete openPickers[name];
    delete pickerQueries[name];
    updateAgentRow(li, li._rikaAgent, true);
    focusEl(refs.modelTriggerBtn);
  }

  function syncModelPicker(name, li, agent, selectedModel) {
    const refs = li._rikaRefs;
    const isDropdownOpen = Boolean(openEditors[name]) && Boolean(openPickers[name]);
    refs.pickerDropdown.classList.toggle("hidden", !isDropdownOpen);
    refs.modelTriggerBtn.setAttribute("aria-expanded", isDropdownOpen ? "true" : "false");

    const query = String(pickerQueries[name] || "");
    if (refs.pickerSearch.value !== query) {
      refs.pickerSearch.value = query;
    }

    updatePickerTriggerLabel(name, refs, selectedModel);

    const catalog = buildModelCatalog(name, agent);
    const trimmedQuery = query.trim();
    const queryLower = trimmedQuery.toLowerCase();

    const grouped = Object.create(null);
    for (let i = 0; i < MODEL_GROUP_ORDER.length; i += 1) {
      grouped[MODEL_GROUP_ORDER[i]] = [];
    }

    let hasExactMatch = false;
    for (let i = 0; i < catalog.length; i += 1) {
      const opt = catalog[i];
      if (trimmedQuery && opt.id === trimmedQuery) {
        hasExactMatch = true;
      }
      if (
        !queryLower ||
        opt.id.toLowerCase().indexOf(queryLower) !== -1 ||
        opt.label.toLowerCase().indexOf(queryLower) !== -1
      ) {
        grouped[opt.group].push(opt);
      }
    }

    const customModelId = trimmedQuery && !hasExactMatch ? trimmedQuery : "";
    const signature = JSON.stringify({
      selected: selectedModel,
      query: trimmedQuery,
      custom: customModelId,
      groups: MODEL_GROUP_ORDER.map(function (groupName) {
        return [
          groupName,
          grouped[groupName].map(function (o) {
            return [o.id, o.label, o.autoOnly];
          }),
        ];
      }),
    });

    if (renderedPickerKeys[name] === signature) {
      return;
    }
    renderedPickerKeys[name] = signature;
    clearChildren(refs.pickerOptions);

    for (let g = 0; g < MODEL_GROUP_ORDER.length; g += 1) {
      const groupName = MODEL_GROUP_ORDER[g];
      const groupItems = grouped[groupName];
      if (!groupItems || groupItems.length === 0) {
        continue;
      }
      const groupEl = document.createElement("div");
      groupEl.className = "model-picker-group";
      const groupLabel = document.createElement("div");
      groupLabel.className = "model-picker-group-label";
      groupLabel.textContent = groupName;
      groupEl.appendChild(groupLabel);

      for (let j = 0; j < groupItems.length; j += 1) {
        const opt = groupItems[j];
        const optBtn = document.createElement("button");
        optBtn.type = "button";
        optBtn.className =
          "model-picker-option" +
          (opt.id === selectedModel ? " is-selected" : "");
        optBtn.setAttribute("role", "option");
        optBtn.setAttribute(
          "aria-selected",
          opt.id === selectedModel ? "true" : "false"
        );
        optBtn.dataset.modelId = opt.id;
        optBtn.setAttribute("data-model-id", opt.id);

        const labelSpan = document.createElement("span");
        labelSpan.className = "model-picker-option-label";
        labelSpan.textContent =
          opt.isCliDefault || opt.label === opt.id
            ? opt.label
            : opt.label + " (" + opt.id + ")";
        optBtn.appendChild(labelSpan);

        const capBadge = makeBadge(
          opt.autoOnly ? "auto only" : "effort ok",
          (opt.autoOnly ? "badge-warn" : "badge-ok") + " model-cap-badge"
        );
        if (Array.isArray(opt.supported_efforts) && opt.supported_efforts.length > 0) {
          optBtn.title = "Efforts: " + opt.supported_efforts.join(", ");
        }
        optBtn.appendChild(capBadge);

        optBtn.addEventListener("click", function (event) {
          if (event && typeof event.stopPropagation === "function") {
            event.stopPropagation();
          }
          selectAgentModel(name, li, refs, opt.id);
        });

        groupEl.appendChild(optBtn);
      }

      refs.pickerOptions.appendChild(groupEl);
    }

    if (customModelId) {
      const customBtn = document.createElement("button");
      customBtn.type = "button";
      customBtn.className = "model-picker-option model-picker-custom";
      customBtn.setAttribute("role", "option");
      customBtn.dataset.modelId = customModelId;
      customBtn.setAttribute("data-model-id", customModelId);
      customBtn.textContent = "Use custom model: " + customModelId;
      customBtn.addEventListener("click", function (event) {
        if (event && typeof event.stopPropagation === "function") {
          event.stopPropagation();
        }
        selectAgentModel(name, li, refs, customModelId);
      });
      refs.pickerOptions.appendChild(customBtn);
    }
  }

  function applyPopoverAlignment(li, refs) {
    if (typeof li.getBoundingClientRect === "function") {
      const rect = li.getBoundingClientRect();
      const vw = getWinWidth();
      const alignEnd = Boolean(rect && Number(rect.left) + 340 > vw - 16);
      refs.popoverEl.classList.toggle("popover-align-end", alignEnd);
    }
  }

  function findLiveAgentRow(name) {
    const list = byId("agent-list");
    if (!list || !list.children) {
      return null;
    }
    const items = list.children;
    for (let i = 0; i < items.length; i += 1) {
      const row = items[i];
      if (row && row.dataset && row.dataset.agent === name && row._rikaRefs) {
        return row;
      }
    }
    return null;
  }

  function syncEditorButtons(refs, name) {
    const isSaving = Boolean(savingAgents[name]);
    refs.saveBtn.disabled = isSaving;
    refs.saveBtn.textContent = isSaving ? "Saving..." : "Save";
    refs.cancelBtn.disabled = isSaving;
    refs.configureBtn.disabled = isSaving;
    refs.enabledInput.disabled = isSaving;
    refs.modelTriggerBtn.disabled = isSaving;
  }

  async function saveAgentConfig(name, li) {
    if (savingAgents[name]) {
      return false;
    }
    const refs = li._rikaRefs;
    const draft = editorDrafts[name] || snapshotDraftForAgent(name, li._rikaAgent);
    const enabled = Boolean(refs.enabledInput.checked);
    const rawModel = String(draft.model || "").trim();
    const rawEffort = refs.effortSelect.disabled
      ? ""
      : String(refs.effortSelect.value || "").trim();
    editorDrafts[name] = {
      enabled: enabled,
      model: rawModel,
      effort: rawEffort,
    };

    savingAgents[name] = true;
    delete openPickers[name];
    syncEditorButtons(refs, name);
    syncAgentEffortOptions(name, refs.effortSelect, li._rikaAgent, rawModel, editorDrafts[name]);
    setFeedback("Saving configuration for " + name + "...", "info");

    try {
      const resp = await fetch("/api/agents/" + encodeURIComponent(name), {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          enabled: enabled,
          model: rawModel ? rawModel : null,
          effort: rawEffort ? rawEffort : null,
        }),
      });
      let data = null;
      try {
        data = await resp.json();
      } catch (parseErr) {
        data = null;
      }

      if (!resp.ok) {
        const msg =
          data && data.error
            ? String(data.error)
            : "HTTP " + String(resp.status);
        setFeedback(
          "Failed to save " + name + " (" + String(resp.status) + "): " + msg,
          "err"
        );
        return false;
      }

      delete savingAgents[name];
      delete openEditors[name];
      delete editorDrafts[name];
      delete openPickers[name];
      delete pickerQueries[name];
      const currentRow = findLiveAgentRow(name) || li;
      if (currentRow._rikaAgent) {
        currentRow._rikaAgent.enabled = Boolean(
          data && data.enabled !== undefined ? data.enabled : enabled
        );
        currentRow._rikaAgent.configured_model =
          data && data.configured_model !== undefined
            ? data.configured_model
            : rawModel || null;
        currentRow._rikaAgent.configured_effort =
          data && data.configured_effort !== undefined
            ? data.configured_effort
            : rawEffort || null;
        updateAgentRow(currentRow, currentRow._rikaAgent, true);
      } else {
        syncEditorButtons(currentRow._rikaRefs || refs, name);
      }
      setFeedback("Saved configuration for " + name + ".", "ok");
      await fetchState();
      return true;
    } catch (err) {
      setFeedback("Failed to save " + name + ": " + String(err), "err");
      return false;
    } finally {
      delete savingAgents[name];
      const liveRow = findLiveAgentRow(name);
      if (liveRow) {
        if (liveRow._rikaAgent) {
          updateAgentRow(liveRow, liveRow._rikaAgent, false);
        } else {
          syncEditorButtons(liveRow._rikaRefs, name);
        }
      } else {
        syncEditorButtons(refs, name);
      }
    }
  }

  function updateAgentRow(li, agent, forceSyncInputs) {
    li._rikaAgent = agent;
    const refs = li._rikaRefs;
    const name = String((agent && agent.name) || li.dataset.agent || "unknown");

    refs.titleEl.textContent =
      name + " (" + String((agent && agent.adapter) || name || "-") + ")";

    refs.enabledBadge.className =
      "badge " + (agent && agent.enabled ? "badge-neutral" : "badge-warn");
    refs.enabledBadge.textContent =
      agent && agent.enabled ? "ENABLED" : "DISABLED";

    refs.statusBadge.className =
      "badge " + statusBadgeVariant(agent && agent.status);
    refs.statusBadge.textContent = String((agent && agent.status) || "READY");

    refs.metaEl.textContent = formatAgentMeta(name, agent);

    const discovery = discoveredModels[name] || null;
    const showDiscoveryDetail = Boolean(
      discovery &&
        (discovery.available === false ||
          (typeof discovery.detail === "string" && discovery.detail.trim() !== ""))
    );
    if (showDiscoveryDetail) {
      const detailText =
        typeof discovery.detail === "string" && discovery.detail.trim()
          ? discovery.detail.trim()
          : "Adapter unavailable";
      refs.discoveryEl.textContent = "discovery: " + detailText;
      refs.discoveryEl.classList.remove("hidden");
    } else {
      refs.discoveryEl.textContent = "";
      refs.discoveryEl.classList.add("hidden");
    }

    if (agent && agent.last_error) {
      refs.errEl.textContent = String(agent.last_error);
      refs.errEl.classList.remove("hidden");
    } else {
      refs.errEl.textContent = "";
      refs.errEl.classList.add("hidden");
    }

    const configurable = !(agent && agent.configurable === false);
    if (!configurable) {
      delete openEditors[name];
      delete editorDrafts[name];
      delete openPickers[name];
      delete pickerQueries[name];
    }
    refs.configureBtn.classList.toggle("hidden", !configurable);

    const isOpen = configurable && Boolean(openEditors[name]);
    refs.configureBtn.textContent = isOpen ? "Close" : "Configure";
    refs.configureBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    refs.popoverEl.classList.toggle("hidden", !isOpen);

    if (isOpen) {
      applyPopoverAlignment(li, refs);
    }

    const draft = isOpen
      ? editorDrafts[name] || snapshotDraftForAgent(name, agent)
      : snapshotDraftForAgent(name, agent);
    if (isOpen && !editorDrafts[name]) {
      editorDrafts[name] = draft;
    }

    const selectedModel = String(draft.model || "");
    syncModelPicker(name, li, agent, selectedModel);

    if (!isOpen) {
      refs.enabledInput.checked = draft.enabled;
      syncAgentEffortOptions(name, refs.effortSelect, agent, selectedModel, null);
      refs.effortSelect.value = refs.effortSelect.disabled ? "" : draft.effort;
    } else if (forceSyncInputs) {
      refs.enabledInput.checked = Boolean(draft.enabled);
      syncAgentEffortOptions(name, refs.effortSelect, agent, selectedModel, draft);
      refs.effortSelect.value = refs.effortSelect.disabled ? "" : String(draft.effort || "");
    } else {
      syncAgentEffortOptions(name, refs.effortSelect, agent, selectedModel, draft);
    }

    syncEditorButtons(refs, name);
  }

  function closeAgentEditor(name, li) {
    delete openEditors[name];
    delete editorDrafts[name];
    delete openPickers[name];
    delete pickerQueries[name];
    if (li && li._rikaAgent) {
      updateAgentRow(li, li._rikaAgent, true);
    }
  }

  function buildAgentRow(name, agent) {
    const rowUid = ++agentRowSeq;
    const li = document.createElement("li");
    li.className = "list-item agent-pill";
    li.dataset.agent = name;

    const row = document.createElement("div");
    row.className = "list-item-row";

    const titleEl = document.createElement("span");
    titleEl.className = "list-item-title";
    row.appendChild(titleEl);

    const badges = document.createElement("div");
    badges.className = "agent-pill-badges";
    const enabledBadge = makeBadge("ENABLED", "badge-neutral");
    const statusBadge = makeBadge("READY", "badge-ok");
    const configureBtn = document.createElement("button");
    configureBtn.type = "button";
    configureBtn.className = "btn btn-small btn-secondary";
    configureBtn.textContent = "Configure";
    configureBtn.setAttribute("aria-expanded", "false");
    badges.appendChild(enabledBadge);
    badges.appendChild(statusBadge);
    badges.appendChild(configureBtn);
    row.appendChild(badges);
    li.appendChild(row);

    const metaEl = document.createElement("div");
    metaEl.className = "list-item-meta";
    li.appendChild(metaEl);

    const discoveryEl = document.createElement("div");
    discoveryEl.className = "agent-discovery-detail hidden";
    li.appendChild(discoveryEl);

    const errEl = document.createElement("div");
    errEl.className = "list-item-error hidden";
    li.appendChild(errEl);

    const popoverEl = document.createElement("div");
    popoverEl.className = "agent-popover hidden";
    popoverEl.setAttribute("role", "dialog");
    popoverEl.setAttribute("aria-label", "Configure " + name);

    const popHeader = document.createElement("div");
    popHeader.className = "agent-popover-header";
    popHeader.textContent = "Configure " + name;
    popoverEl.appendChild(popHeader);

    const grid = document.createElement("div");
    grid.className = "agent-editor-grid";

    const enabledLabel = document.createElement("label");
    enabledLabel.className = "checkbox-row";
    const enabledInput = document.createElement("input");
    enabledInput.type = "checkbox";
    enabledInput.id = "agent-enabled-" + String(rowUid);
    enabledLabel.htmlFor = enabledInput.id;
    const enabledText = document.createElement("span");
    enabledText.textContent = "Enabled";
    enabledLabel.appendChild(enabledInput);
    enabledLabel.appendChild(enabledText);
    grid.appendChild(enabledLabel);

    const modelField = document.createElement("div");
    modelField.className = "agent-editor-field";
    const modelLabel = document.createElement("label");
    modelLabel.className = "field-label";
    modelLabel.textContent = "Model";

    const pickerWrap = document.createElement("div");
    pickerWrap.className = "model-picker";

    const modelTriggerBtn = document.createElement("button");
    modelTriggerBtn.type = "button";
    modelTriggerBtn.className = "input-select model-picker-trigger";
    modelTriggerBtn.id = "agent-model-trigger-" + String(rowUid);
    modelTriggerBtn.setAttribute("aria-haspopup", "listbox");
    modelTriggerBtn.setAttribute("aria-expanded", "false");
    modelTriggerBtn.textContent = "CLI default";
    modelLabel.htmlFor = modelTriggerBtn.id;

    const pickerDropdown = document.createElement("div");
    pickerDropdown.className = "model-picker-dropdown hidden";

    const pickerSearch = document.createElement("input");
    pickerSearch.type = "search";
    pickerSearch.className = "input-text model-picker-search";
    pickerSearch.id = "agent-model-search-" + String(rowUid);
    pickerSearch.placeholder = "Filter or enter model ID...";
    pickerSearch.setAttribute("aria-label", "Filter models for " + name);

    const pickerOptions = document.createElement("div");
    pickerOptions.className = "model-picker-options";
    pickerOptions.setAttribute("role", "listbox");
    pickerOptions.setAttribute("aria-label", "Model options for " + name);

    pickerDropdown.appendChild(pickerSearch);
    pickerDropdown.appendChild(pickerOptions);
    pickerWrap.appendChild(modelTriggerBtn);
    pickerWrap.appendChild(pickerDropdown);
    modelField.appendChild(modelLabel);
    modelField.appendChild(pickerWrap);
    grid.appendChild(modelField);

    const effortField = document.createElement("div");
    effortField.className = "agent-editor-field";
    const effortLabel = document.createElement("label");
    effortLabel.className = "field-label";
    effortLabel.textContent = "Effort";
    const effortSelect = document.createElement("select");
    effortSelect.className = "input-select";
    effortSelect.id = "agent-effort-" + String(rowUid);
    effortLabel.htmlFor = effortSelect.id;
    effortField.appendChild(effortLabel);
    effortField.appendChild(effortSelect);
    grid.appendChild(effortField);

    popoverEl.appendChild(grid);

    const actionsRow = document.createElement("div");
    actionsRow.className = "agent-editor-actions";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "btn btn-small btn-primary";
    saveBtn.textContent = "Save";
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn btn-small btn-secondary";
    cancelBtn.textContent = "Cancel";
    actionsRow.appendChild(saveBtn);
    actionsRow.appendChild(cancelBtn);
    popoverEl.appendChild(actionsRow);

    li.appendChild(popoverEl);

    li._rikaRefs = {
      titleEl: titleEl,
      enabledBadge: enabledBadge,
      statusBadge: statusBadge,
      configureBtn: configureBtn,
      metaEl: metaEl,
      discoveryEl: discoveryEl,
      errEl: errEl,
      popoverEl: popoverEl,
      enabledInput: enabledInput,
      pickerWrap: pickerWrap,
      modelTriggerBtn: modelTriggerBtn,
      pickerDropdown: pickerDropdown,
      pickerSearch: pickerSearch,
      pickerOptions: pickerOptions,
      effortSelect: effortSelect,
      saveBtn: saveBtn,
      cancelBtn: cancelBtn,
    };
    li._rikaAgent = agent;

    configureBtn.addEventListener("click", function (event) {
      if (event && typeof event.stopPropagation === "function") {
        event.stopPropagation();
      }
      if (savingAgents[name]) {
        return;
      }
      if (openEditors[name]) {
        closeAgentEditor(name, li);
      } else {
        const openKeys = Object.keys(openEditors);
        for (let i = 0; i < openKeys.length; i += 1) {
          const other = openKeys[i];
          if (other !== name && !savingAgents[other]) {
            closeAgentEditor(other, findLiveAgentRow(other));
          }
        }
        openEditors[name] = true;
        editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
        delete openPickers[name];
        delete pickerQueries[name];
        updateAgentRow(li, li._rikaAgent, true);
      }
    });

    modelTriggerBtn.addEventListener("click", function (event) {
      if (event && typeof event.stopPropagation === "function") {
        event.stopPropagation();
      }
      if (savingAgents[name]) {
        return;
      }
      if (!openEditors[name]) {
        openEditors[name] = true;
      }
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
      }
      if (openPickers[name]) {
        delete openPickers[name];
        delete pickerQueries[name];
        syncModelPicker(name, li, li._rikaAgent, String(editorDrafts[name].model || ""));
      } else {
        openPickers[name] = true;
        syncModelPicker(name, li, li._rikaAgent, String(editorDrafts[name].model || ""));
        focusEl(pickerSearch);
      }
    });

    pickerSearch.addEventListener("input", function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
      }
      pickerQueries[name] = String(pickerSearch.value || "");
      syncModelPicker(name, li, li._rikaAgent, String(editorDrafts[name].model || ""));
    });

    enabledInput.addEventListener("change", function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
      }
      editorDrafts[name].enabled = Boolean(enabledInput.checked);
    });

    effortSelect.addEventListener("change", function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(name, li._rikaAgent);
      }
      editorDrafts[name].effort = String(effortSelect.value || "");
    });

    cancelBtn.addEventListener("click", function (event) {
      if (event && typeof event.stopPropagation === "function") {
        event.stopPropagation();
      }
      closeAgentEditor(name, li);
      focusEl(configureBtn);
    });

    saveBtn.addEventListener("click", function () {
      saveAgentConfig(name, li);
    });

    return li;
  }

  function renderAgents(agents) {
    const list = byId("agent-list");
    if (!list) {
      return;
    }
    if (!Array.isArray(agents) || agents.length === 0) {
      openEditors = Object.create(null);
      editorDrafts = Object.create(null);
      openPickers = Object.create(null);
      pickerQueries = Object.create(null);
      renderedPickerKeys = Object.create(null);
      renderedEffortKeys = Object.create(null);
      clearChildren(list);
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No agents configured.";
      list.appendChild(empty);
      return;
    }

    const existingItems = list.children;
    let canReconcile =
      existingItems && existingItems.length === agents.length;
    if (canReconcile) {
      for (let i = 0; i < agents.length; i += 1) {
        const expectedName = String((agents[i] && agents[i].name) || "unknown");
        const li = existingItems[i];
        if (!li || !li.dataset || li.dataset.agent !== expectedName || !li._rikaRefs) {
          canReconcile = false;
          break;
        }
      }
    }

    if (canReconcile) {
      for (let i = 0; i < agents.length; i += 1) {
        updateAgentRow(existingItems[i], agents[i], false);
      }
      return;
    }

    const activeNames = Object.create(null);
    for (let i = 0; i < agents.length; i += 1) {
      activeNames[String((agents[i] && agents[i].name) || "unknown")] = true;
    }
    const mapsToPrune = [openEditors, editorDrafts, openPickers, pickerQueries];
    for (let m = 0; m < mapsToPrune.length; m += 1) {
      const mapObj = mapsToPrune[m];
      const keys = Object.keys(mapObj);
      for (let k = 0; k < keys.length; k += 1) {
        if (!activeNames[keys[k]]) {
          delete mapObj[keys[k]];
        }
      }
    }
    renderedPickerKeys = Object.create(null);
    renderedEffortKeys = Object.create(null);

    clearChildren(list);
    for (let i = 0; i < agents.length; i += 1) {
      const agent = agents[i];
      const name = String((agent && agent.name) || "unknown");
      const li = buildAgentRow(name, agent);
      updateAgentRow(li, agent, true);
      list.appendChild(li);
    }
  }

  function isAgentActive(agent, state) {
    if (agent && typeof agent.is_running === "boolean") {
      return agent.is_running;
    }
    const roomStatus = String(
      (state && state.room && state.room.status) || ""
    ).toUpperCase();
    return roomStatus === "RUNNING";
  }

  function settleAgentActivity(agent, rec) {
    const status = String((agent && agent.status) || "READY").toUpperCase();
    if (status === "RATE_LIMITED" || (agent && agent.cooldown_until)) {
      return {
        activity: "cooldown",
        detail:
          agent && agent.cooldown_until
            ? "Cooldown until " + String(agent.cooldown_until)
            : "Rate limited",
        subActivity: "",
        settled: true,
      };
    }
    if (status === "ERROR" || status === "FAILED" || (agent && agent.last_error)) {
      return {
        activity: "error",
        detail: agent && agent.last_error ? String(agent.last_error) : "Error",
        subActivity: "",
        settled: true,
      };
    }
    if (agent && !agent.enabled) {
      return {
        activity: "idle",
        detail: "Disabled",
        subActivity: "",
        settled: true,
      };
    }
    if (rec && rec.activity === "error") {
      return {
        activity: "error",
        detail: rec.detail || "Turn failed",
        subActivity: "",
        settled: true,
      };
    }
    if (
      rec &&
      (rec.activity === "done" ||
        rec.activity === "thinking" ||
        rec.activity === "reading" ||
        rec.activity === "coding" ||
        rec.activity === "testing" ||
        rec.activity === "validating")
    ) {
      return {
        activity: "done",
        detail: rec.activity === "done" && rec.detail ? rec.detail : "Turn complete",
        subActivity: "",
        settled: true,
      };
    }
    return {
      activity: "idle",
      detail: "Idle",
      subActivity: "",
      settled: true,
    };
  }

  function reconcileActivityWithSnapshot(state) {
    const agents = Array.isArray(state && state.agents) ? state.agents : [];
    const activeNames = Object.create(null);

    for (let i = 0; i < agents.length; i += 1) {
      const agent = agents[i];
      const name = String((agent && agent.name) || "unknown");
      activeNames[name] = true;
      const active = isAgentActive(agent, state);
      const rec = liveActivity[name] || null;

      if (active) {
        if (!rec || rec.settled) {
          liveActivity[name] = {
            activity: agent && agent.active_command === "bakeoff" ? "coding" : "thinking",
            detail:
              agent && agent.active_command
                ? "Running " + String(agent.active_command)
                : "Working...",
            subActivity: "",
            settled: false,
          };
        }
      } else {
        liveActivity[name] = settleAgentActivity(agent, rec);
      }
    }

    const keys = Object.keys(liveActivity);
    for (let i = 0; i < keys.length; i += 1) {
      if (!activeNames[keys[i]]) {
        delete liveActivity[keys[i]];
      }
    }
  }

  function resolveStageActivity(agent, state, activityMap) {
    const name = String((agent && agent.name) || "unknown");
    const active = isAgentActive(agent, state);
    const rec = activityMap && activityMap[name] ? activityMap[name] : null;
    if (active) {
      if (rec && !rec.settled && rec.activity) {
        return {
          activity: rec.activity,
          detail: rec.detail || rec.activity,
          subActivity: rec.subActivity || "",
        };
      }
      return {
        activity: agent && agent.active_command === "bakeoff" ? "coding" : "thinking",
        detail:
          agent && agent.active_command
            ? "Running " + String(agent.active_command)
            : "Working...",
        subActivity: "",
      };
    }
    const settled = settleAgentActivity(agent, rec);
    return {
      activity: settled.activity,
      detail: settled.detail,
      subActivity: settled.subActivity,
    };
  }

  function deriveStageModel(snapshot, activityMap) {
    const state = snapshot && typeof snapshot === "object" ? snapshot : {};
    const room = state.room || {};
    const quorum = state.quorum || {};
    const agents = Array.isArray(state.agents) ? state.agents : [];
    const rounds = Array.isArray(state.rounds) ? state.rounds : [];
    const decisions = Array.isArray(state.decisions) ? state.decisions : [];
    const worktrees = Array.isArray(state.worktrees) ? state.worktrees : [];
    const latestRound = rounds.length > 0 ? rounds[rounds.length - 1] : null;

    const briefText = typeof state.brief_md === "string" ? state.brief_md : "";
    const briefLoaded = !isPlaceholderBrief(briefText);
    const briefPreview = briefLoaded
      ? briefText.trim().split(/\r?\n/)[0].slice(0, 72)
      : "No brief loaded.";

    const roomRunning = String(room.status || "").toUpperCase() === "RUNNING";
    const cards = [];
    let anyActive = false;
    for (let i = 0; i < agents.length; i += 1) {
      const agent = agents[i];
      const name = String((agent && agent.name) || "unknown");
      const active = isAgentActive(agent, state);
      const resolved = resolveStageActivity(agent, state, activityMap);
      const workActive = Boolean(ANIMATED_WORK_STATES[resolved.activity]);
      const faultActive =
        resolved.activity === "retrying" ||
        resolved.activity === "cooldown" ||
        (resolved.activity === "error" && (active || roomRunning));
      if (active || workActive) {
        anyActive = true;
      }
      cards.push({
        name: name,
        adapter: String((agent && agent.adapter) || name),
        enabled: Boolean(agent && agent.enabled),
        active: active,
        workActive: workActive,
        faultActive: faultActive,
        activity: resolved.activity,
        detail: resolved.detail,
        subActivity: resolved.subActivity,
        model:
          (agent && (agent.reported_model || agent.configured_model)) ||
          "CLI default",
        turns: resolveDisplayTurns(agent),
      });
    }

    let activeWorktrees = 0;
    for (let i = 0; i < worktrees.length; i += 1) {
      if (worktrees[i] && worktrees[i].status !== "CLEANED") {
        activeWorktrees += 1;
      }
    }

    return {
      brief: {
        loaded: briefLoaded,
        preview: briefPreview,
        phase: String(room.phase || "INIT"),
        round: Number(room.current_round || 0),
      },
      agents: cards,
      conduitActive: anyActive,
      gate: {
        phase: String(room.phase || "INIT"),
        status: String(room.status || "IDLE"),
        quorumText:
          String(quorum.effective_quorum !== undefined ? quorum.effective_quorum : 0) +
          " / " +
          String(quorum.min_quorum !== undefined ? quorum.min_quorum : 0),
        decisionsCount: decisions.length,
        latestRoundStatus: latestRound ? String(latestRound.status || "-") : "NONE",
        worktreesCount: activeWorktrees,
      },
    };
  }

  function buildMechaOrbSvg() {
    const svg = createSvgEl("svg");
    svg.setAttribute("class", "mecha-orb-svg");
    svg.setAttribute("viewBox", "0 0 120 120");
    svg.setAttribute("aria-hidden", "true");

    const frameG = createSvgEl("g");
    frameG.setAttribute("class", "orb-frame");
    const outerCircle = createSvgEl("circle");
    outerCircle.setAttribute("class", "orb-outer-ring");
    outerCircle.setAttribute("cx", "60");
    outerCircle.setAttribute("cy", "64");
    outerCircle.setAttribute("r", "42");
    frameG.appendChild(outerCircle);
    svg.appendChild(frameG);

    const scanRing = createSvgEl("circle");
    scanRing.setAttribute("class", "rika-anim orb-scan-ring");
    scanRing.setAttribute("cx", "60");
    scanRing.setAttribute("cy", "64");
    scanRing.setAttribute("r", "46");
    svg.appendChild(scanRing);

    const critiqueG = createSvgEl("g");
    critiqueG.setAttribute("class", "orb-layer-critique");
    const churnArcsG = createSvgEl("g");
    churnArcsG.setAttribute("class", "rika-anim orb-churn-arcs");
    const churnCyan = createSvgEl("path");
    churnCyan.setAttribute("class", "orb-churn-arc orb-churn-cyan");
    churnCyan.setAttribute("d", "M 30 64 A 30 30 0 0 1 60 34");
    churnArcsG.appendChild(churnCyan);
    const churnViolet = createSvgEl("path");
    churnViolet.setAttribute("class", "orb-churn-arc orb-churn-violet");
    churnViolet.setAttribute("d", "M 90 64 A 30 30 0 0 1 60 94");
    churnArcsG.appendChild(churnViolet);
    critiqueG.appendChild(churnArcsG);

    const critiqueReticle = createSvgEl("circle");
    critiqueReticle.setAttribute("class", "rika-anim orb-critique-reticle");
    critiqueReticle.setAttribute("cx", "60");
    critiqueReticle.setAttribute("cy", "64");
    critiqueReticle.setAttribute("r", "32");
    critiqueG.appendChild(critiqueReticle);

    const loopRadar = createSvgEl("circle");
    loopRadar.setAttribute("class", "rika-anim orb-loop-radar");
    loopRadar.setAttribute("cx", "60");
    loopRadar.setAttribute("cy", "64");
    loopRadar.setAttribute("r", "34");
    critiqueG.appendChild(loopRadar);
    svg.appendChild(critiqueG);

    const forgeG = createSvgEl("g");
    forgeG.setAttribute("class", "orb-layer-forge");
    const forgeAura = createSvgEl("circle");
    forgeAura.setAttribute("class", "rika-anim orb-forge-aura");
    forgeAura.setAttribute("cx", "60");
    forgeAura.setAttribute("cy", "64");
    forgeAura.setAttribute("r", "40");
    forgeG.appendChild(forgeAura);

    const verifyRing = createSvgEl("circle");
    verifyRing.setAttribute("class", "rika-anim orb-verify-ring");
    verifyRing.setAttribute("cx", "60");
    verifyRing.setAttribute("cy", "64");
    verifyRing.setAttribute("r", "45");
    forgeG.appendChild(verifyRing);

    const fumeSpecs = [
      ["rika-anim orb-fume orb-fume-1", "M 44 30 Q 40 22 45 15 T 43 5"],
      ["rika-anim orb-fume orb-fume-2", "M 60 28 Q 64 20 59 12 T 61 4"],
      ["rika-anim orb-fume orb-fume-3", "M 76 31 Q 72 23 77 15 T 75 6"],
    ];
    for (let i = 0; i < fumeSpecs.length; i += 1) {
      const fume = createSvgEl("path");
      fume.setAttribute("class", fumeSpecs[i][0]);
      fume.setAttribute("d", fumeSpecs[i][1]);
      forgeG.appendChild(fume);
    }
    svg.appendChild(forgeG);

    const faultG = createSvgEl("g");
    faultG.setAttribute("class", "orb-layer-fault");
    const smokeSpecs = [
      ["rika-anim orb-smoke orb-smoke-1", "M 42 29 C 38 23 47 18 41 11 C 38 8 43 7 45 8"],
      ["rika-anim orb-smoke orb-smoke-2", "M 60 27 C 64 21 56 15 62 9 C 64 7 59 7 58 8"],
      ["rika-anim orb-smoke orb-smoke-3", "M 78 30 C 82 23 73 17 79 10 C 81 8 76 7 75 9"],
    ];
    for (let i = 0; i < smokeSpecs.length; i += 1) {
      const smoke = createSvgEl("path");
      smoke.setAttribute("class", smokeSpecs[i][0]);
      smoke.setAttribute("d", smokeSpecs[i][1]);
      faultG.appendChild(smoke);
    }
    const spark = createSvgEl("path");
    spark.setAttribute("class", "rika-anim orb-spark");
    spark.setAttribute("d", "M 88 32 L 94 26 L 91 34 L 98 29");
    faultG.appendChild(spark);
    svg.appendChild(faultG);

    const orbitG = createSvgEl("g");
    orbitG.setAttribute("class", "rika-anim rika-anim-orbit");
    const orbitArc = createSvgEl("circle");
    orbitArc.setAttribute("class", "orb-orbit-arc");
    orbitArc.setAttribute("cx", "60");
    orbitArc.setAttribute("cy", "64");
    orbitArc.setAttribute("r", "36");
    orbitG.appendChild(orbitArc);
    const satDot = createSvgEl("circle");
    satDot.setAttribute("class", "orb-satellite");
    satDot.setAttribute("cx", "60");
    satDot.setAttribute("cy", "28");
    satDot.setAttribute("r", "3.5");
    orbitG.appendChild(satDot);
    svg.appendChild(orbitG);

    const ringG = createSvgEl("g");
    ringG.setAttribute("class", "rika-anim rika-anim-ring");
    const innerRing = createSvgEl("circle");
    innerRing.setAttribute("class", "orb-inner-ring");
    innerRing.setAttribute("cx", "60");
    innerRing.setAttribute("cy", "64");
    innerRing.setAttribute("r", "26");
    ringG.appendChild(innerRing);
    svg.appendChild(ringG);

    const pulseG = createSvgEl("g");
    pulseG.setAttribute("class", "rika-anim rika-anim-pulse");
    const coreGlow = createSvgEl("circle");
    coreGlow.setAttribute("class", "orb-core-glow");
    coreGlow.setAttribute("cx", "60");
    coreGlow.setAttribute("cy", "64");
    coreGlow.setAttribute("r", "16");
    pulseG.appendChild(coreGlow);
    const coreNode = createSvgEl("circle");
    coreNode.setAttribute("class", "orb-core-node");
    coreNode.setAttribute("cx", "60");
    coreNode.setAttribute("cy", "64");
    coreNode.setAttribute("r", "6");
    pulseG.appendChild(coreNode);
    svg.appendChild(pulseG);

    return svg;
  }

  function buildConduitNode() {
    const wrap = document.createElement("div");
    wrap.className = "stage-conduit";
    wrap.setAttribute("aria-hidden", "true");

    const svg = createSvgEl("svg");
    svg.setAttribute("class", "stage-conduit-svg");
    svg.setAttribute("viewBox", "0 0 28 24");

    const track = createSvgEl("line");
    track.setAttribute("class", "conduit-track");
    track.setAttribute("x1", "2");
    track.setAttribute("y1", "12");
    track.setAttribute("x2", "26");
    track.setAttribute("y2", "12");
    svg.appendChild(track);

    const pulse = createSvgEl("line");
    pulse.setAttribute("class", "rika-anim conduit-pulse");
    pulse.setAttribute("x1", "4");
    pulse.setAttribute("y1", "12");
    pulse.setAttribute("x2", "24");
    pulse.setAttribute("y2", "12");
    svg.appendChild(pulse);

    const packet = createSvgEl("circle");
    packet.setAttribute("class", "rika-anim conduit-packet");
    packet.setAttribute("cx", "6");
    packet.setAttribute("cy", "12");
    packet.setAttribute("r", "2.5");
    svg.appendChild(packet);

    wrap.appendChild(svg);
    return wrap;
  }

  function buildStageCard(card) {
    const article = document.createElement("article");
    article.className =
      "cyber-card state-" +
      card.activity +
      (card.workActive ? " card-active" : "") +
      (card.faultActive ? " card-fault-active" : "");
    article.dataset.agent = card.name;
    article.setAttribute("data-agent", card.name);

    const header = document.createElement("div");
    header.className = "cyber-card-header";
    const nameEl = document.createElement("span");
    nameEl.className = "cyber-card-name";
    nameEl.textContent = card.name;
    header.appendChild(nameEl);

    const statePill = document.createElement("span");
    statePill.className = "cyber-card-state-pill";
    statePill.textContent = card.activity.toUpperCase();
    header.appendChild(statePill);
    article.appendChild(header);

    article.appendChild(buildMechaOrbSvg());

    const tickerEl = document.createElement("div");
    tickerEl.className = "stage-activity-ticker";
    tickerEl.textContent = card.detail || card.activity;
    article.appendChild(tickerEl);

    const footer = document.createElement("div");
    footer.className = "cyber-card-footer";
    const modelMeta = document.createElement("span");
    modelMeta.className = "stage-model-meta";
    modelMeta.textContent = card.model + " | t:" + String(card.turns);
    footer.appendChild(modelMeta);

    const subBadge = document.createElement("span");
    subBadge.className = "badge badge-neutral stage-sub-badge";
    if (card.subActivity) {
      subBadge.textContent = card.subActivity;
    } else {
      subBadge.classList.add("hidden");
    }
    footer.appendChild(subBadge);
    article.appendChild(footer);

    article._stageRefs = {
      statePill: statePill,
      tickerEl: tickerEl,
      modelMeta: modelMeta,
      subBadge: subBadge,
    };

    return article;
  }

  function updateStageCard(article, card) {
    article.className =
      "cyber-card state-" +
      card.activity +
      (card.workActive ? " card-active" : "") +
      (card.faultActive ? " card-fault-active" : "");
    const refs = article._stageRefs;
    refs.statePill.textContent = card.activity.toUpperCase();
    refs.tickerEl.textContent = card.detail || card.activity;
    refs.modelMeta.textContent = card.model + " | t:" + String(card.turns);
    if (card.subActivity) {
      refs.subBadge.textContent = card.subActivity;
      refs.subBadge.classList.remove("hidden");
    } else {
      refs.subBadge.textContent = "";
      refs.subBadge.classList.add("hidden");
    }
  }

  function renderStage(snapshot) {
    const stageEl = byId("cyber-dojo-stage");
    if (!stageEl) {
      return;
    }
    const model = deriveStageModel(snapshot, liveActivity);
    const phase = normalizeStagePhase(model.brief.phase);
    const phaseClass = "phase-" + phase.toLowerCase();
    stageEl.className = "cyber-dojo-stage " + phaseClass;
    const phaseBanner = byId("stage-phase-banner");
    if (phaseBanner) {
      phaseBanner.className = "stage-phase-banner " + phaseClass;
      phaseBanner.textContent = PHASE_BANNER_COPY[phase];
    }
    const agentSignature = model.agents
      .map(function (c) {
        return c.name;
      })
      .join(",");

    if (
      stageEl._stageRefs &&
      stageEl._stageSignature === agentSignature
    ) {
      const refs = stageEl._stageRefs;
      refs.briefMeta.textContent =
        model.brief.phase + " | r" + String(model.brief.round);
      refs.briefSub.textContent = model.brief.preview;
      refs.conduit1.classList.toggle("conduit-active", model.conduitActive);
      refs.conduit2.classList.toggle("conduit-active", model.conduitActive);
      for (let i = 0; i < model.agents.length; i += 1) {
        updateStageCard(refs.cards[i], model.agents[i]);
      }
      refs.gateMeta.textContent =
        model.gate.phase + " / " + model.gate.status;
      refs.gateSub.textContent =
        "Quorum " +
        model.gate.quorumText +
        " | D:" +
        String(model.gate.decisionsCount) +
        " | WT:" +
        String(model.gate.worktreesCount);
      return;
    }

    clearChildren(stageEl);
    stageEl._stageSignature = agentSignature;

    const briefNode = document.createElement("article");
    briefNode.className = "stage-node stage-brief";
    const briefTitle = document.createElement("h3");
    briefTitle.className = "stage-node-title";
    briefTitle.textContent = "Task Brief";
    const briefMeta = document.createElement("div");
    briefMeta.className = "stage-node-meta";
    briefMeta.textContent =
      model.brief.phase + " | r" + String(model.brief.round);
    const briefSub = document.createElement("div");
    briefSub.className = "stage-node-sub";
    briefSub.textContent = model.brief.preview;
    briefNode.appendChild(briefTitle);
    briefNode.appendChild(briefMeta);
    briefNode.appendChild(briefSub);

    const conduit1 = buildConduitNode();
    conduit1.classList.toggle("conduit-active", model.conduitActive);

    const cardsGrid = document.createElement("div");
    cardsGrid.className = "stage-cards-grid";
    const cardEls = [];
    if (model.agents.length === 0) {
      const emptyCard = document.createElement("div");
      emptyCard.className = "empty-note";
      emptyCard.textContent = "No agents configured.";
      cardsGrid.appendChild(emptyCard);
    } else {
      for (let i = 0; i < model.agents.length; i += 1) {
        const cardEl = buildStageCard(model.agents[i]);
        cardEls.push(cardEl);
        cardsGrid.appendChild(cardEl);
      }
    }

    const conduit2 = buildConduitNode();
    conduit2.classList.toggle("conduit-active", model.conduitActive);

    const gateNode = document.createElement("article");
    gateNode.className = "stage-node stage-gate";
    const gateTitle = document.createElement("h3");
    gateTitle.className = "stage-node-title";
    gateTitle.textContent = "Delta / Gate";
    const gateMeta = document.createElement("div");
    gateMeta.className = "stage-node-meta";
    gateMeta.textContent = model.gate.phase + " / " + model.gate.status;
    const gateSub = document.createElement("div");
    gateSub.className = "stage-node-sub";
    gateSub.textContent =
      "Quorum " +
      model.gate.quorumText +
      " | D:" +
      String(model.gate.decisionsCount) +
      " | WT:" +
      String(model.gate.worktreesCount);
    gateNode.appendChild(gateTitle);
    gateNode.appendChild(gateMeta);
    gateNode.appendChild(gateSub);

    stageEl.appendChild(briefNode);
    stageEl.appendChild(conduit1);
    stageEl.appendChild(cardsGrid);
    stageEl.appendChild(conduit2);
    stageEl.appendChild(gateNode);

    stageEl._stageRefs = {
      briefMeta: briefMeta,
      briefSub: briefSub,
      conduit1: conduit1,
      conduit2: conduit2,
      cards: cardEls,
      gateMeta: gateMeta,
      gateSub: gateSub,
    };
  }

  function renderBrief(briefMd) {
    const pre = byId("brief-content");
    if (!pre) {
      return;
    }
    if (isPlaceholderBrief(briefMd)) {
      pre.textContent = "No brief loaded.";
      return;
    }
    pre.textContent = briefMd;
  }

  function renderDecisions(decisions, decisionsMd) {
    const list = byId("decisions-list");
    const mdPre = byId("decisions-md-view");
    clearChildren(list);

    mdPre.textContent =
      typeof decisionsMd === "string" && decisionsMd.trim()
        ? decisionsMd
        : "No locked decisions markdown.";

    list.classList.toggle("hidden", showDecisionsMarkdown);
    mdPre.classList.toggle("hidden", !showDecisionsMarkdown);

    if (!Array.isArray(decisions) || decisions.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No locked decisions yet.";
      list.appendChild(empty);
      return;
    }

    for (let i = 0; i < decisions.length; i += 1) {
      const d = decisions[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent = "D-" + String(d.id) + ": " + String(d.title || "");
      row.appendChild(title);

      if (d.supersedes_id !== null && d.supersedes_id !== undefined) {
        row.appendChild(
          makeBadge("supersedes D-" + String(d.supersedes_id), "badge-warn")
        );
      }
      li.appendChild(row);

      if (d.body) {
        const body = document.createElement("div");
        body.className = "list-item-body";
        body.textContent = String(d.body);
        li.appendChild(body);
      }

      if (d.locked_at) {
        const meta = document.createElement("div");
        meta.className = "list-item-meta";
        meta.textContent = "locked_at: " + String(d.locked_at);
        li.appendChild(meta);
      }

      list.appendChild(li);
    }
  }

  function renderRounds(rounds) {
    const list = byId("rounds-list");
    clearChildren(list);
    if (!Array.isArray(rounds) || rounds.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No rounds executed yet.";
      list.appendChild(empty);
      return;
    }

    for (let i = rounds.length - 1; i >= 0; i -= 1) {
      const r = rounds[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent =
        "Round " +
        String(r.round_no) +
        " (" +
        String(r.mode || "-") +
        ", attempt " +
        String(r.attempt_no || 1) +
        ")";
      row.appendChild(title);
      row.appendChild(
        makeBadge(String(r.status || "-"), statusBadgeVariant(r.status))
      );
      li.appendChild(row);

      const meta = document.createElement("div");
      meta.className = "list-item-meta";
      meta.textContent =
        "succeeded: " +
        String(r.succeeded_count !== undefined ? r.succeeded_count : 0) +
        " / quorum " +
        String(r.quorum_required !== undefined ? r.quorum_required : 0);
      li.appendChild(meta);

      list.appendChild(li);
    }
  }

  function renderEvents(events) {
    const list = byId("events-list");
    clearChildren(list);
    if (!Array.isArray(events) || events.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No events recorded yet.";
      list.appendChild(empty);
      return;
    }

    const start = Math.max(0, events.length - 40);
    for (let i = events.length - 1; i >= start; i -= 1) {
      const ev = events[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent =
        "#" +
        String(ev.seq) +
        " [" +
        String(ev.type || "EVENT") +
        "] " +
        String(ev.author || "-");
      row.appendChild(title);

      const metaBadge = makeBadge("r" + String(ev.round_no || 0), "badge-neutral");
      row.appendChild(metaBadge);
      li.appendChild(row);

      if (ev.summary_md) {
        const body = document.createElement("div");
        body.className = "list-item-body";
        body.textContent = String(ev.summary_md);
        li.appendChild(body);
      }

      const meta = document.createElement("div");
      meta.className = "list-item-meta";
      const parts = [];
      if (ev.exit_code !== null && ev.exit_code !== undefined) {
        parts.push("exit=" + String(ev.exit_code));
      }
      if (ev.duration_ms !== null && ev.duration_ms !== undefined) {
        parts.push(String(ev.duration_ms) + "ms");
      }
      if (ev.created_at) {
        parts.push(String(ev.created_at));
      }
      meta.textContent = parts.join(" | ");
      if (parts.length > 0) {
        li.appendChild(meta);
      }

      list.appendChild(li);
    }
  }

  function renderArtifacts(artifacts) {
    const list = byId("artifacts-list");
    clearChildren(list);
    if (!Array.isArray(artifacts) || artifacts.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No artifacts available.";
      list.appendChild(empty);
      return;
    }

    for (let i = artifacts.length - 1; i >= 0; i -= 1) {
      const art = artifacts[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const label = document.createElement("span");
      label.className = "list-item-title";
      label.textContent =
        "r" + String(art.round_no) + " / " + String(art.agent_name);
      row.appendChild(label);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-small btn-secondary";
      btn.textContent = "Inspect";
      btn.addEventListener("click", function () {
        loadArtifact(art.round_no, art.agent_name);
      });
      row.appendChild(btn);
      li.appendChild(row);

      if (art.path) {
        const meta = document.createElement("div");
        meta.className = "list-item-meta";
        meta.textContent = String(art.path);
        li.appendChild(meta);
      }

      list.appendChild(li);
    }
  }

  function renderWorktrees(worktrees) {
    const list = byId("worktrees-list");
    clearChildren(list);
    if (!Array.isArray(worktrees) || worktrees.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No worktrees recorded.";
      list.appendChild(empty);
      return;
    }

    for (let i = worktrees.length - 1; i >= 0; i -= 1) {
      const wt = worktrees[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent =
        "#" +
        String(wt.id) +
        " " +
        String(wt.agent_name || "-") +
        " (" +
        String(wt.run_id || "-") +
        ")";
      row.appendChild(title);
      row.appendChild(
        makeBadge(String(wt.status || "-"), statusBadgeVariant(wt.status))
      );
      li.appendChild(row);

      if (wt.branch_name) {
        const meta = document.createElement("div");
        meta.className = "list-item-meta";
        meta.textContent = String(wt.branch_name);
        li.appendChild(meta);
      }

      if (wt.check_summary) {
        const summary = document.createElement("div");
        summary.className = "list-item-meta";
        summary.textContent =
          "check(" +
          String(
            wt.check_exit_code !== null && wt.check_exit_code !== undefined
              ? wt.check_exit_code
              : "-"
          ) +
          "): " +
          String(wt.check_summary);
        li.appendChild(summary);
      }

      if (wt.has_diff) {
        const btnRow = document.createElement("div");
        btnRow.className = "list-item-row";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-small btn-secondary";
        btn.textContent = "View Diff";
        btn.addEventListener("click", function () {
          loadWorktreeDiff(wt.id, wt.agent_name, wt.run_id);
        });
        btnRow.appendChild(btn);
        li.appendChild(btnRow);
      }

      list.appendChild(li);
    }
  }

  function applySnapshot(state) {
    if (!state || typeof state !== "object") {
      return;
    }
    lastSnapshot = state;
    reconcileActivityWithSnapshot(state);
    renderRoomState(state);
    renderAgents(state.agents);
    renderStage(state);
    renderBrief(state.brief_md);
    renderDecisions(state.decisions, state.decisions_md);
    renderRounds(state.rounds);
    renderEvents(state.events);
    renderArtifacts(state.artifacts);
    renderWorktrees(state.worktrees);
    updateActionAvailability(state);
  }

  function findAgentInSnapshot(name) {
    if (!lastSnapshot || !Array.isArray(lastSnapshot.agents)) {
      return null;
    }
    for (let i = 0; i < lastSnapshot.agents.length; i += 1) {
      if (lastSnapshot.agents[i] && lastSnapshot.agents[i].name === name) {
        return lastSnapshot.agents[i];
      }
    }
    return null;
  }

  function handleStreamTelemetry(entry) {
    if (!entry || typeof entry !== "object") {
      return;
    }
    const name = entry.agent_name ? String(entry.agent_name) : "";
    if (!name) {
      return;
    }
    const agent = findAgentInSnapshot(name);
    const active = isAgentActive(agent, lastSnapshot);
    if (entry.replay === true && !active) {
      return;
    }
    if (typeof entry.activity === "string" && entry.activity.trim()) {
      liveActivity[name] = {
        activity: entry.activity.trim(),
        detail: typeof entry.detail === "string" ? entry.detail : "",
        subActivity:
          typeof entry.sub_activity === "string" ? entry.sub_activity : "",
        settled: false,
      };
      if (lastSnapshot) {
        renderStage(lastSnapshot);
      }
    }
  }

  function appendStreamLine(entry) {
    const feed = byId("sse-stream-feed");
    if (!feed) {
      return;
    }
    const line = document.createElement("div");
    line.className = "stream-line";
    if (entry && entry.kind === "stderr") {
      line.classList.add("stream-line-stderr");
    }

    if (entry && typeof entry === "object") {
      const ts = entry.timestamp ? "[" + String(entry.timestamp) + "] " : "";
      const who = entry.agent_name ? String(entry.agent_name) : "stream";
      const kind = entry.kind ? " (" + String(entry.kind) + ")" : "";
      const body =
        entry.text !== undefined ? String(entry.text) : JSON.stringify(entry);
      line.textContent = ts + who + kind + ": " + body;
    } else {
      line.textContent = String(entry || "");
    }

    feed.appendChild(line);
    while (feed.childNodes.length > MAX_STREAM_LINES) {
      feed.removeChild(feed.firstChild);
    }
    feed.scrollTop = feed.scrollHeight;
  }

  async function fetchInspectorText(url, title) {
    const seq = ++inspectorSeq;
    const titleEl = byId("inspector-title");
    const outputEl = byId("inspector-output");
    titleEl.textContent = title;
    outputEl.textContent = "Loading...";

    try {
      const resp = await fetch(url, {
        method: "GET",
        credentials: "same-origin",
      });
      const text = await resp.text();
      if (seq !== inspectorSeq) {
        return;
      }
      if (!resp.ok) {
        outputEl.textContent = "Error (" + String(resp.status) + "): " + text;
        return;
      }
      outputEl.textContent = text || "(empty)";
    } catch (err) {
      if (seq !== inspectorSeq) {
        return;
      }
      outputEl.textContent = "Failed to load: " + String(err);
    }
  }

  function loadArtifact(roundNo, agentName) {
    const safeRound = encodeURIComponent(String(roundNo));
    const safeAgent = encodeURIComponent(String(agentName));
    fetchInspectorText(
      "/api/artifacts/" + safeRound + "/" + safeAgent,
      "Artifact: r" + String(roundNo) + "_" + String(agentName) + ".md"
    );
  }

  function loadWorktreeDiff(worktreeId, agentName, runId) {
    const safeId = encodeURIComponent(String(worktreeId));
    fetchInspectorText(
      "/api/worktrees/" + safeId + "/diff",
      "Diff: #" +
        String(worktreeId) +
        " " +
        String(agentName || "") +
        " (" +
        String(runId || "") +
        ")"
    );
  }

  function updateDiscoverButtonState() {
    const btn = byId("detect-models-btn");
    if (!btn) {
      return;
    }
    btn.disabled = discoverInFlight;
    btn.textContent = discoverInFlight ? "Detecting..." : "Detect Models";
  }

  async function discoverModels(options) {
    const opts = options || {};
    const refresh = Boolean(opts.refresh);
    const cacheOnly = Boolean(opts.cacheOnly);
    const silent = Boolean(opts.silent);
    const background = Boolean(opts.background);

    if (background && (swrInFlight || discoverInFlight)) {
      return false;
    }
    if (!cacheOnly && !background && discoverInFlight) {
      return false;
    }

    const seq = ++discoverySeq;
    if (background) {
      swrInFlight = true;
    } else if (!cacheOnly) {
      discoverInFlight = true;
      updateDiscoverButtonState();
    }
    if (!silent) {
      setFeedback("Detecting agent models...", "info");
    }

    try {
      const payload = cacheOnly ? { cache_only: true } : { refresh: refresh };
      const resp = await fetch("/api/models/discover", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
      });
      let data = null;
      try {
        data = await resp.json();
      } catch (parseErr) {
        data = null;
      }

      if (!resp.ok) {
        if (!silent) {
          const msg =
            data && data.error
              ? String(data.error)
              : "HTTP " + String(resp.status);
          setFeedback(
            "Model discovery failed (" + String(resp.status) + "): " + msg,
            "err"
          );
        }
        return false;
      }

      if (cacheOnly) {
        if (seq !== discoverySeq || hasLiveDiscovery || discoverInFlight) {
          return true;
        }
        updateModelCacheBadge(data);
        if (
          data &&
          data.cached &&
          data.agents &&
          typeof data.agents === "object"
        ) {
          discoveredModels = data.agents;
          if (lastSnapshot && Array.isArray(lastSnapshot.agents)) {
            renderAgents(lastSnapshot.agents);
            renderStage(lastSnapshot);
          }
          if (data.stale === true && !swrInFlight && !discoverInFlight) {
            discoverModels({
              refresh: false,
              cacheOnly: false,
              silent: true,
              background: true,
            });
          }
        }
        return true;
      }

      if (seq !== discoverySeq) {
        return true;
      }

      hasLiveDiscovery = true;
      if (data && data.agents && typeof data.agents === "object") {
        discoveredModels = data.agents;
      } else {
        discoveredModels = Object.create(null);
      }
      updateModelCacheBadge(data);
      if (lastSnapshot && Array.isArray(lastSnapshot.agents)) {
        renderAgents(lastSnapshot.agents);
        renderStage(lastSnapshot);
      }
      if (!silent) {
        setFeedback("Model discovery completed.", "ok");
      }
      return true;
    } catch (err) {
      if (!silent) {
        setFeedback("Model discovery error: " + String(err), "err");
      }
      return false;
    } finally {
      if (background) {
        swrInFlight = false;
      } else if (!cacheOnly) {
        discoverInFlight = false;
        updateDiscoverButtonState();
      }
    }
  }

  async function fetchState() {
    try {
      const resp = await fetch("/api/state", {
        method: "GET",
        credentials: "same-origin",
      });
      const data = await resp.json();
      if (!resp.ok) {
        setFeedback(
          "State refresh failed: " + String((data && data.error) || resp.status),
          "err"
        );
        return false;
      }
      applySnapshot(data);
      return true;
    } catch (err) {
      setFeedback("State refresh error: " + String(err), "err");
      return false;
    }
  }

  async function postAction(endpoint, label, payload) {
    if (actionInFlight) {
      return false;
    }
    setActionsDisabled(true);
    setFeedback("Running " + label + "...", "info");

    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload || {}),
      });
      let data = null;
      try {
        data = await resp.json();
      } catch (parseErr) {
        data = null;
      }

      if (!resp.ok) {
        const msg =
          data && data.error
            ? String(data.error)
            : "HTTP " + String(resp.status);
        setFeedback(label + " failed (" + String(resp.status) + "): " + msg, "err");
        return false;
      }

      const feedback = formatActionFeedback(endpoint, label, data);
      setFeedback(feedback.text, feedback.kind);
      await fetchState();
      return true;
    } catch (err) {
      setFeedback(label + " error: " + String(err), "err");
      return false;
    } finally {
      setActionsDisabled(false);
    }
  }

  function connectSse() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    setSseStatus("SSE: Connecting", "badge-warn");

    const source = new EventSource("/api/stream");
    eventSource = source;

    source.onopen = function () {
      setSseStatus("SSE: Connected", "badge-ok");
    };

    source.addEventListener("snapshot", function (event) {
      setSseStatus("SSE: Connected", "badge-ok");
      try {
        const parsed = JSON.parse(event.data);
        applySnapshot(parsed);
      } catch (err) {
        setFeedback("Invalid snapshot event: " + String(err), "err");
      }
    });

    source.addEventListener("stream", function (event) {
      setSseStatus("SSE: Connected", "badge-ok");
      try {
        const parsed = JSON.parse(event.data);
        appendStreamLine(parsed);
        handleStreamTelemetry(parsed);
      } catch (err) {
        appendStreamLine({ kind: "stdout", text: event.data });
      }
    });

    source.addEventListener("heartbeat", function () {
      setSseStatus("SSE: Connected", "badge-ok");
      const hb = byId("heartbeat-meta");
      if (hb) {
        hb.textContent = "Heartbeat " + new Date().toLocaleTimeString();
      }
    });

    source.addEventListener("error", function (event) {
      if (event && event.data) {
        try {
          const parsed = JSON.parse(event.data);
          if (parsed && parsed.error) {
            setFeedback("Stream error: " + String(parsed.error), "err");
          }
        } catch (ignore) {
          // Standard EventSource reconnect error has no data.
        }
      }
      if (source.readyState === EventSource.CLOSED) {
        setSseStatus("SSE: Disconnected", "badge-err");
      } else {
        setSseStatus("SSE: Reconnecting", "badge-warn");
      }
    });
  }

  function getStudioTabs() {
    const queried = document.querySelectorAll('[role="tab"]');
    if (queried && queried.length > 0) {
      return Array.prototype.slice.call(queried);
    }
    const fallbackIds = [
      "tab-artifacts",
      "tab-bakeoff",
      "tab-decisions",
      "tab-history",
      "tab-brief",
    ];
    const out = [];
    for (let i = 0; i < fallbackIds.length; i += 1) {
      const el = byId(fallbackIds[i]);
      if (el) {
        out.push(el);
      }
    }
    return out;
  }

  function activateTab(tabId, moveFocus) {
    const tabs = getStudioTabs();
    if (tabs.length === 0) {
      return;
    }
    let targetTab = null;
    for (let i = 0; i < tabs.length; i += 1) {
      const tab = tabs[i];
      const selected = tab.id === tabId;
      tab.setAttribute("aria-selected", selected ? "true" : "false");
      tab.setAttribute("tabindex", selected ? "0" : "-1");
      tab.tabIndex = selected ? 0 : -1;
      const panelId =
        (typeof tab.getAttribute === "function" && tab.getAttribute("aria-controls")) ||
        String(tab.id || "").replace(/^tab-/, "panel-");
      const panel = panelId ? byId(panelId) : null;
      if (panel) {
        panel.classList.toggle("hidden", !selected);
        if (selected) {
          panel.setAttribute("tabindex", "0");
        } else if (typeof panel.removeAttribute === "function") {
          panel.removeAttribute("tabindex");
        }
      }
      if (selected) {
        targetTab = tab;
      }
    }
    if (targetTab) {
      if (typeof targetTab.scrollIntoView === "function") {
        targetTab.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
      if (moveFocus) {
        focusEl(targetTab);
      }
    }
  }

  function bindTabs() {
    const tabs = getStudioTabs();
    for (let i = 0; i < tabs.length; i += 1) {
      (function (tab, idx) {
        tab.addEventListener("click", function () {
          activateTab(tab.id, false);
        });
        tab.addEventListener("keydown", function (event) {
          if (!event || !event.key) {
            return;
          }
          let nextIdx = -1;
          if (event.key === "ArrowRight") {
            nextIdx = (idx + 1) % tabs.length;
          } else if (event.key === "ArrowLeft") {
            nextIdx = (idx - 1 + tabs.length) % tabs.length;
          } else if (event.key === "Home") {
            nextIdx = 0;
          } else if (event.key === "End") {
            nextIdx = tabs.length - 1;
          }
          if (nextIdx >= 0) {
            if (typeof event.preventDefault === "function") {
              event.preventDefault();
            }
            activateTab(tabs[nextIdx].id, true);
          }
        });
      })(tabs[i], i);
    }
  }

  function bindGlobalPopoverDismissal() {
    document.addEventListener("click", function (event) {
      const target = event ? event.target : null;
      const openNames = Object.keys(openEditors);
      for (let i = 0; i < openNames.length; i += 1) {
        const name = openNames[i];
        if (savingAgents[name]) {
          continue;
        }
        const li = findLiveAgentRow(name);
        if (!li || !li._rikaRefs) {
          delete openEditors[name];
          delete editorDrafts[name];
          delete openPickers[name];
          delete pickerQueries[name];
          continue;
        }
        const refs = li._rikaRefs;
        const insidePopover = containsEl(refs.popoverEl, target);
        const onConfigure = containsEl(refs.configureBtn, target);
        if (!insidePopover && !onConfigure) {
          closeAgentEditor(name, li);
        } else if (
          insidePopover &&
          openPickers[name] &&
          !containsEl(refs.pickerWrap, target)
        ) {
          delete openPickers[name];
          delete pickerQueries[name];
          const draft = editorDrafts[name] || snapshotDraftForAgent(name, li._rikaAgent);
          syncModelPicker(name, li, li._rikaAgent, String(draft.model || ""));
        }
      }
    });

    document.addEventListener("keydown", function (event) {
      if (!event || event.key !== "Escape") {
        return;
      }
      const openNames = Object.keys(openEditors);
      for (let i = 0; i < openNames.length; i += 1) {
        const name = openNames[i];
        const li = findLiveAgentRow(name);
        if (openPickers[name]) {
          delete openPickers[name];
          delete pickerQueries[name];
          if (li && li._rikaAgent) {
            updateAgentRow(li, li._rikaAgent, true);
          }
          if (li && li._rikaRefs) {
            focusEl(li._rikaRefs.modelTriggerBtn);
          }
          if (typeof event.preventDefault === "function") {
            event.preventDefault();
          }
          return;
        }
        if (!savingAgents[name]) {
          closeAgentEditor(name, li);
          if (li && li._rikaRefs) {
            focusEl(li._rikaRefs.configureBtn);
          }
          if (typeof event.preventDefault === "function") {
            event.preventDefault();
          }
          return;
        }
      }
    });
  }

  function syncMotionButton() {
    const btn = byId("motion-toggle-btn");
    if (document.body && document.body.classList) {
      document.body.classList.toggle("motion-paused", motionPaused);
    }
    if (btn) {
      btn.textContent = motionPaused ? "Play Motion" : "Pause Motion";
    }
  }

  function bindUiHandlers() {
    const motionBtn = byId("motion-toggle-btn");
    if (motionBtn) {
      motionBtn.addEventListener("click", function () {
        motionPaused = !motionPaused;
        syncMotionButton();
      });
    }

    const detectBtn = byId("detect-models-btn");
    if (detectBtn) {
      detectBtn.addEventListener("click", function () {
        discoverModels({ refresh: true, cacheOnly: false, silent: false });
      });
    }

    byId("refresh-state-btn").addEventListener("click", function () {
      fetchState();
    });

    byId("toggle-decisions-view-btn").addEventListener("click", function () {
      showDecisionsMarkdown = !showDecisionsMarkdown;
      byId("toggle-decisions-view-btn").textContent = showDecisionsMarkdown
        ? "Show List"
        : "Show Markdown";
      if (lastSnapshot) {
        renderDecisions(lastSnapshot.decisions, lastSnapshot.decisions_md);
      }
    });

    byId("clear-stream-btn").addEventListener("click", function () {
      clearChildren(byId("sse-stream-feed"));
    });

    byId("inspector-clear-btn").addEventListener("click", function () {
      inspectorSeq += 1;
      byId("inspector-title").textContent = "Inspector";
      byId("inspector-output").textContent =
        "Select an artifact or worktree diff to inspect.";
    });

    byId("council-form").addEventListener("submit", async function (event) {
      event.preventDefault();
      if (actionInFlight || councilPrecheckInFlight) {
        return;
      }
      const taskInput = byId("council-task");
      const rawTask = String(taskInput.value || "").trim();
      const allowPartial = Boolean(byId("council-allow-partial").checked);

      if (!rawTask && (!lastSnapshot || isPlaceholderBrief(lastSnapshot.brief_md))) {
        councilPrecheckInFlight = true;
        try {
          await fetchState();
        } finally {
          councilPrecheckInFlight = false;
        }
        if (!lastSnapshot || isPlaceholderBrief(lastSnapshot.brief_md)) {
          setFeedback(
            "Task prompt is required while .rika/BRIEF.md is still a placeholder.",
            "err"
          );
          focusEl(taskInput);
          return;
        }
      }

      postAction("/api/council", "Council", {
        task: rawTask ? rawTask : null,
        allow_partial: allowPartial,
      });
    });

    byId("critique-form").addEventListener("submit", function (event) {
      event.preventDefault();
      postAction("/api/critique", "Critique", {
        fresh: byId("critique-fresh").checked,
        allow_partial: byId("critique-allow-partial").checked,
      });
    });

    byId("retry-form").addEventListener("submit", function (event) {
      event.preventDefault();
      postAction("/api/retry", "Retry", {
        force: byId("retry-force").checked,
      });
    });

    byId("bakeoff-form").addEventListener("submit", function (event) {
      event.preventDefault();
      const rawSpec = byId("bakeoff-spec").value.trim();
      postAction("/api/bakeoff", "Bakeoff", {
        spec: rawSpec ? rawSpec : null,
        allow_dirty: byId("bakeoff-allow-dirty").checked,
      });
    });

    byId("clean-form").addEventListener("submit", function (event) {
      event.preventDefault();
      postAction("/api/clean", "Clean", {
        all: byId("clean-all").checked,
      });
    });

    byId("lock-form").addEventListener("submit", async function (event) {
      event.preventDefault();
      const title = byId("lock-title").value.trim();
      const body = byId("lock-body").value;
      const supersedesRaw = byId("lock-supersedes").value.trim();
      const ok = await postAction("/api/lock", "Lock Decision", {
        title: title ? title : null,
        body: body.trim() ? body : null,
        supersedes: supersedesRaw ? supersedesRaw : null,
      });
      if (ok) {
        byId("lock-title").value = "";
        byId("lock-body").value = "";
        byId("lock-supersedes").value = "";
      }
    });

    bindTabs();
    bindGlobalPopoverDismissal();
  }

  document.addEventListener("DOMContentLoaded", function () {
    updateActionAvailability(null);
    updateModelCacheBadge(null);
    syncMotionButton();
    activateTab(DEFAULT_TAB_ID, false);
    bindUiHandlers();
    fetchState();
    discoverModels({ cacheOnly: true, silent: true });
    connectSse();
  });
})();
