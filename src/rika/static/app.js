"use strict";

(function () {
  const MAX_STREAM_LINES = 250;
  const MAX_STREAM_DELTA_CHARS = 512;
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
  const SWARM_AUTO_STATUSES = {
    RUNNING: true,
    PAUSING: true,
    PAUSED: true,
    INTERRUPTED: true,
  };
  const SWARM_EDITABLE_STATUSES = {
    QUEUED: true,
    REDO: true,
    UNFINISHED: true,
    INTERRUPTED: true,
  };
  const SWARM_FILTER_GROUPS = {
    ACTIVE: { RUNNING: true, VERIFYING: true },
    REDO: { REDO: true, UNFINISHED: true, INTERRUPTED: true },
    QUEUED: { QUEUED: true },
    DONE: { FINISHED: true, INVALID: true, CANCELLED: true },
  };
  const ANIMATED_WORK_STATES = {
    thinking: true,
    reading: true,
    coding: true,
    testing: true,
    validating: true,
    retrying: true,
  };
  const CHIBI_DIRECT_STATE_MAP = {
    idle: "idle",
    waiting: "idle",
    handoff: "handoff",
    monitoring: "monitoring",
    retrying: "fault",
    cooldown: "fault",
    error: "fault",
    done: "done",
  };
  const CHIBI_ACTIVE_STATE_BY_ROLE = {
    worker: {
      thinking: "coding",
      reading: "coding",
      coding: "coding",
      testing: "verifying",
      validating: "verifying",
    },
    verifier: {
      thinking: "verifying",
      reading: "verifying",
      coding: "verifying",
      testing: "verifying",
      validating: "verifying",
    },
    orchestrator: {
      thinking: "thinking",
      reading: "thinking",
      coding: "thinking",
      testing: "thinking",
      validating: "thinking",
    },
    council: {
      thinking: "thinking",
      reading: "thinking",
      coding: "coding",
      testing: "verifying",
      validating: "verifying",
    },
  };
  const CAPTION_READ_TOOLS = {
    read_file: true,
    view_file: true,
    view_file_outline: true,
    view_code_item: true,
    list_dir: true,
    find_by_name: true,
    grep_search: true,
    ripgrep: true,
  };
  const CAPTION_EDIT_TOOLS = {
    write_to_file: true,
    write_file: true,
    edit_file: true,
    replace_file_content: true,
    multi_replace_file_content: true,
    apply_patch: true,
    file_change: true,
  };
  const CAPTION_EXEC_TOOLS = {
    run_command: true,
    command_execution: true,
    bash: true,
    terminal: true,
  };
  const CAPTION_REASONING_KEYS = {
    reasoning: true,
    "reasoning...": true,
  };
  const CAPTION_LIFECYCLE_START_KEYS = {
    "processing prompt": true,
    "turn started": true,
    "session initialized": true,
  };
  const CAPTION_ROLE_MAPS = {
    verifier: {
      read: "Inspecting diff",
      mcp: "Inspecting diff",
      exec: "Checking diff",
      reasoning: "Reviewing diff",
      drafting: "Writing verdict",
      start: "Starting verification",
    },
    worker: {
      read: "Reading files",
      edit: "Editing code",
      exec: "Running checks",
      mcp: "Using tool",
      reasoning: "Analyzing task",
      drafting: "Writing changes",
      start: "Starting task",
    },
    orchestrator: {
      read: "Inspecting repo",
      mcp: "Inspecting repo",
      reasoning: "Planning cycle",
      drafting: "Drafting task DAG",
      start: "Starting planner",
    },
    council: {
      read: "Reading repo",
      mcp: "Inspecting context",
      exec: "Checking repo",
      reasoning: "Reasoning...",
    },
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
  let healthCheckInFlight = false;
  let swarmConfigInFlight = false;
  let discoverySeq = 0;
  let hasLiveDiscovery = false;
  let showDecisionsMarkdown = false;
  let motionPaused = false;
  let lastSnapshot = null;
  let lastSwarmConfig = null;
  let swarmConfigDirty = false;
  let eventSource = null;
  let inspectorSeq = 0;
  let agentRowSeq = 0;
  let discoveredModels = Object.create(null);
  let openEditors = Object.create(null);
  let editorDrafts = Object.create(null);
  let savingAgents = Object.create(null);
  let reprobingAgents = Object.create(null);
  let openPickers = Object.create(null);
  let pickerQueries = Object.create(null);
  let renderedPickerKeys = Object.create(null);
  let renderedEffortKeys = Object.create(null);
  let liveActivity = Object.create(null);
  let lastSwarmState = null;
  let swarmActivity = Object.create(null);
  let manualStageMode = null;
  let autoSwitchedSwarm = false;
  let swarmQueueFilter = "ALL";
  let swarmRoleSelectSig = null;
  let swarmInjectPreferredSig = null;
  let lastSwarmRunId = null;
  let swarmSlotMap = Object.create(null);
  let swarmSlotRunId = null;
  let lastStreamLineEl = null;
  let lastStreamKey = null;
  let lastStreamBodyLen = 0;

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
      normalized === "CONNECTED" ||
      normalized === "FINISHED" ||
      normalized === "OK" ||
      normalized === "APPLIED" ||
      normalized === "CONFIGURED" ||
      normalized === "CROSS_CLI"
    ) {
      return "badge-ok";
    }
    if (
      normalized === "RATE_LIMITED" ||
      normalized === "PARTIAL_OK" ||
      normalized === "RUNNING" ||
      normalized === "ACTIVE" ||
      normalized === "CONNECTING" ||
      normalized === "PAUSING" ||
      normalized === "PAUSED" ||
      normalized === "VERIFYING" ||
      normalized === "REDO" ||
      normalized === "PENDING" ||
      normalized === "NONE_CONFIGURED" ||
      normalized === "SELF_VERIFIED"
    ) {
      return "badge-warn";
    }
    if (
      normalized === "ERROR" ||
      normalized === "FAILED" ||
      normalized === "QUORUM_NOT_MET" ||
      normalized === "INTERRUPTED" ||
      normalized === "INVALID" ||
      normalized === "REJECTED" ||
      normalized === "TIMEOUT" ||
      normalized === "CONFLICT"
    ) {
      return "badge-err";
    }
    return "badge-neutral";
  }

  function isSwarmRunLive(run) {
    const runStatus = run && run.status ? String(run.status).toUpperCase() : "";
    return runStatus === "RUNNING" || runStatus === "PAUSING";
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

  function normalizeAttemptError(text, maxChars) {
    const normalized = String(text || "")
      .replace(/\s+/g, " ")
      .trim();
    if (!normalized) {
      return "";
    }
    if (typeof maxChars === "number" && maxChars > 0 && normalized.length > maxChars) {
      return maxChars > 3
        ? normalized.slice(0, maxChars - 3) + "..."
        : normalized.slice(0, maxChars);
    }
    return normalized;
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

    if (endpoint === "/api/swarm/start") {
      const runId = data.run_id ? String(data.run_id) : "swarm";
      const status = data.status ? String(data.status) : "RUNNING";
      return {
        text: truncateFeedbackText(
          "Swarm started (" + runId + "): " + status + "."
        ),
        kind: "ok",
      };
    }

    if (endpoint === "/api/swarm/pause") {
      const runId = data.run_id ? String(data.run_id) : "swarm";
      const status = data.status ? String(data.status) : "PAUSING";
      const qSuffix = data.queued ? " (queued)" : "";
      return {
        text: truncateFeedbackText(
          "Swarm pause (" + runId + "): " + status + qSuffix + "."
        ),
        kind: status === "PAUSING" ? "info" : "ok",
      };
    }

    if (endpoint === "/api/swarm/resume") {
      const runId = data.run_id ? String(data.run_id) : "swarm";
      const status = data.status ? String(data.status) : "RUNNING";
      return {
        text: truncateFeedbackText(
          "Swarm resumed (" + runId + "): " + status + "."
        ),
        kind: "ok",
      };
    }

    if (endpoint === "/api/swarm/cancel") {
      const runId = data.run_id ? String(data.run_id) : "swarm";
      const status = data.status ? String(data.status) : "CANCELLED";
      const qSuffix = data.queued ? " (queued)" : "";
      return {
        text: truncateFeedbackText(
          "Swarm cancel (" + runId + "): " + status + qSuffix + "."
        ),
        kind: data.queued ? "info" : "ok",
      };
    }

    if (endpoint === "/api/swarm/config") {
      const orch = data.orchestrator_agent ? String(data.orchestrator_agent) : "-";
      const ver = data.verifier_agent ? String(data.verifier_agent) : "-";
      const workers =
        data.max_total_workers !== undefined && data.max_total_workers !== null
          ? String(data.max_total_workers)
          : "-";
      const perCli =
        data.max_concurrent_per_cli !== undefined && data.max_concurrent_per_cli !== null
          ? String(data.max_concurrent_per_cli)
          : "-";
      const testParallel = data.test_parallel ? "on" : "off";
      return {
        text: truncateFeedbackText(
          "Swarm config saved (orchestrator: " +
            orch +
            ", verifier: " +
            ver +
            ", workers: " +
            workers +
            ", per-CLI: " +
            perCli +
            ", parallel Tier-1: " +
            testParallel +
            ")."
        ),
        kind: "ok",
      };
    }

    if (endpoint.indexOf("/api/swarm/tasks") === 0) {
      if (endpoint.indexOf("/override") !== -1) {
        if (data.queued) {
          return {
            text: truncateFeedbackText(
              "Override queued (control #" + String(data.control_id || "?") + ")."
            ),
            kind: "info",
          };
        }
        if (data.task) {
          return {
            text: truncateFeedbackText(
              "Task #" +
                String(data.task.id || "?") +
                " overridden to " +
                String(data.task.status || "UPDATED") +
                "."
            ),
            kind: "ok",
          };
        }
      } else {
        if (data.queued) {
          return {
            text: truncateFeedbackText(
              safeLabel + " queued (control #" + String(data.control_id || "?") + ")."
            ),
            kind: "info",
          };
        }
        if (data.task) {
          return {
            text: truncateFeedbackText(
              safeLabel +
                " applied: #" +
                String(data.task.id || "?") +
                " " +
                String(data.task.title || "") +
                "."
            ),
            kind: "ok",
          };
        }
      }
      return {
        text: truncateFeedbackText(safeLabel + " completed."),
        kind: "ok",
      };
    }

    if (endpoint === "/api/swarm/promote") {
      const runId = data.run_id ? String(data.run_id) : "swarm";
      const branch = data.target_branch ? String(data.target_branch) : "target";
      const strategy = data.strategy ? String(data.strategy) : "ff-only";
      const sha = data.merged_commit ? String(data.merged_commit).slice(0, 8) : "";
      return {
        text: truncateFeedbackText(
          "Promoted swarm " +
            runId +
            " to " +
            branch +
            " via " +
            strategy +
            (sha ? " (" + sha + ")" : "") +
            "."
        ),
        kind: "ok",
      };
    }

    if (endpoint === "/api/swarm/clean") {
      const wt = Number(data.removed_worktrees || 0);
      const br = Number(data.removed_branches || 0);
      const logs = Number(data.pruned_logs || 0);
      const runs = Number(data.cleaned_runs || 0);
      return {
        text: truncateFeedbackText(
          "Swarm cleanup done: " +
            String(wt) +
            " worktrees, " +
            String(br) +
            " branches, " +
            String(logs) +
            " logs, " +
            String(runs) +
            " runs."
        ),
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
    updateSwarmAvailability(lastSnapshot, lastSwarmState);
    syncHealthButtons();
  }

  function setSseStatus(label, variant) {
    const badge = byId("sse-badge");
    if (!badge) {
      return;
    }
    badge.className = "badge " + variant;
    badge.textContent = label;
  }

  function renderRoomState(state, swarmState) {
    if (state && typeof state === "object") {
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

    const activeSwarm = swarmState !== undefined ? swarmState : lastSwarmState;
    const activeRun = activeSwarm && activeSwarm.run ? activeSwarm.run : null;
    const runStatus =
      activeRun && activeRun.status
        ? String(activeRun.status).toUpperCase()
        : "";
    const statusEl = byId("room-status");
    if (statusEl) {
      if (isSwarmRunLive(activeRun)) {
        statusEl.textContent = "SWARM " + runStatus;
        if (statusEl.classList) {
          statusEl.classList.add("status-live-swarm");
        }
      } else {
        const roomStatus =
          state && typeof state === "object" && state.room && state.room.status
            ? String(state.room.status)
            : "-";
        statusEl.textContent = roomStatus;
        if (statusEl.classList) {
          statusEl.classList.remove("status-live-swarm");
        }
      }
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
    const isHealthBusy = healthCheckInFlight || Boolean(reprobingAgents[name]);
    refs.saveBtn.disabled = isSaving || isHealthBusy;
    refs.saveBtn.textContent = isSaving ? "Saving..." : "Save";
    refs.cancelBtn.disabled = isSaving;
    refs.configureBtn.disabled = isSaving;
    refs.enabledInput.disabled = isSaving;
    refs.modelTriggerBtn.disabled = isSaving;
  }

  function syncHealthButtons() {
    const enabledCount = countEnabledAgents(lastSnapshot);
    const hasReprobing = Object.keys(reprobingAgents).length > 0;
    const hasSaving = Object.keys(savingAgents).length > 0;
    const leaseActive = Boolean(lastSnapshot && lastSnapshot.lease_active);
    const swarmLive = isSwarmRunLive(lastSwarmState && lastSwarmState.run);
    const checkBtn = byId("check-health-btn");
    if (checkBtn) {
      checkBtn.disabled =
        !lastSnapshot ||
        enabledCount === 0 ||
        healthCheckInFlight ||
        hasReprobing ||
        hasSaving ||
        actionInFlight ||
        swarmConfigInFlight ||
        leaseActive ||
        swarmLive;
      checkBtn.textContent = healthCheckInFlight ? "Checking..." : "Check Health";
    }
    const list = byId("agent-list");
    if (!list || !list.children) {
      return;
    }
    for (let i = 0; i < list.children.length; i += 1) {
      const li = list.children[i];
      if (!li || !li._rikaRefs) {
        continue;
      }
      const name = String(
        (li._rikaAgent && li._rikaAgent.name) || (li.dataset && li.dataset.agent) || ""
      );
      const isReprobing = Boolean(reprobingAgents[name]);
      const isSaving = Boolean(savingAgents[name]);
      if (li._rikaRefs.reprobeBtn) {
        li._rikaRefs.reprobeBtn.disabled =
          healthCheckInFlight ||
          isReprobing ||
          isSaving ||
          hasSaving ||
          actionInFlight ||
          swarmConfigInFlight ||
          leaseActive ||
          swarmLive;
        li._rikaRefs.reprobeBtn.textContent = isReprobing
          ? "Checking..."
          : "Re-probe";
      }
      syncEditorButtons(li._rikaRefs, name);
    }
  }

  async function saveAgentConfig(name, li) {
    if (savingAgents[name] || healthCheckInFlight || reprobingAgents[name]) {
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
    syncHealthButtons();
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
      syncHealthButtons();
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

    if (refs.reprobeBtn) {
      const statusUpper = String((agent && agent.status) || "READY").toUpperCase();
      const canReprobe = Boolean(
        agent &&
          agent.enabled &&
          !agent.cooldown_until &&
          (statusUpper === "ERROR" || Boolean(agent.last_error))
      );
      refs.reprobeBtn.classList.toggle("hidden", !canReprobe);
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
    const reprobeBtn = document.createElement("button");
    reprobeBtn.type = "button";
    reprobeBtn.className = "btn btn-small btn-secondary agent-reprobe-btn hidden";
    reprobeBtn.textContent = "Re-probe";
    badges.appendChild(enabledBadge);
    badges.appendChild(statusBadge);
    badges.appendChild(configureBtn);
    badges.appendChild(reprobeBtn);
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
      reprobeBtn: reprobeBtn,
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

    reprobeBtn.addEventListener("click", function (event) {
      if (event && typeof event.stopPropagation === "function") {
        event.stopPropagation();
      }
      reprobeAgentHealth(name);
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
      syncHealthButtons();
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
    syncHealthButtons();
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

  function resolveActiveStagePhase(snapshot) {
    const state = snapshot && typeof snapshot === "object" ? snapshot : {};
    const room = state.room || {};
    const agents = Array.isArray(state.agents) ? state.agents : [];
    const rounds = Array.isArray(state.rounds) ? state.rounds : [];
    const roomStatus = String(room.status || "").toUpperCase();

    for (let i = 0; i < agents.length; i += 1) {
      const ag = agents[i];
      if (
        ag &&
        String(ag.active_command || "").toLowerCase() === "bakeoff" &&
        (ag.is_running === true || roomStatus === "RUNNING")
      ) {
        return {
          phase: "BAKEOFF",
          round: Number(room.current_round || 0),
        };
      }
    }

    for (let i = rounds.length - 1; i >= 0; i -= 1) {
      const r = rounds[i];
      if (r && String(r.status || "").toUpperCase() === "RUNNING") {
        const roundNo =
          r.round_no !== undefined && r.round_no !== null
            ? Number(r.round_no)
            : Number(room.current_round || 0);
        return {
          phase: normalizeStagePhase(r.mode || room.phase),
          round: Number.isNaN(roundNo) ? 0 : roundNo,
        };
      }
    }

    return {
      phase: normalizeStagePhase(room.phase),
      round: Number(room.current_round || 0),
    };
  }

  function formatActivityCaption(rawDetail, activity, role) {
    const trimmed =
      typeof rawDetail === "string"
        ? rawDetail.trim()
        : rawDetail !== null && rawDetail !== undefined
          ? String(rawDetail).trim()
          : "";
    if (!trimmed) {
      return String(activity || "").trim() || "idle";
    }
    const norm = trimmed.toLowerCase();
    const roleKey = String(role || "council").trim().toLowerCase();
    const map = Object.prototype.hasOwnProperty.call(CAPTION_ROLE_MAPS, roleKey)
      ? CAPTION_ROLE_MAPS[roleKey]
      : CAPTION_ROLE_MAPS.council;

    let category = "";
    if (Object.prototype.hasOwnProperty.call(CAPTION_READ_TOOLS, norm)) {
      category = "read";
    } else if (Object.prototype.hasOwnProperty.call(CAPTION_EDIT_TOOLS, norm)) {
      category = "edit";
    } else if (Object.prototype.hasOwnProperty.call(CAPTION_EXEC_TOOLS, norm)) {
      category = "exec";
    } else if (norm === "mcp_tool_call") {
      category = "mcp";
    } else if (Object.prototype.hasOwnProperty.call(CAPTION_REASONING_KEYS, norm)) {
      category = "reasoning";
    } else if (norm === "drafting output") {
      category = "drafting";
    } else if (Object.prototype.hasOwnProperty.call(CAPTION_LIFECYCLE_START_KEYS, norm)) {
      category = "start";
    }

    if (category && Object.prototype.hasOwnProperty.call(map, category)) {
      return map[category];
    }
    return trimmed;
  }

  function resolveChibiBotState(activity, role) {
    const key = String(activity || "idle").trim().toLowerCase();
    if (Object.prototype.hasOwnProperty.call(CHIBI_DIRECT_STATE_MAP, key)) {
      return CHIBI_DIRECT_STATE_MAP[key];
    }
    const roleKey = String(role || "council").trim().toLowerCase();
    const roleMap = Object.prototype.hasOwnProperty.call(
      CHIBI_ACTIVE_STATE_BY_ROLE,
      roleKey
    )
      ? CHIBI_ACTIVE_STATE_BY_ROLE[roleKey]
      : CHIBI_ACTIVE_STATE_BY_ROLE.council;
    return Object.prototype.hasOwnProperty.call(roleMap, key)
      ? roleMap[key]
      : "idle";
  }

  function resolveAgentAdapter(agentName) {
    const safeName = agentName ? String(agentName).trim() : "";
    if (!safeName) {
      return "neutral";
    }
    const agent = findAgentInSnapshot(safeName);
    if (agent && agent.adapter) {
      const adapter = String(agent.adapter).trim().toLowerCase();
      return adapter || "neutral";
    }
    return "neutral";
  }

  function applyChibiBotAttributes(hostEl, svgEl, opts) {
    const cfg = opts || {};
    const state = cfg.state ? String(cfg.state) : "idle";
    const active = cfg.active ? "true" : "false";
    const role = cfg.role ? String(cfg.role) : "worker";
    const adapter = cfg.adapter ? String(cfg.adapter) : "neutral";
    const targets = [hostEl, svgEl];
    for (let i = 0; i < targets.length; i += 1) {
      const el = targets[i];
      if (!el) {
        continue;
      }
      el.setAttribute("data-bot-state", state);
      el.setAttribute("data-bot-active", active);
      el.setAttribute("data-bot-role", role);
      el.setAttribute("data-adapter", adapter);
    }
  }

  function resetStreamCoalesce() {
    lastStreamLineEl = null;
    lastStreamKey = null;
    lastStreamBodyLen = 0;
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
    const activeStage = resolveActiveStagePhase(state);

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
        adapter:
          agent && agent.adapter
            ? String(agent.adapter).trim().toLowerCase() || "neutral"
            : "neutral",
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
        phase: activeStage.phase,
        round: activeStage.round,
      },
      agents: cards,
      conduitActive: anyActive,
      gate: {
        phase: activeStage.phase,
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

  function makeSvgNode(tag, attrs) {
    const el = createSvgEl(tag);
    if (attrs) {
      const keys = Object.keys(attrs);
      for (let i = 0; i < keys.length; i += 1) {
        el.setAttribute(keys[i], String(attrs[keys[i]]));
      }
    }
    return el;
  }

  function buildChibiBotSvg() {
    const svg = makeSvgNode("svg", {
      class: "chibi-bot-svg",
      viewBox: "0 0 180 140",
      "aria-hidden": "true",
    });

    svg.appendChild(
      makeSvgNode("ellipse", { class: "chibi-shadow", cx: "90", cy: "128", rx: "34", ry: "5" })
    );
    svg.appendChild(
      makeSvgNode("circle", { class: "chibi-aura", cx: "90", cy: "76", r: "46" })
    );

    const councilRole = makeSvgNode("g", { class: "chibi-role-council" });
    councilRole.appendChild(
      makeSvgNode("circle", {
        class: "rika-anim chibi-council-halo",
        cx: "90",
        cy: "76",
        r: "50",
      })
    );
    councilRole.appendChild(
      makeSvgNode("path", {
        class: "rika-anim chibi-council-quill",
        d: "M 128 96 L 156 62 L 148 56 L 122 88 Z",
      })
    );
    svg.appendChild(councilRole);

    const orchRole = makeSvgNode("g", { class: "chibi-role-orchestrator" });
    orchRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-orch-wing",
        d: "M 40 84 L 58 72 L 58 92 Z M 140 84 L 122 72 L 122 92 Z",
      })
    );
    orchRole.appendChild(
      makeSvgNode("ellipse", {
        class: "rika-anim chibi-orch-holo",
        cx: "90",
        cy: "76",
        rx: "58",
        ry: "18",
      })
    );
    orchRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-orch-crest",
        d: "M 74 26 L 90 12 L 106 26 L 98 28 L 90 20 L 82 28 Z",
      })
    );
    orchRole.appendChild(
      makeSvgNode("circle", {
        class: "rika-anim chibi-orch-orb",
        cx: "90",
        cy: "22",
        r: "4",
      })
    );
    const orchBaton = makeSvgNode("g", { class: "rika-anim chibi-orch-baton" });
    orchBaton.appendChild(
      makeSvgNode("line", {
        class: "chibi-orch-baton-shaft",
        x1: "132",
        y1: "102",
        x2: "156",
        y2: "60",
      })
    );
    orchBaton.appendChild(
      makeSvgNode("circle", {
        class: "chibi-orch-baton-tip",
        cx: "156",
        cy: "60",
        r: "3.5",
      })
    );
    orchRole.appendChild(orchBaton);
    svg.appendChild(orchRole);

    const workerRole = makeSvgNode("g", { class: "chibi-role-worker" });
    workerRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-worker-brow",
        d: "M 51 41 L 62 21 L 118 21 L 129 41 L 120 35 L 60 35 Z",
      })
    );
    workerRole.appendChild(
      makeSvgNode("rect", {
        class: "chibi-worker-pauldron",
        x: "38",
        y: "72",
        width: "20",
        height: "14",
        rx: "4",
      })
    );
    workerRole.appendChild(
      makeSvgNode("rect", {
        class: "chibi-worker-pauldron",
        x: "122",
        y: "72",
        width: "20",
        height: "14",
        rx: "4",
      })
    );
    workerRole.appendChild(
      makeSvgNode("rect", {
        class: "chibi-worker-pack",
        x: "52",
        y: "78",
        width: "8",
        height: "22",
        rx: "3",
      })
    );
    workerRole.appendChild(
      makeSvgNode("path", {
        class: "rika-anim chibi-worker-wrench",
        d: "M 136 74 L 152 58 M 148 54 L 156 62",
      })
    );
    workerRole.appendChild(
      makeSvgNode("circle", {
        class: "rika-anim chibi-worker-wrench-tip",
        cx: "154",
        cy: "56",
        r: "3",
      })
    );
    svg.appendChild(workerRole);

    const verifierRole = makeSvgNode("g", { class: "chibi-role-verifier" });
    verifierRole.appendChild(
      makeSvgNode("circle", {
        class: "rika-anim chibi-verifier-reticle",
        cx: "90",
        cy: "76",
        r: "52",
      })
    );
    verifierRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-verifier-hood",
        d: "M 50 44 L 60 22 L 120 22 L 130 44 L 120 38 L 60 38 Z",
      })
    );
    verifierRole.appendChild(
      makeSvgNode("rect", {
        class: "chibi-verifier-tablet",
        x: "24",
        y: "64",
        width: "20",
        height: "26",
        rx: "3",
      })
    );
    verifierRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-verifier-shield",
        d: "M 138 66 L 154 66 L 154 80 Q 146 90 138 80 Z",
      })
    );
    verifierRole.appendChild(
      makeSvgNode("path", {
        class: "chibi-verifier-chevron",
        d: "M 142 74 L 146 79 L 151 71",
      })
    );
    svg.appendChild(verifierRole);

    const bodyG = makeSvgNode("g", { class: "rika-anim chibi-body-group" });
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-foot", x: "66", y: "114", width: "16", height: "10", rx: "4" })
    );
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-foot", x: "98", y: "114", width: "16", height: "10", rx: "4" })
    );

    const leftArm = makeSvgNode("g", { class: "rika-anim chibi-arm-left" });
    leftArm.appendChild(
      makeSvgNode("rect", { class: "chibi-arm", x: "44", y: "80", width: "12", height: "22", rx: "6" })
    );
    leftArm.appendChild(
      makeSvgNode("circle", { class: "chibi-hand", cx: "50", cy: "105", r: "5" })
    );
    bodyG.appendChild(leftArm);

    const rightArm = makeSvgNode("g", { class: "rika-anim chibi-arm-right" });
    rightArm.appendChild(
      makeSvgNode("rect", { class: "chibi-arm", x: "124", y: "80", width: "12", height: "22", rx: "6" })
    );
    rightArm.appendChild(
      makeSvgNode("circle", { class: "chibi-hand", cx: "130", cy: "105", r: "5" })
    );
    bodyG.appendChild(rightArm);

    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-torso", x: "60", y: "76", width: "60", height: "38", rx: "10" })
    );
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-chest-plate", x: "70", y: "83", width: "40", height: "22", rx: "6" })
    );
    bodyG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-core", cx: "90", cy: "94", r: "7" })
    );
    bodyG.appendChild(
      makeSvgNode("circle", { class: "chibi-core-dot", cx: "90", cy: "94", r: "2.5" })
    );

    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-ear", x: "48", y: "42", width: "10", height: "22", rx: "4" })
    );
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-ear", x: "122", y: "42", width: "10", height: "22", rx: "4" })
    );
    bodyG.appendChild(
      makeSvgNode("line", { class: "chibi-antenna-stem", x1: "90", y1: "28", x2: "90", y2: "16" })
    );
    bodyG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-antenna-tip", cx: "90", cy: "14", r: "4" })
    );
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-head", x: "56", y: "28", width: "68", height: "48", rx: "16" })
    );
    bodyG.appendChild(
      makeSvgNode("path", { class: "chibi-trim", d: "M 64 34 L 116 34" })
    );
    bodyG.appendChild(
      makeSvgNode("rect", { class: "chibi-visor-frame", x: "64", y: "42", width: "52", height: "24", rx: "8" })
    );

    const eyesG = makeSvgNode("g", { class: "chibi-eyes" });
    eyesG.appendChild(makeSvgNode("circle", { class: "chibi-eye", cx: "78", cy: "54", r: "4" }));
    eyesG.appendChild(makeSvgNode("circle", { class: "chibi-eye", cx: "102", cy: "54", r: "4" }));
    bodyG.appendChild(eyesG);

    const doneVisor = makeSvgNode("g", { class: "chibi-done-visor" });
    doneVisor.appendChild(makeSvgNode("path", { class: "chibi-done-eye", d: "M 73 55 Q 78 49 83 55" }));
    doneVisor.appendChild(makeSvgNode("path", { class: "chibi-done-eye", d: "M 97 55 Q 102 49 107 55" }));
    bodyG.appendChild(doneVisor);

    const faultVisor = makeSvgNode("g", { class: "chibi-fault-visor" });
    faultVisor.appendChild(makeSvgNode("path", { class: "chibi-fault-x", d: "M 74 50 L 82 58 M 82 50 L 74 58" }));
    faultVisor.appendChild(makeSvgNode("path", { class: "chibi-fault-x", d: "M 98 50 L 106 58 M 106 50 L 98 58" }));
    bodyG.appendChild(faultVisor);

    const monitorVisor = makeSvgNode("g", { class: "chibi-monitor-visor" });
    monitorVisor.appendChild(
      makeSvgNode("rect", { class: "chibi-monitor-bar", x: "72", y: "51", width: "36", height: "6", rx: "3" })
    );
    bodyG.appendChild(monitorVisor);

    const handoffVisor = makeSvgNode("g", { class: "chibi-handoff-visor" });
    handoffVisor.appendChild(
      makeSvgNode("line", { class: "chibi-handoff-bar", x1: "72", y1: "54", x2: "84", y2: "54" })
    );
    handoffVisor.appendChild(
      makeSvgNode("line", { class: "chibi-handoff-bar", x1: "96", y1: "54", x2: "108", y2: "54" })
    );
    bodyG.appendChild(handoffVisor);

    svg.appendChild(bodyG);

    const thinkG = makeSvgNode("g", { class: "chibi-layer-thinking" });
    thinkG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-think-ring", cx: "90", cy: "54", r: "42" })
    );
    thinkG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-think-dot chibi-think-dot-1", cx: "134", cy: "24", r: "3" })
    );
    thinkG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-think-dot chibi-think-dot-2", cx: "144", cy: "14", r: "4" })
    );
    svg.appendChild(thinkG);

    const codingG = makeSvgNode("g", { class: "chibi-layer-coding" });
    const fumeSpecs = [
      ["rika-anim chibi-fume chibi-fume-1", "M 68 25 Q 64 17 69 10 T 67 2"],
      ["rika-anim chibi-fume chibi-fume-2", "M 90 23 Q 94 15 89 8 T 91 1"],
      ["rika-anim chibi-fume chibi-fume-3", "M 112 25 Q 108 17 113 10 T 111 2"],
    ];
    for (let i = 0; i < fumeSpecs.length; i += 1) {
      codingG.appendChild(makeSvgNode("path", { class: fumeSpecs[i][0], d: fumeSpecs[i][1] }));
    }
    svg.appendChild(codingG);

    const verifyG = makeSvgNode("g", { class: "chibi-layer-verifying" });
    verifyG.appendChild(
      makeSvgNode("circle", { class: "rika-anim chibi-verify-ring", cx: "90", cy: "76", r: "56" })
    );
    verifyG.appendChild(
      makeSvgNode("line", { class: "rika-anim chibi-scan-beam", x1: "66", y1: "54", x2: "114", y2: "54" })
    );
    svg.appendChild(verifyG);

    const faultG = makeSvgNode("g", { class: "chibi-layer-fault" });
    const smokeSpecs = [
      ["rika-anim chibi-smoke chibi-smoke-1", "M 66 26 C 62 20 71 15 65 9 C 62 6 67 5 69 6"],
      ["rika-anim chibi-smoke chibi-smoke-2", "M 90 24 C 94 18 86 12 92 7 C 94 5 89 5 88 6"],
      ["rika-anim chibi-smoke chibi-smoke-3", "M 114 26 C 118 20 109 15 115 9 C 117 6 112 5 111 7"],
    ];
    for (let i = 0; i < smokeSpecs.length; i += 1) {
      faultG.appendChild(makeSvgNode("path", { class: smokeSpecs[i][0], d: smokeSpecs[i][1] }));
    }
    faultG.appendChild(
      makeSvgNode("path", {
        class: "rika-anim chibi-spark",
        d: "M 134 32 L 143 24 L 139 34 L 148 27",
      })
    );
    svg.appendChild(faultG);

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

    const botSvg = buildChibiBotSvg();
    article.appendChild(botSvg);
    applyChibiBotAttributes(article, botSvg, {
      state: resolveChibiBotState(card.activity, "council"),
      active: Boolean(card.workActive),
      role: "council",
      adapter: card.adapter,
    });

    const tickerEl = document.createElement("div");
    tickerEl.className = "stage-activity-ticker";
    tickerEl.textContent = formatActivityCaption(card.detail, card.activity, "council");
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
      botSvg: botSvg,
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
    applyChibiBotAttributes(article, refs.botSvg, {
      state: resolveChibiBotState(card.activity, "council"),
      active: Boolean(card.workActive),
      role: "council",
      adapter: card.adapter,
    });
    refs.statePill.textContent = card.activity.toUpperCase();
    refs.tickerEl.textContent = formatActivityCaption(card.detail, card.activity, "council");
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
    const inSwarmMode = getEffectiveStageMode() === "swarm";
    stageEl.className =
      "cyber-dojo-stage " + phaseClass + (inSwarmMode ? " hidden" : "");
    const phaseBanner = byId("stage-phase-banner");
    if (phaseBanner && (!inSwarmMode || !lastSwarmState || !lastSwarmState.run)) {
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

  function isSwarmDialogOpen(dlg) {
    if (!dlg) {
      return false;
    }
    if (dlg.open === true) {
      return true;
    }
    if (typeof dlg.hasAttribute === "function") {
      return dlg.hasAttribute("open");
    }
    return typeof dlg.getAttribute === "function" && dlg.getAttribute("open") !== null;
  }

  function openSwarmDialog(dlg) {
    if (!dlg) {
      return;
    }
    if (typeof dlg.showModal === "function") {
      if (!dlg.open) {
        dlg.showModal();
      }
    } else {
      dlg.setAttribute("open", "");
    }
  }

  function closeSwarmDialog(dlg) {
    if (!dlg) {
      return;
    }
    if (typeof dlg.close === "function") {
      if (dlg.open) {
        dlg.close();
      }
    } else {
      dlg.removeAttribute("open");
    }
  }

  function parseCommaSeparatedList(raw) {
    const parts = String(raw || "").split(",");
    const out = [];
    for (let i = 0; i < parts.length; i += 1) {
      const cleaned = parts[i].trim();
      if (cleaned) {
        out.push(cleaned);
      }
    }
    return out;
  }

  function makeSwarmActivityKey(role, taskId, agentName) {
    const safeRole = role ? String(role) : "worker";
    const safeTask =
      taskId !== null && taskId !== undefined && Number(taskId) > 0
        ? String(Number(taskId))
        : "0";
    const safeAgent = agentName ? String(agentName) : "unknown";
    return safeRole + ":" + safeTask + ":" + safeAgent;
  }

  function findSwarmTask(swarmState, taskId) {
    const tasks = swarmState && Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    const targetId = Number(taskId);
    for (let i = 0; i < tasks.length; i += 1) {
      if (tasks[i] && Number(tasks[i].id) === targetId) {
        return tasks[i];
      }
    }
    return null;
  }

  function getEffectiveStageMode() {
    if (manualStageMode === "council" || manualStageMode === "swarm") {
      return manualStageMode;
    }
    if (autoSwitchedSwarm && lastSwarmState && lastSwarmState.run) {
      return "swarm";
    }
    return "council";
  }

  function syncStageMode(swarmState) {
    const run = swarmState && swarmState.run ? swarmState.run : null;
    const runStatus = run && run.status ? String(run.status).toUpperCase() : "";
    if (!run) {
      autoSwitchedSwarm = false;
    } else if (
      manualStageMode === null &&
      !autoSwitchedSwarm &&
      SWARM_AUTO_STATUSES[runStatus]
    ) {
      autoSwitchedSwarm = true;
    }

    const activeMode = getEffectiveStageMode();
    const isSwarm = activeMode === "swarm";
    const stageEl = byId("cyber-dojo-stage");
    const cockpitEl = byId("swarm-cockpit");
    const controlsBar = byId("swarm-controls-bar");
    const toggleBtn = byId("stage-mode-toggle-btn");
    const headingEl = byId("stage-heading");

    if (stageEl) {
      stageEl.classList.toggle("hidden", isSwarm);
    }
    if (cockpitEl) {
      cockpitEl.classList.toggle("hidden", !isSwarm);
    }
    if (controlsBar) {
      controlsBar.classList.toggle("hidden", !isSwarm && !run);
    }
    if (toggleBtn) {
      toggleBtn.textContent = isSwarm ? "Show Council Stage" : "Show Swarm Cockpit";
    }
    if (headingEl) {
      headingEl.textContent = isSwarm
        ? "Swarm Cockpit (Option C)"
        : "Cyber-Dojo Stage";
    }

    syncStageBanner(lastSnapshot, swarmState, activeMode);
    return activeMode;
  }

  function syncStageBanner(snapshot, swarmState, activeMode) {
    const phaseBanner = byId("stage-phase-banner");
    if (!phaseBanner) {
      return;
    }
    const run = swarmState && swarmState.run ? swarmState.run : null;
    if (activeMode === "swarm" && run) {
      const st = String(run.status || "RUNNING").toUpperCase();
      const tasks = Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
      let done = 0;
      for (let i = 0; i < tasks.length; i += 1) {
        if (tasks[i] && String(tasks[i].status || "").toUpperCase() === "FINISHED") {
          done += 1;
        }
      }
      const bannerPhaseClass =
        st === "COMPLETED"
          ? "phase-bakeoff"
          : st === "PAUSED" || st === "PAUSING"
            ? "phase-locked"
            : st === "FAILED" || st === "INTERRUPTED" || st === "CANCELLED"
              ? "phase-critique"
              : "phase-council";
      phaseBanner.className = "stage-phase-banner " + bannerPhaseClass;
      phaseBanner.textContent =
        "SWARM " +
        st +
        ": Run " +
        String(run.id || "-") +
        " | Cycle " +
        String(run.cycle_count || 0) +
        " | " +
        String(done) +
        "/" +
        String(tasks.length) +
        " finished";
      return;
    }

    const activeStage = resolveActiveStagePhase(snapshot);
    const phase = activeStage.phase;
    const phaseClass = "phase-" + phase.toLowerCase();
    phaseBanner.className = "stage-phase-banner " + phaseClass;
    phaseBanner.textContent = PHASE_BANNER_COPY[phase];
  }

  function deriveTier1StatusBadge(swarmState) {
    const attempts =
      swarmState && Array.isArray(swarmState.attempts) ? swarmState.attempts : [];
    for (let i = attempts.length - 1; i >= 0; i -= 1) {
      const att = attempts[i];
      if (!att) {
        continue;
      }
      const t1 = att.tier1_status ? String(att.tier1_status).toUpperCase() : "";
      if (t1 === "NONE_CONFIGURED" || att.tier1_checks_configured === 0) {
        return { text: "NONE_CONFIGURED", variant: "badge-warn" };
      }
      if (t1 === "PASSED" || t1 === "FAILED" || att.tier1_checks_configured === 1) {
        return { text: "CONFIGURED", variant: "badge-ok" };
      }
    }
    const boardMd =
      swarmState && typeof swarmState.board_md === "string" ? swarmState.board_md : "";
    if (boardMd.indexOf("NONE_CONFIGURED") !== -1) {
      return { text: "NONE_CONFIGURED", variant: "badge-warn" };
    }
    if (boardMd.indexOf("CONFIGURED") !== -1) {
      return { text: "CONFIGURED", variant: "badge-ok" };
    }
    return { text: "-", variant: "badge-neutral" };
  }

  function deriveCrossCliSummary(swarmState) {
    const tasks = swarmState && Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    let hasSelf = false;
    let hasCross = false;
    for (let i = 0; i < tasks.length; i += 1) {
      const t = tasks[i];
      if (!t) {
        continue;
      }
      if (t.cross_cli_verified === 0 || t.cross_cli_verified === false) {
        hasSelf = true;
      } else if (t.cross_cli_verified === 1 || t.cross_cli_verified === true) {
        hasCross = true;
      }
    }
    const attempts =
      swarmState && Array.isArray(swarmState.attempts) ? swarmState.attempts : [];
    for (let i = 0; i < attempts.length; i += 1) {
      const att = attempts[i];
      if (att && att.verifier_agent && att.worker_agent) {
        if (att.verifier_agent === att.worker_agent) {
          hasSelf = true;
        } else {
          hasCross = true;
        }
      }
    }
    if (hasSelf) {
      return { text: "SELF_VERIFIED", variant: "badge-warn" };
    }
    if (hasCross) {
      return { text: "CROSS_CLI", variant: "badge-ok" };
    }
    return null;
  }

  function countEnabledAgents(state) {
    const agents = state && Array.isArray(state.agents) ? state.agents : [];
    let count = 0;
    for (let i = 0; i < agents.length; i += 1) {
      if (agents[i] && agents[i].enabled) {
        count += 1;
      }
    }
    return count;
  }

  function selectHasOption(sel, value) {
    const opts = sel && (sel.options || sel.children);
    if (!opts) {
      return false;
    }
    for (let i = 0; i < opts.length; i += 1) {
      if (opts[i] && String(opts[i].value) === value) {
        return true;
      }
    }
    return false;
  }

  function parseBoundedIntInput(el, label, min, max, legacyRaw) {
    if (!el || el.value === undefined || el.value === null) {
      return { status: "empty", value: null };
    }
    const raw = String(el.value).trim();
    if (raw === "") {
      return { status: "empty", value: null };
    }
    if (!/^\d+$/.test(raw)) {
      if (legacyRaw !== undefined && legacyRaw !== null && raw === String(legacyRaw)) {
        return { status: "legacy_unchanged", value: null };
      }
      return {
        status: "invalid",
        value: null,
        error: label + " must be an integer between " + String(min) + " and " + String(max) + ".",
      };
    }
    const num = Number(raw);
    if (!Number.isInteger(num) || num < min || num > max) {
      if (legacyRaw !== undefined && legacyRaw !== null && raw === String(legacyRaw)) {
        return { status: "legacy_unchanged", value: null };
      }
      return {
        status: "invalid",
        value: null,
        error: label + " must be an integer between " + String(min) + " and " + String(max) + ".",
      };
    }
    return { status: "valid", value: num };
  }

  function updateSwarmConcurrencyHint() {
    const hintEl = byId("swarm-concurrency-hint");
    if (!hintEl) {
      return;
    }
    const enabledCount = countEnabledAgents(lastSnapshot);
    if (!lastSnapshot || enabledCount < 1) {
      hintEl.textContent = "";
      hintEl.classList.add("hidden");
      return;
    }
    const workersEl = byId("swarm-max-workers");
    const capEl = byId("swarm-per-cli-cap");
    const workersRaw =
      workersEl && workersEl.value !== undefined ? String(workersEl.value).trim() : "";
    const capRaw =
      capEl && capEl.value !== undefined ? String(capEl.value).trim() : "";
    const workersVal = /^\d+$/.test(workersRaw)
      ? Number(workersRaw)
      : (lastSwarmConfig && Number(lastSwarmConfig.max_total_workers)) || 3;
    const capVal = /^\d+$/.test(capRaw)
      ? Number(capRaw)
      : (lastSwarmConfig && Number(lastSwarmConfig.max_concurrent_per_cli)) || 1;

    const legacyExceeds = Boolean(
      (lastSwarmConfig &&
        (Number(lastSwarmConfig.max_total_workers) > 6 ||
          Number(lastSwarmConfig.max_concurrent_per_cli) > 4)) ||
        workersVal > 6 ||
        capVal > 4
    );

    const effectiveCap = Math.max(1, Math.min(capVal, 4));
    const effectiveSlots = Math.max(1, Math.min(workersVal, 6));
    const maxConcurrentTurns = enabledCount * effectiveCap;
    const parts = [];

    if (effectiveSlots > maxConcurrentTurns) {
      parts.push(
        "Max " +
          String(maxConcurrentTurns) +
          " concurrent worker LLM turns (" +
          String(enabledCount) +
          " CLIs x " +
          String(effectiveCap) +
          " per-CLI); up to " +
          String(effectiveSlots) +
          " pipelined slots across coding, Tier-1, and verifying"
      );
    }
    if (legacyExceeds) {
      parts.push("Legacy config exceeds 1..6 / 1..4 caps (runtime clamps safely)");
    }

    if (parts.length > 0) {
      hintEl.textContent = parts.join(" | ");
      hintEl.classList.remove("hidden");
    } else {
      hintEl.textContent = "";
      hintEl.classList.add("hidden");
    }
  }

  function renderSwarmRoleSelects(state) {
    const agents = state && Array.isArray(state.agents) ? state.agents : [];
    const names = [];
    for (let i = 0; i < agents.length; i += 1) {
      if (agents[i] && agents[i].name && agents[i].enabled !== false) {
        names.push(String(agents[i].name));
      }
    }
    const sig = names.join(",");
    const orchSel = byId("swarm-orchestrator-select");
    const verSel = byId("swarm-verifier-select");

    if (orchSel && verSel && swarmRoleSelectSig !== sig) {
      swarmRoleSelectSig = sig;
      const prevOrch = String(orchSel.value || "");
      const prevVer = String(verSel.value || "");
      const selects = [
        {
          el: orchSel,
          prev: prevOrch,
          fallbackIdx: 0,
          configVal:
            lastSwarmConfig && lastSwarmConfig.orchestrator_agent
              ? String(lastSwarmConfig.orchestrator_agent)
              : "",
        },
        {
          el: verSel,
          prev: prevVer,
          fallbackIdx: names.length > 1 ? 1 : 0,
          configVal:
            lastSwarmConfig && lastSwarmConfig.verifier_agent
              ? String(lastSwarmConfig.verifier_agent)
              : "",
        },
      ];
      for (let s = 0; s < selects.length; s += 1) {
        const cfg = selects[s];
        clearChildren(cfg.el);
        if (names.length === 0) {
          const emptyOpt = document.createElement("option");
          emptyOpt.value = "";
          emptyOpt.textContent = "No enabled agents";
          emptyOpt.disabled = true;
          emptyOpt.selected = true;
          cfg.el.appendChild(emptyOpt);
          cfg.el.value = "";
        } else {
          for (let i = 0; i < names.length; i += 1) {
            const opt = document.createElement("option");
            opt.value = names[i];
            opt.textContent = names[i];
            cfg.el.appendChild(opt);
          }
          const cfgPreferred = !swarmConfigDirty && cfg.configVal ? cfg.configVal : "";
          if (cfgPreferred && names.indexOf(cfgPreferred) !== -1) {
            cfg.el.value = cfgPreferred;
          } else if (cfg.prev && names.indexOf(cfg.prev) !== -1) {
            cfg.el.value = cfg.prev;
          } else {
            cfg.el.value = names[cfg.fallbackIdx] || names[0];
          }
        }
      }
    }

    const injectDlg = byId("swarm-inject-dialog");
    const prefSel = byId("swarm-inject-preferred");
    if (
      prefSel &&
      !isSwarmDialogOpen(injectDlg) &&
      swarmInjectPreferredSig !== sig
    ) {
      swarmInjectPreferredSig = sig;
      const prevPref = String(prefSel.value || "");
      clearChildren(prefSel);
      const autoOpt = document.createElement("option");
      autoOpt.value = "";
      autoOpt.textContent = "Auto (any enabled)";
      prefSel.appendChild(autoOpt);
      for (let i = 0; i < names.length; i += 1) {
        const opt = document.createElement("option");
        opt.value = names[i];
        opt.textContent = names[i];
        prefSel.appendChild(opt);
      }
      prefSel.value = prevPref && names.indexOf(prevPref) !== -1 ? prevPref : "";
    }
  }

  function isSwarmEntryAllowed(roleKey, taskIdNum, agentName, swarmState) {
    if (!swarmState) {
      return true;
    }
    const run = swarmState.run;
    if (!run || !run.status) {
      return false;
    }
    const runStatus = String(run.status).toUpperCase();
    if (runStatus !== "RUNNING" && runStatus !== "PAUSING") {
      return false;
    }
    if (taskIdNum === 0) {
      return roleKey === "orchestrator";
    }
    if (taskIdNum > 0) {
      const task = findSwarmTask(swarmState, taskIdNum);
      if (!task) {
        return false;
      }
      const tst = String(task.status || "").toUpperCase();
      if (roleKey === "verifier") {
        return (
          tst === "VERIFYING" &&
          Boolean(task.verifier_agent) &&
          String(task.verifier_agent) === agentName
        );
      }
      if (roleKey === "worker") {
        return (
          tst === "RUNNING" &&
          Boolean(task.assigned_agent) &&
          String(task.assigned_agent) === agentName
        );
      }
      return false;
    }
    return false;
  }

  function reconcileSwarmActivityWithState(swarmState) {
    const run = swarmState && swarmState.run ? swarmState.run : null;
    if (!run) {
      swarmActivity = Object.create(null);
      return;
    }
    const runStatus = String(run.status || "").toUpperCase();
    const isLiveRun = runStatus === "RUNNING" || runStatus === "PAUSING";
    const taskById = Object.create(null);
    const tasks = Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    for (let i = 0; i < tasks.length; i += 1) {
      if (tasks[i] && tasks[i].id !== undefined && tasks[i].id !== null) {
        taskById[String(tasks[i].id)] = tasks[i];
      }
    }

    const keys = Object.keys(swarmActivity);
    for (let i = 0; i < keys.length; i += 1) {
      const k = keys[i];
      const rec = swarmActivity[k];
      if (!rec) {
        continue;
      }
      if (!isLiveRun) {
        rec.settled = true;
        const wasFault = rec.settledReason === "fault";
        if (rec.role === "orchestrator") {
          rec.activity =
            runStatus === "COMPLETED"
              ? "done"
              : runStatus === "FAILED" || runStatus === "INTERRUPTED"
                ? "error"
                : "idle";
        } else {
          const t = taskById[String(rec.taskId)];
          const tst = t ? String(t.status || "").toUpperCase() : "";
          rec.activity =
            tst === "FINISHED"
              ? "done"
              : tst === "REDO" || tst === "INVALID" || tst === "UNFINISHED" || tst === "INTERRUPTED"
                ? "error"
                : "idle";
        }
        rec.settledReason =
          rec.activity === "error"
            ? "fault"
            : rec.activity === "done"
              ? "done"
              : null;
        if (rec.activity !== "error" || !wasFault) {
          rec.detail = "";
        }
        continue;
      }
      if (rec.role === "orchestrator" && rec.taskId === 0) {
        continue;
      }
      if (rec.taskId > 0) {
        const t = taskById[String(rec.taskId)];
        const tst = t ? String(t.status || "").toUpperCase() : "";
        const expectedAgent =
          rec.role === "verifier"
            ? t && t.verifier_agent
              ? String(t.verifier_agent)
              : ""
            : rec.role === "worker"
              ? t && t.assigned_agent
                ? String(t.assigned_agent)
                : ""
              : "";
        const expectedStatus = rec.role === "verifier" ? "VERIFYING" : "RUNNING";
        if (
          rec.role === "verifier" &&
          tst === "VERIFYING" &&
          rec.settledReason === "fault"
        ) {
          continue;
        }
        if (tst !== expectedStatus || !expectedAgent || expectedAgent !== rec.agentName) {
          delete swarmActivity[k];
        }
      } else {
        delete swarmActivity[k];
      }
    }
  }

  function evaluateSwarmButton(action, btn, state, swarmState) {
    if (action === "diff") {
      const hasDiff =
        (btn.dataset && btn.dataset.hasDiff === "1") ||
        (typeof btn.getAttribute === "function" && btn.getAttribute("data-has-diff") === "1");
      return { enabled: Boolean(hasDiff), hint: hasDiff ? "" : "No task diff recorded yet" };
    }

    const run = swarmState && swarmState.run ? swarmState.run : null;
    const runStatus = run && run.status ? String(run.status).toUpperCase() : "";
    const isLiveRun = runStatus === "RUNNING" || runStatus === "PAUSING";
    const mutatingActions = {
      start: true,
      config: true,
      pause: true,
      pause_immediate: true,
      resume: true,
      cancel: true,
      inject: true,
      "inject-submit": true,
      edit: true,
      override: true,
      "task-cancel": true,
      "edit-submit": true,
      "override-submit": true,
      promote: true,
      clean: true,
    };
    if (!mutatingActions[action]) {
      return null;
    }

    if (!state || typeof state !== "object") {
      return { enabled: false, hint: "Waiting for domain state" };
    }
    if (actionInFlight) {
      return { enabled: false, hint: "Action in progress" };
    }
    if (Boolean(state.lease_active) && !isLiveRun) {
      return { enabled: false, hint: "External domain lease active" };
    }

    const isTerminalRun =
      runStatus === "COMPLETED" ||
      runStatus === "FAILED" ||
      runStatus === "CANCELLED";
    const isCleaned = Boolean(run && run.cleaned_at);
    const isPromoted = Boolean(run && run.promoted_at);
    const tasks = swarmState && Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    let finishedCount = 0;
    for (let i = 0; i < tasks.length; i += 1) {
      if (tasks[i] && String(tasks[i].status || "").toUpperCase() === "FINISHED") {
        finishedCount += 1;
      }
    }
    const enabledAgents = countEnabledAgents(state);

    if (action === "start") {
      if (swarmConfigInFlight) {
        return { enabled: false, hint: "Saving swarm config..." };
      }
      if (healthCheckInFlight || Object.keys(reprobingAgents).length > 0) {
        return { enabled: false, hint: "Health check in progress" };
      }
      const roomStatus =
        state.room && state.room.status ? String(state.room.status).toUpperCase() : "";
      if (roomStatus === "ERROR") {
        return {
          enabled: false,
          hint: "Domain status is ERROR — recover via Retry Round or rika doctor before starting Swarm",
        };
      }
      if (enabledAgents < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      if (run && isLiveRun) {
        return { enabled: false, hint: "Swarm run is currently " + runStatus };
      }
      if (run && !isTerminalRun && !isCleaned && !isPromoted) {
        return {
          enabled: false,
          hint: "Resume, promote, or clean existing " + runStatus + " swarm first",
        };
      }
      return { enabled: true, hint: "" };
    }

    if (action === "config") {
      if (swarmConfigInFlight) {
        return { enabled: false, hint: "Saving swarm config..." };
      }
      if (healthCheckInFlight || Object.keys(reprobingAgents).length > 0) {
        return { enabled: false, hint: "Health check in progress" };
      }
      if (enabledAgents < 1) {
        return { enabled: false, hint: "Enable at least one agent" };
      }
      if (run && isLiveRun) {
        return { enabled: false, hint: "Pause or finish swarm before saving config" };
      }
      return { enabled: true, hint: "" };
    }

    if (action === "pause") {
      const ok = Boolean(run && runStatus === "RUNNING");
      return { enabled: ok, hint: ok ? "" : "Requires RUNNING swarm" };
    }

    if (action === "pause_immediate") {
      const ok = Boolean(run && isLiveRun);
      return { enabled: ok, hint: ok ? "" : "Requires RUNNING or PAUSING swarm" };
    }

    if (action === "resume") {
      const ok = Boolean(
        run &&
          !isCleaned &&
          (runStatus === "PAUSING" ||
            runStatus === "PAUSED" ||
            runStatus === "INTERRUPTED")
      );
      return {
        enabled: ok,
        hint: ok ? "" : "Requires PAUSING, PAUSED, or INTERRUPTED swarm",
      };
    }

    if (action === "cancel") {
      const ok = Boolean(
        run &&
          !isCleaned &&
          (isLiveRun || runStatus === "PAUSED" || runStatus === "INTERRUPTED")
      );
      return {
        enabled: ok,
        hint: ok ? "" : "Requires active, paused, or interrupted swarm",
      };
    }

    if (action === "inject" || action === "inject-submit") {
      const ok = Boolean(
        run &&
          !isCleaned &&
          (isLiveRun || runStatus === "PAUSED" || runStatus === "INTERRUPTED")
      );
      return {
        enabled: ok,
        hint: ok ? "" : "Requires active, paused, or interrupted swarm",
      };
    }

    if (action === "edit" || action === "override" || action === "task-cancel") {
      if (!run || isCleaned || isTerminalRun) {
        return { enabled: false, hint: "Swarm run is inactive or terminal" };
      }
      const tid = Number(
        (btn.dataset && btn.dataset.taskId) ||
          (typeof btn.getAttribute === "function" ? btn.getAttribute("data-task-id") : 0) ||
          0
      );
      const task = findSwarmTask(swarmState, tid);
      if (!task) {
        return { enabled: false, hint: "Task not found" };
      }
      const tst = String(task.status || "").toUpperCase();
      if (action === "edit") {
        const ok = Boolean(SWARM_EDITABLE_STATUSES[tst]);
        return {
          enabled: ok,
          hint: ok ? "" : "Cannot edit task in status " + tst,
        };
      }
      if (action === "task-cancel") {
        const ok =
          tst !== "RUNNING" &&
          tst !== "VERIFYING" &&
          tst !== "FINISHED" &&
          tst !== "CANCELLED" &&
          tst !== "INVALID";
        return {
          enabled: ok,
          hint: ok ? "" : "Cannot cancel task in status " + tst,
        };
      }
      const ok = tst !== "RUNNING" && tst !== "VERIFYING" && tst !== "FINISHED";
      return {
        enabled: ok,
        hint: ok ? "" : "Cannot override task in status " + tst,
      };
    }

    if (action === "edit-submit" || action === "override-submit") {
      const ok = Boolean(run && !isCleaned && !isTerminalRun);
      return { enabled: ok, hint: ok ? "" : "Swarm run is terminal" };
    }

    if (action === "promote") {
      if (!run || isCleaned) {
        return { enabled: false, hint: "No uncleaned swarm run to promote" };
      }
      if (isLiveRun) {
        return { enabled: false, hint: "Pause or finish swarm before promoting" };
      }
      if (finishedCount < 1) {
        return { enabled: false, hint: "No FINISHED tasks to promote" };
      }
      return { enabled: true, hint: "" };
    }

    if (action === "clean") {
      if (run && isLiveRun) {
        return { enabled: false, hint: "Pause or cancel swarm before cleaning" };
      }
      return { enabled: true, hint: "" };
    }

    return null;
  }

  function updateSwarmAvailability(state, swarmState) {
    const buttons = document.querySelectorAll("button[data-swarm-action]");
    if (!buttons || buttons.length === 0) {
      return;
    }
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const action =
        (btn.dataset && btn.dataset.swarmAction) ||
        (typeof btn.getAttribute === "function"
          ? btn.getAttribute("data-swarm-action")
          : "") ||
        "";
      const res = evaluateSwarmButton(action, btn, state, swarmState);
      if (res) {
        setActionButtonState(btn, res.enabled, res.hint);
      }
    }
  }

  function formatSwarmRedoLabel(redoCount, stalledCount, pendingControlCount) {
    return (
      "RE-DO / ATTENTION (redo: " +
      String(redoCount) +
      " | stalled: " +
      String(stalledCount) +
      " | pending: " +
      String(pendingControlCount) +
      ")"
    );
  }

  function buildSwarmRedoArc(redoCount, stalledCount, pendingControlCount) {
    const row = document.createElement("div");
    const isActive = redoCount > 0 || stalledCount > 0 || pendingControlCount > 0;
    row.className = "swarm-redo-arc-row" + (isActive ? " is-active" : "");

    const label = document.createElement("span");
    label.className = "swarm-redo-label";
    label.textContent = formatSwarmRedoLabel(
      redoCount,
      stalledCount,
      pendingControlCount
    );
    row.appendChild(label);

    const svg = createSvgEl("svg");
    svg.setAttribute("class", "swarm-redo-arc-svg");
    svg.setAttribute("viewBox", "0 0 600 36");
    svg.setAttribute("aria-hidden", "true");

    const arcPath = createSvgEl("path");
    arcPath.setAttribute("class", "swarm-redo-arc-path");
    arcPath.setAttribute("d", "M 560 20 Q 300 4 40 20");
    svg.appendChild(arcPath);

    const packet = createSvgEl("circle");
    packet.setAttribute("class", "rika-anim swarm-redo-packet");
    packet.setAttribute("cx", "560");
    packet.setAttribute("cy", "20");
    packet.setAttribute("r", "4");
    svg.appendChild(packet);

    row.appendChild(svg);
    row._redoLabelEl = label;
    return row;
  }

  function renderSwarmControlsMeta(swarmState) {
    const metaEl = byId("swarm-run-meta");
    if (!metaEl) {
      return;
    }
    const run = swarmState && swarmState.run ? swarmState.run : null;
    clearChildren(metaEl);
    if (!run) {
      metaEl.textContent = "No active swarm run.";
      return;
    }
    const status = String(run.status || "IDLE").toUpperCase();
    metaEl.appendChild(makeBadge(status, statusBadgeVariant(status)));
    const info = document.createElement("span");
    info.textContent =
      "Run " +
      String(run.id || "-") +
      " | Cycle " +
      String(run.cycle_count || 0) +
      " | Turns " +
      String(run.total_llm_turns || 0);
    metaEl.appendChild(info);

    const tier1 = deriveTier1StatusBadge(swarmState);
    if (tier1.text !== "-") {
      metaEl.appendChild(makeBadge("Tier 1: " + tier1.text, tier1.variant));
    }
    const crossCli = deriveCrossCliSummary(swarmState);
    if (crossCli) {
      metaEl.appendChild(makeBadge(crossCli.text, crossCli.variant));
    }
  }

  function resolveSwarmRoleActivity(role, taskId, agentName, fallbackActivity, fallbackDetail) {
    const key = makeSwarmActivityKey(role, taskId, agentName);
    const rec = swarmActivity[key];
    if (rec && rec.activity) {
      return {
        activity: rec.activity,
        detail: rec.detail || fallbackDetail,
        subActivity: rec.subActivity || "",
        active: !rec.settled && Boolean(ANIMATED_WORK_STATES[rec.activity]),
      };
    }
    return {
      activity: fallbackActivity,
      detail: fallbackDetail,
      subActivity: "",
      active: Boolean(ANIMATED_WORK_STATES[fallbackActivity]),
    };
  }

  function clampInt(val, min, max, fallback) {
    const num = Number(val);
    if (!Number.isFinite(num)) {
      return fallback;
    }
    const intVal = Math.trunc(num);
    if (intVal < min) {
      return min;
    }
    if (intVal > max) {
      return max;
    }
    return intVal;
  }

  function getEarliestOpenAttemptInfo(taskId, attempts) {
    if (!Array.isArray(attempts)) {
      return null;
    }
    const targetId = Number(taskId);
    let bestStarted = null;
    let bestAttId = Infinity;
    let found = false;
    for (let i = 0; i < attempts.length; i += 1) {
      const att = attempts[i];
      if (!att || Number(att.task_id) !== targetId) {
        continue;
      }
      if (att.finished_at) {
        continue;
      }
      if (String(att.outcome || "").toUpperCase() !== "RUNNING") {
        continue;
      }
      const attIdNum = Number(att.id);
      const safeAttId = Number.isFinite(attIdNum) ? attIdNum : i;
      const started =
        typeof att.started_at === "string" && att.started_at.trim()
          ? att.started_at.trim()
          : null;
      if (!found) {
        found = true;
        bestStarted = started;
        bestAttId = safeAttId;
      } else if (started !== null && bestStarted !== null && started !== bestStarted) {
        if (started < bestStarted) {
          bestStarted = started;
          bestAttId = safeAttId;
        }
      } else if (safeAttId < bestAttId) {
        bestStarted = started;
        bestAttId = safeAttId;
      }
    }
    return found ? { startedAt: bestStarted, attemptId: bestAttId } : null;
  }

  function compareTasksByOpenAttempt(a, b, attempts) {
    const aInfo = getEarliestOpenAttemptInfo(a.id, attempts);
    const bInfo = getEarliestOpenAttemptInfo(b.id, attempts);
    if (aInfo && !bInfo) {
      return -1;
    }
    if (!aInfo && bInfo) {
      return 1;
    }
    if (aInfo && bInfo) {
      if (
        aInfo.startedAt !== null &&
        bInfo.startedAt !== null &&
        aInfo.startedAt !== bInfo.startedAt
      ) {
        return aInfo.startedAt < bInfo.startedAt ? -1 : 1;
      }
      if (aInfo.attemptId !== bInfo.attemptId) {
        return aInfo.attemptId - bInfo.attemptId;
      }
    }
    return Number(a.id) - Number(b.id);
  }

  function readSanitizedSwarmSlots(storageKey, slotCount) {
    const out = Object.create(null);
    if (!storageKey || typeof sessionStorage === "undefined" || !sessionStorage) {
      return out;
    }
    let raw = null;
    try {
      raw = sessionStorage.getItem(storageKey);
    } catch (err) {
      return out;
    }
    if (!raw || typeof raw !== "string") {
      return out;
    }
    let parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (err) {
      return out;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return out;
    }
    const keys = Object.keys(parsed);
    for (let i = 0; i < keys.length; i += 1) {
      const k = keys[i];
      if (!/^\d+$/.test(k)) {
        continue;
      }
      const val = parsed[k];
      if (
        typeof val === "number" &&
        Number.isInteger(val) &&
        val >= 0 &&
        val < slotCount
      ) {
        out[k] = val;
      }
    }
    return out;
  }

  function writeSwarmSlotsToStorage(storageKey, mapObj) {
    if (!storageKey || typeof sessionStorage === "undefined" || !sessionStorage) {
      return;
    }
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(mapObj));
    } catch (err) {
      // Ignore storage availability errors.
    }
  }

  function clearSwarmSlotStorage(runId) {
    if (!runId || typeof sessionStorage === "undefined" || !sessionStorage) {
      return;
    }
    try {
      sessionStorage.removeItem("rika.swarmSlots." + String(runId));
    } catch (err) {
      // Ignore storage errors.
    }
  }

  function assignSwarmSlots(runId, activeTasks, attempts, slotCount) {
    const safeRunId = runId ? String(runId) : "";
    const storageKey = safeRunId ? "rika.swarmSlots." + safeRunId : "";
    if (!safeRunId || (swarmSlotRunId !== null && swarmSlotRunId !== safeRunId)) {
      if (swarmSlotRunId !== null && swarmSlotRunId !== safeRunId) {
        clearSwarmSlotStorage(swarmSlotRunId);
      }
      swarmSlotMap = Object.create(null);
      swarmSlotRunId = null;
    }

    let candidateMap = swarmSlotMap;
    if (safeRunId && swarmSlotRunId !== safeRunId) {
      swarmSlotRunId = safeRunId;
      candidateMap = readSanitizedSwarmSlots(storageKey, slotCount);
    } else if (safeRunId && Object.keys(swarmSlotMap).length === 0) {
      const restored = readSanitizedSwarmSlots(storageKey, slotCount);
      if (Object.keys(restored).length > 0) {
        candidateMap = restored;
      }
    }

    const sortedById = activeTasks.slice().sort(function (a, b) {
      return Number(a.id) - Number(b.id);
    });
    const nextMap = Object.create(null);
    const usedSlots = Object.create(null);
    const slots = [];
    for (let i = 0; i < slotCount; i += 1) {
      slots.push(null);
    }

    const unassigned = [];
    for (let i = 0; i < sortedById.length; i += 1) {
      const t = sortedById[i];
      const tidStr = String(t.id);
      const claimed = Object.prototype.hasOwnProperty.call(candidateMap, tidStr)
        ? candidateMap[tidStr]
        : -1;
      if (
        typeof claimed === "number" &&
        Number.isInteger(claimed) &&
        claimed >= 0 &&
        claimed < slotCount &&
        !usedSlots[claimed]
      ) {
        nextMap[tidStr] = claimed;
        usedSlots[claimed] = true;
        slots[claimed] = t;
      } else {
        unassigned.push(t);
      }
    }

    unassigned.sort(function (a, b) {
      return compareTasksByOpenAttempt(a, b, attempts);
    });

    let scanIdx = 0;
    for (let i = 0; i < unassigned.length; i += 1) {
      while (scanIdx < slotCount && usedSlots[scanIdx]) {
        scanIdx += 1;
      }
      if (scanIdx >= slotCount) {
        break;
      }
      const t = unassigned[i];
      nextMap[String(t.id)] = scanIdx;
      usedSlots[scanIdx] = true;
      slots[scanIdx] = t;
    }

    swarmSlotMap = nextMap;
    if (storageKey) {
      writeSwarmSlotsToStorage(storageKey, nextMap);
    }
    return slots;
  }

  function findActiveOrchestratorTelemetryAgent(preferredAgent) {
    const keys = Object.keys(swarmActivity);
    const preferred = preferredAgent ? String(preferredAgent) : "";
    let preferredNonFault = "";
    let preferredFault = "";
    let backupFault = "";
    for (let i = 0; i < keys.length; i += 1) {
      const rec = swarmActivity[keys[i]];
      if (!rec || rec.role !== "orchestrator" || rec.taskId !== 0 || !rec.agentName) {
        continue;
      }
      const recName = String(rec.agentName);
      if (!rec.settled) {
        return recName;
      }
      if (rec.settledReason === "fault") {
        if (preferred && recName === preferred) {
          preferredFault = recName;
        } else if (!backupFault) {
          backupFault = recName;
        }
      } else if (preferred && recName === preferred) {
        preferredNonFault = recName;
      }
    }
    return preferredFault || preferredNonFault || backupFault;
  }

  function findLiveVerifierEntry(verifyingTasks) {
    if (!Array.isArray(verifyingTasks) || verifyingTasks.length === 0) {
      return null;
    }
    const keys = Object.keys(swarmActivity);
    for (let i = 0; i < verifyingTasks.length; i += 1) {
      const vt = verifyingTasks[i];
      const vtId = Number(vt.id);
      for (let j = 0; j < keys.length; j += 1) {
        const rec = swarmActivity[keys[j]];
        if (
          rec &&
          !rec.settled &&
          rec.role === "verifier" &&
          rec.taskId === vtId &&
          rec.agentName &&
          (!vt.verifier_agent || String(vt.verifier_agent) === rec.agentName)
        ) {
          return rec;
        }
      }
    }
    for (let i = 0; i < verifyingTasks.length; i += 1) {
      const vt = verifyingTasks[i];
      const vtId = Number(vt.id);
      let fallbackFault = null;
      for (let j = 0; j < keys.length; j += 1) {
        const rec = swarmActivity[keys[j]];
        if (
          rec &&
          rec.role === "verifier" &&
          rec.taskId === vtId &&
          rec.agentName &&
          rec.settledReason === "fault"
        ) {
          if (vt.verifier_agent && rec.agentName === String(vt.verifier_agent)) {
            return rec;
          }
          if (!fallbackFault) {
            fallbackFault = rec;
          }
        }
      }
      if (fallbackFault) {
        return fallbackFault;
      }
    }
    return null;
  }

  function updateSwarmWorkerCard(card, slotIndex, task, verAgent, isLiveRun, emptyCtx) {
    const refs = card._workerRefs;
    const slotLabel = "Slot " + String(slotIndex + 1);
    const runStatus = String((emptyCtx && emptyCtx.runStatus) || "IDLE").toUpperCase();
    if (!task) {
      if (card.dataset) {
        delete card.dataset.taskId;
      }
      if (typeof card.removeAttribute === "function") {
        card.removeAttribute("data-task-id");
      }
      const ctx = emptyCtx || {};
      const run = ctx.run || null;
      const tasksLen = Number(ctx.tasksLen || 0);
      const finishedCount = Number(ctx.finishedCount || 0);
      const queuedCount = Number(ctx.queuedCount || 0);
      const stalledCount = Number(ctx.stalledCount || 0);
      const stalledOrFailed =
        runStatus === "FAILED" ||
        runStatus === "INTERRUPTED" ||
        (!isLiveRun && stalledCount > 0);
      const emptyState = stalledOrFailed
        ? "fault"
        : runStatus === "COMPLETED" || (tasksLen > 0 && finishedCount === tasksLen)
          ? "done"
          : "idle";

      card.className =
        "swarm-worker-card is-empty-slot state-" +
        (emptyState === "fault" ? "error" : emptyState);
      refs.cardTitle.textContent = slotLabel;
      if (emptyState === "done") {
        refs.statusBadge.className = "badge badge-ok";
        refs.statusBadge.textContent = "DONE";
        refs.ticker.textContent = "All tasks verified";
      } else if (emptyState === "fault") {
        refs.statusBadge.className = "badge badge-err";
        refs.statusBadge.textContent = "FAULT";
        refs.ticker.textContent = "Run halted";
      } else {
        refs.statusBadge.className = "badge badge-neutral";
        refs.statusBadge.textContent = "IDLE";
        refs.ticker.textContent =
          isLiveRun && queuedCount > 0 ? "Waiting for queued task" : "Idle slot";
      }
      refs.meta.textContent = run
        ? String(queuedCount) + " queued | " + String(tasksLen) + " total"
        : "Ready for parallel dispatch";
      applyChibiBotAttributes(card, refs.botSvg, {
        state: emptyState,
        active: false,
        role: "worker",
        adapter: "neutral",
      });
      return;
    }

    const tidStr = String(task.id);
    card.dataset.taskId = tidStr;
    card.setAttribute("data-task-id", tidStr);
    const tst = String(task.status || "").toUpperCase();
    const taskKeyText = task.task_key ? " " + String(task.task_key) : "";
    refs.cardTitle.textContent = slotLabel + " | #" + tidStr + taskKeyText;
    refs.statusBadge.className = "badge " + statusBadgeVariant(tst);
    refs.statusBadge.textContent = tst;

    if (tst === "VERIFYING") {
      const verAgentName = String(task.verifier_agent || verAgent || "codex");
      const handoffWorkerAgent = String(
        task.assigned_agent || task.preferred_agent || "worker"
      );
      card.className = "swarm-worker-card state-handoff is-handoff";
      refs.ticker.textContent = "Handed off \u2192 " + verAgentName;
      refs.meta.textContent =
        "worker: " + handoffWorkerAgent + " \u2192 verifier: " + verAgentName;
      applyChibiBotAttributes(card, refs.botSvg, {
        state: "handoff",
        active: false,
        role: "worker",
        adapter: resolveAgentAdapter(handoffWorkerAgent),
      });
      return;
    }

    const workerAgent = String(task.assigned_agent || task.preferred_agent || "worker");
    const fallbackWorkerDetail =
      !isLiveRun && runStatus === "PAUSED"
        ? "Paused on #" + tidStr
        : "Working on #" + tidStr;
    const live = resolveSwarmRoleActivity(
      "worker",
      task.id,
      workerAgent,
      "coding",
      fallbackWorkerDetail
    );
    const faultActive =
      live.activity === "retrying" ||
      live.activity === "cooldown" ||
      (live.activity === "error" && isLiveRun);

    card.className =
      "swarm-worker-card state-" +
      live.activity +
      (live.active ? " card-active" : "") +
      (faultActive ? " card-fault-active" : "");
    refs.ticker.textContent = formatActivityCaption(
      live.detail,
      live.activity,
      "worker"
    );
    const pathsText = Array.isArray(task.allowed_paths)
      ? task.allowed_paths.join(", ")
      : "*";
    refs.meta.textContent = "worker: " + workerAgent + " | paths: " + pathsText;

    applyChibiBotAttributes(card, refs.botSvg, {
      state: resolveChibiBotState(live.activity, "worker"),
      active: Boolean(live.active),
      role: "worker",
      adapter: resolveAgentAdapter(workerAgent),
    });
  }

  function buildSwarmWorkerCard(slotIndex, task, verAgent, isLiveRun, emptyCtx) {
    const card = document.createElement("article");

    const hdr = document.createElement("div");
    hdr.className = "swarm-node-header";
    const cardTitle = document.createElement("span");
    cardTitle.className = "cyber-card-name";
    hdr.appendChild(cardTitle);
    const statusBadge = makeBadge("", "badge-neutral");
    hdr.appendChild(statusBadge);
    card.appendChild(hdr);

    const botSvg = buildChibiBotSvg();
    card.appendChild(botSvg);

    const ticker = document.createElement("div");
    ticker.className = "stage-activity-ticker";
    card.appendChild(ticker);

    const meta = document.createElement("div");
    meta.className = "stage-model-meta";
    card.appendChild(meta);

    card._workerRefs = {
      cardTitle: cardTitle,
      statusBadge: statusBadge,
      botSvg: botSvg,
      ticker: ticker,
      meta: meta,
    };
    updateSwarmWorkerCard(card, slotIndex, task, verAgent, isLiveRun, emptyCtx);
    return card;
  }

  function renderSwarmTopology(swarmState) {
    const topoEl = byId("swarm-topology");
    if (!topoEl) {
      return;
    }

    const run = swarmState && swarmState.run ? swarmState.run : null;
    const tasks = swarmState && Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    const controls =
      swarmState && Array.isArray(swarmState.controls) ? swarmState.controls : [];
    const attempts =
      swarmState && Array.isArray(swarmState.attempts) ? swarmState.attempts : [];

    const runStatus = run && run.status ? String(run.status).toUpperCase() : "IDLE";
    const isLiveRun = runStatus === "RUNNING" || runStatus === "PAUSING";
    const baseOrchAgent =
      (run && run.orchestrator_agent) ||
      (byId("swarm-orchestrator-select") && byId("swarm-orchestrator-select").value) ||
      "agy";
    const standbyVerAgent =
      (byId("swarm-verifier-select") && byId("swarm-verifier-select").value) ||
      "codex";
    const baseVerAgent = (run && run.verifier_agent) || standbyVerAgent;

    const activeTasks = [];
    const verifyingTasks = [];
    let runningCount = 0;
    let finishedCount = 0;
    let queuedCount = 0;
    let redoCount = 0;
    let stalledCount = 0;
    let verifyingCount = 0;
    for (let i = 0; i < tasks.length; i += 1) {
      const t = tasks[i];
      if (!t) {
        continue;
      }
      const st = String(t.status || "").toUpperCase();
      if (st === "RUNNING" || st === "VERIFYING") {
        activeTasks.push(t);
      }
      if (st === "RUNNING") {
        runningCount += 1;
      } else if (st === "VERIFYING") {
        verifyingCount += 1;
        verifyingTasks.push(t);
      } else if (st === "QUEUED") {
        queuedCount += 1;
      } else if (st === "REDO") {
        redoCount += 1;
      } else if (st === "UNFINISHED" || st === "INTERRUPTED") {
        stalledCount += 1;
      } else if (st === "FINISHED") {
        finishedCount += 1;
      }
    }
    verifyingTasks.sort(function (a, b) {
      return compareTasksByOpenAttempt(a, b, attempts);
    });

    let pendingControls = 0;
    for (let i = 0; i < controls.length; i += 1) {
      if (controls[i] && String(controls[i].status || "").toUpperCase() === "PENDING") {
        pendingControls += 1;
      }
    }

    const configuredSlots = clampInt(
      (run && run.max_total_workers) ||
        (lastSwarmConfig && lastSwarmConfig.max_total_workers) ||
        3,
      1,
      6,
      3
    );
    const slotCount = Math.max(configuredSlots, activeTasks.length);
    const slots = assignSwarmSlots(
      run ? run.id : null,
      activeTasks,
      attempts,
      slotCount
    );
    const topoKey = [run ? String(run.id || "") : "", String(slotCount)].join("|");

    // Orchestrator derived state
    const orchTelemetryAgent =
      isLiveRun || runStatus === "FAILED" || runStatus === "INTERRUPTED"
        ? findActiveOrchestratorTelemetryAgent(baseOrchAgent)
        : "";
    const orchAgent = orchTelemetryAgent || baseOrchAgent;
    const orchRec =
      swarmActivity[makeSwarmActivityKey("orchestrator", 0, orchAgent)] || null;
    const cycleCount =
      run && run.cycle_count !== undefined && run.cycle_count !== null
        ? Number(run.cycle_count)
        : 0;
    let orchActivity = "idle";
    let orchBotState = "idle";
    let orchActive = false;
    let orchFaultActive = false;
    let orchDetail = "Ready to plan swarm";
    if (isLiveRun) {
      if (orchRec && orchRec.settledReason === "fault") {
        orchActivity = orchRec.activity || "error";
        orchBotState = "fault";
        orchActive = !orchRec.settled && Boolean(ANIMATED_WORK_STATES[orchActivity]);
        orchFaultActive = true;
        const fallbackFault =
          orchActivity === "retrying"
            ? "Retrying orchestrator turn"
            : "Orchestrator error";
        orchDetail = formatActivityCaption(
          orchRec.detail || fallbackFault,
          orchActivity,
          "orchestrator"
        );
      } else if (orchRec && !orchRec.settled) {
        orchActivity = orchRec.activity || "thinking";
        orchBotState = resolveChibiBotState(orchActivity, "orchestrator");
        orchActive = Boolean(ANIMATED_WORK_STATES[orchActivity]);
        orchFaultActive = false;
        orchDetail = formatActivityCaption(
          orchRec.detail,
          orchActivity,
          "orchestrator"
        );
      } else if (runningCount > 0 || verifyingCount > 0 || runStatus === "PAUSING") {
        orchActivity = "monitoring";
        orchBotState = "monitoring";
        orchActive = true;
        orchFaultActive = false;
        orchDetail =
          runStatus === "PAUSING"
            ? "Pausing after active batch..."
            : "Monitoring cycle " +
              String(cycleCount) +
              " (" +
              String(runningCount) +
              " coding, " +
              String(verifyingCount) +
              " verifying)";
      } else {
        orchActivity = "thinking";
        orchBotState = "thinking";
        orchActive = true;
        orchFaultActive = false;
        orchDetail = "Planning cycle " + String(cycleCount);
      }
    } else {
      orchActivity =
        runStatus === "COMPLETED"
          ? "done"
          : runStatus === "FAILED" || runStatus === "INTERRUPTED"
            ? "error"
            : "idle";
      orchBotState = resolveChibiBotState(orchActivity, "orchestrator");
      orchActive = false;
      orchFaultActive = false;
      if (run) {
        if (
          (runStatus === "FAILED" || runStatus === "INTERRUPTED") &&
          orchRec &&
          orchRec.settledReason === "fault" &&
          orchRec.detail
        ) {
          orchDetail = formatActivityCaption(
            orchRec.detail,
            orchActivity,
            "orchestrator"
          );
        } else {
          orchDetail = "Status: " + runStatus;
        }
      }
    }

    // Verifier Precedence Chain
    const liveVerEntry = findLiveVerifierEntry(verifyingTasks);
    let primaryTask = verifyingTasks.length > 0 ? verifyingTasks[0] : null;
    if (liveVerEntry && verifyingTasks.length > 0) {
      for (let i = 0; i < verifyingTasks.length; i += 1) {
        if (Number(verifyingTasks[i].id) === Number(liveVerEntry.taskId)) {
          primaryTask = verifyingTasks[i];
          break;
        }
      }
    }
    const primaryLiveVer =
      liveVerEntry &&
      primaryTask &&
      Number(liveVerEntry.taskId) === Number(primaryTask.id)
        ? liveVerEntry
        : null;
    const verDisplayAgent = String(
      (primaryLiveVer && primaryLiveVer.agentName) ||
        (primaryTask && primaryTask.verifier_agent) ||
        (run && run.verifier_agent) ||
        standbyVerAgent ||
        "codex"
    );
    let verBotState = "idle";
    let verBotActive = false;
    let verFaultActive = false;
    let verStateClass = "idle";
    let verTickerText = "Standby";
    if (verifyingCount > 0 && primaryTask) {
      const rawVerAct =
        primaryLiveVer && primaryLiveVer.activity
          ? String(primaryLiveVer.activity)
          : "validating";
      const verIsFault = Boolean(
        primaryLiveVer &&
          (primaryLiveVer.settledReason === "fault" ||
            rawVerAct === "retrying" ||
            rawVerAct === "cooldown" ||
            rawVerAct === "error")
      );
      verBotState = verIsFault ? "fault" : "verifying";
      verBotActive = verBotState === "verifying";
      verFaultActive = Boolean(
        primaryLiveVer &&
          (rawVerAct === "retrying" ||
            rawVerAct === "cooldown" ||
            (rawVerAct === "error" && isLiveRun))
      );
      verStateClass = rawVerAct;
      const verifierTaskSuffix =
        String(primaryTask.id) +
        (primaryTask.task_key ? " " + String(primaryTask.task_key) : "");
      const fallbackVerDetail =
        !isLiveRun && runStatus === "PAUSED"
          ? "Paused verifying #" + verifierTaskSuffix
          : "Verifying #" + verifierTaskSuffix;
      const rawVerDetail =
        primaryLiveVer && primaryLiveVer.detail
          ? primaryLiveVer.detail
          : fallbackVerDetail;
      verTickerText = formatActivityCaption(
        rawVerDetail,
        verStateClass,
        "verifier"
      );
    } else if (
      runStatus === "FAILED" ||
      runStatus === "INTERRUPTED" ||
      redoCount + stalledCount > 0
    ) {
      verBotState = "fault";
      verBotActive = false;
      verFaultActive = false;
      verStateClass = "error";
      verTickerText = "Attention required";
    } else if (
      runStatus === "COMPLETED" ||
      (tasks.length > 0 && finishedCount === tasks.length)
    ) {
      verBotState = "done";
      verBotActive = false;
      verFaultActive = false;
      verStateClass = "done";
      verTickerText = "All tasks verified";
    }

    const tier1 = deriveTier1StatusBadge(swarmState);
    const crossCli = deriveCrossCliSummary(swarmState);
    const emptyCtx = {
      run: run,
      runStatus: runStatus,
      isLiveRun: isLiveRun,
      tasksLen: tasks.length,
      queuedCount: queuedCount,
      finishedCount: finishedCount,
      stalledCount: stalledCount,
    };

    function patchTopologyInPlace(refs) {
      refs.orchNode.className =
        "swarm-node swarm-node-orchestrator state-" +
        orchActivity +
        (orchActive ? " card-active" : "") +
        (orchFaultActive ? " card-fault-active" : "");
      refs.orchBadge.textContent = orchAgent;
      refs.orchTicker.textContent = orchDetail;
      refs.orchMeta.textContent = run
        ? "Cycle " +
          String(run.cycle_count || 0) +
          " | Turns " +
          String(run.total_llm_turns || 0)
        : "Select roles and click Run Swarm";
      applyChibiBotAttributes(refs.orchNode, refs.orchSvg, {
        state: orchBotState,
        active: Boolean(orchActive),
        role: "orchestrator",
        adapter: resolveAgentAdapter(orchAgent),
      });

      refs.conduit1.classList.toggle("conduit-active", isLiveRun);
      refs.conduit2.classList.toggle(
        "conduit-active",
        verifyingCount > 0 || (isLiveRun && finishedCount > 0)
      );

      for (let i = 0; i < slotCount; i += 1) {
        updateSwarmWorkerCard(
          refs.workerCards[i],
          i,
          slots[i],
          baseVerAgent,
          isLiveRun,
          emptyCtx
        );
      }

      refs.verNode.className =
        "swarm-node swarm-node-verifier state-" +
        verStateClass +
        (verBotActive ? " card-active" : "") +
        (verFaultActive ? " card-fault-active" : "");
      refs.verBadge.textContent = verDisplayAgent;
      refs.verTicker.textContent = verTickerText;
      refs.verTier1Badge.className = "badge " + tier1.variant;
      refs.verTier1Badge.textContent = "Tier 1: " + tier1.text;
      if (crossCli) {
        refs.verCrossCliBadge.className = "badge " + crossCli.variant;
        refs.verCrossCliBadge.textContent = crossCli.text;
      } else {
        refs.verCrossCliBadge.className = "badge badge-neutral hidden";
        refs.verCrossCliBadge.textContent = "";
      }
      if (verifyingTasks.length > 1 && primaryTask) {
        refs.verQueueBadge.className = "badge badge-warn swarm-queue-badge";
        refs.verQueueBadge.textContent =
          "#" +
          String(primaryTask.id) +
          " active (+" +
          String(verifyingTasks.length - 1) +
          " queued)";
      } else {
        refs.verQueueBadge.className = "badge badge-neutral swarm-queue-badge hidden";
        refs.verQueueBadge.textContent = "";
      }
      refs.verMeta.textContent =
        "Finished: " + String(finishedCount) + " / " + String(tasks.length);
      refs.verSub.textContent =
        run && run.integration_branch
          ? String(run.integration_branch)
          : "Integration branch pending";
      applyChibiBotAttributes(refs.verNode, refs.verSvg, {
        state: verBotState,
        active: verBotActive,
        role: "verifier",
        adapter: resolveAgentAdapter(verDisplayAgent),
      });

      const redoActive = redoCount > 0 || stalledCount > 0 || pendingControls > 0;
      refs.redoArcRow.className =
        "swarm-redo-arc-row" + (redoActive ? " is-active" : "");
      refs.redoArcRow._redoLabelEl.textContent = formatSwarmRedoLabel(
        redoCount,
        stalledCount,
        pendingControls
      );
    }

    if (topoEl._topoRefs && topoEl._topoKey === topoKey) {
      patchTopologyInPlace(topoEl._topoRefs);
      return;
    }

    clearChildren(topoEl);
    topoEl._topoKey = topoKey;

    const grid = document.createElement("div");
    grid.className = "swarm-topology-grid";

    // Left: Orchestrator node
    const orchNode = document.createElement("article");
    const orchHeader = document.createElement("div");
    orchHeader.className = "swarm-node-header";
    const orchTitle = document.createElement("h3");
    orchTitle.className = "stage-node-title";
    orchTitle.textContent = "Orchestrator";
    const orchBadge = makeBadge(orchAgent, "badge-neutral");
    orchHeader.appendChild(orchTitle);
    orchHeader.appendChild(orchBadge);
    orchNode.appendChild(orchHeader);
    const orchSvg = buildChibiBotSvg();
    orchNode.appendChild(orchSvg);

    const orchTicker = document.createElement("div");
    orchTicker.className = "stage-activity-ticker swarm-activity-ticker";
    orchNode.appendChild(orchTicker);

    const orchMeta = document.createElement("div");
    orchMeta.className = "stage-node-sub";
    orchNode.appendChild(orchMeta);

    const conduit1 = buildConduitNode();

    // Center: Fixed Slot Bay Worker Pool
    const pool = document.createElement("div");
    pool.className = "swarm-worker-pool";
    const workerCards = [];
    for (let i = 0; i < slotCount; i += 1) {
      const wCard = buildSwarmWorkerCard(
        i,
        slots[i],
        baseVerAgent,
        isLiveRun,
        emptyCtx
      );
      workerCards.push(wCard);
      pool.appendChild(wCard);
    }

    const conduit2 = buildConduitNode();

    // Right: 2-Tier Verifier & Integration Branch node
    const verNode = document.createElement("article");
    const verHeader = document.createElement("div");
    verHeader.className = "swarm-node-header";
    const verTitle = document.createElement("h3");
    verTitle.className = "stage-node-title";
    verTitle.textContent = "Verifier & Branch";
    const verBadge = makeBadge(verDisplayAgent, "badge-neutral");
    verHeader.appendChild(verTitle);
    verHeader.appendChild(verBadge);
    verNode.appendChild(verHeader);

    const verSvg = buildChibiBotSvg();
    verNode.appendChild(verSvg);

    const verTicker = document.createElement("div");
    verTicker.className = "stage-activity-ticker swarm-activity-ticker";
    verNode.appendChild(verTicker);

    const verBadges = document.createElement("div");
    verBadges.className = "swarm-node-badges";
    const verTier1Badge = makeBadge("Tier 1: " + tier1.text, tier1.variant);
    const verCrossCliBadge = makeBadge("", "badge-neutral hidden");
    const verQueueBadge = makeBadge("", "badge-neutral swarm-queue-badge hidden");
    verBadges.appendChild(verTier1Badge);
    verBadges.appendChild(verCrossCliBadge);
    verBadges.appendChild(verQueueBadge);
    verNode.appendChild(verBadges);

    const verMeta = document.createElement("div");
    verMeta.className = "stage-node-meta";
    verNode.appendChild(verMeta);

    const verSub = document.createElement("div");
    verSub.className = "stage-node-sub";
    verNode.appendChild(verSub);

    grid.appendChild(orchNode);
    grid.appendChild(conduit1);
    grid.appendChild(pool);
    grid.appendChild(conduit2);
    grid.appendChild(verNode);

    const redoArcRow = buildSwarmRedoArc(redoCount, stalledCount, pendingControls);
    topoEl.appendChild(grid);
    topoEl.appendChild(redoArcRow);

    topoEl._topoRefs = {
      orchNode: orchNode,
      orchBadge: orchBadge,
      orchSvg: orchSvg,
      orchTicker: orchTicker,
      orchMeta: orchMeta,
      conduit1: conduit1,
      conduit2: conduit2,
      workerCards: workerCards,
      verNode: verNode,
      verBadge: verBadge,
      verSvg: verSvg,
      verTicker: verTicker,
      verTier1Badge: verTier1Badge,
      verCrossCliBadge: verCrossCliBadge,
      verQueueBadge: verQueueBadge,
      verMeta: verMeta,
      verSub: verSub,
      redoArcRow: redoArcRow,
    };
    patchTopologyInPlace(topoEl._topoRefs);
  }

  function taskMatchesQueueFilter(task, filterKey) {
    if (!task) {
      return false;
    }
    if (filterKey === "ALL") {
      return true;
    }
    const st = String(task.status || "").toUpperCase();
    const group = SWARM_FILTER_GROUPS[filterKey];
    return Boolean(group && group[st]);
  }

  function syncQueueFilterChips(tasks) {
    const counts = {
      ALL: tasks.length,
      ACTIVE: 0,
      REDO: 0,
      QUEUED: 0,
      DONE: 0,
    };
    for (let i = 0; i < tasks.length; i += 1) {
      const t = tasks[i];
      if (taskMatchesQueueFilter(t, "ACTIVE")) counts.ACTIVE += 1;
      if (taskMatchesQueueFilter(t, "REDO")) counts.REDO += 1;
      if (taskMatchesQueueFilter(t, "QUEUED")) counts.QUEUED += 1;
      if (taskMatchesQueueFilter(t, "DONE")) counts.DONE += 1;
    }
    const chips = [
      { id: "swarm-filter-all", key: "ALL", label: "All" },
      { id: "swarm-filter-active", key: "ACTIVE", label: "Active" },
      { id: "swarm-filter-redo", key: "REDO", label: "Attention" },
      { id: "swarm-filter-queued", key: "QUEUED", label: "Queued" },
      { id: "swarm-filter-done", key: "DONE", label: "Done" },
    ];
    for (let i = 0; i < chips.length; i += 1) {
      const c = chips[i];
      const el = byId(c.id);
      if (!el) {
        continue;
      }
      const active = swarmQueueFilter === c.key;
      el.classList.toggle("is-active", active);
      el.setAttribute("aria-pressed", active ? "true" : "false");
      el.textContent = c.label + " (" + String(counts[c.key]) + ")";
    }
  }

  function findTaskDiffPath(task, attempts) {
    if (task && typeof task.last_diff_path === "string" && task.last_diff_path.trim()) {
      return task.last_diff_path.trim();
    }
    if (task && Array.isArray(attempts)) {
      for (let i = attempts.length - 1; i >= 0; i -= 1) {
        const att = attempts[i];
        if (
          att &&
          Number(att.task_id) === Number(task.id) &&
          typeof att.diff_path === "string" &&
          att.diff_path.trim()
        ) {
          return att.diff_path.trim();
        }
      }
    }
    return "";
  }

  function openEditDialogForTask(task) {
    const dlg = byId("swarm-edit-dialog");
    if (!dlg || !task) {
      return;
    }
    if (!isSwarmDialogOpen(dlg)) {
      const idEl = byId("swarm-edit-task-id");
      const titleEl = byId("swarm-edit-title");
      const descEl = byId("swarm-edit-desc");
      const pathsEl = byId("swarm-edit-paths");
      const prioEl = byId("swarm-edit-priority");
      if (idEl) idEl.value = String(task.id);
      if (titleEl) titleEl.value = String(task.title || "");
      if (descEl) descEl.value = String(task.description || "");
      if (pathsEl) {
        pathsEl.value = Array.isArray(task.allowed_paths)
          ? task.allowed_paths.join(", ")
          : "*";
      }
      if (prioEl) {
        prioEl.value = String(
          task.priority !== undefined && task.priority !== null ? task.priority : 100
        );
      }
    }
    openSwarmDialog(dlg);
  }

  function openOverrideDialogForTask(task) {
    const dlg = byId("swarm-override-dialog");
    if (!dlg || !task) {
      return;
    }
    if (!isSwarmDialogOpen(dlg)) {
      const idEl = byId("swarm-override-task-id");
      const statusEl = byId("swarm-override-status");
      const reasonEl = byId("swarm-override-reason");
      const approveEl = byId("swarm-override-approve");
      if (idEl) idEl.value = String(task.id);
      if (statusEl) statusEl.value = "QUEUED";
      if (reasonEl) reasonEl.value = "";
      if (approveEl) approveEl.checked = false;
    }
    openSwarmDialog(dlg);
  }

  function buildSwarmTaskRow(task, attempts) {
    const li = document.createElement("li");
    li.className = "list-item swarm-task-card";
    li.dataset.taskId = String(task.id);
    li.setAttribute("data-task-id", String(task.id));

    const headerRow = document.createElement("div");
    headerRow.className = "list-item-row";

    const titleEl = document.createElement("span");
    titleEl.className = "list-item-title";
    titleEl.textContent =
      "#" +
      String(task.id) +
      " " +
      String(task.task_key || "") +
      ": " +
      String(task.title || "");
    headerRow.appendChild(titleEl);

    const badgesWrap = document.createElement("div");
    badgesWrap.className = "agent-pill-badges";
    const st = String(task.status || "QUEUED").toUpperCase();
    const statusBadge = makeBadge(st, statusBadgeVariant(st));
    badgesWrap.appendChild(statusBadge);

    const verifyBadge = makeBadge("", "badge-neutral");
    badgesWrap.appendChild(verifyBadge);
    headerRow.appendChild(badgesWrap);
    li.appendChild(headerRow);

    const metaEl = document.createElement("div");
    metaEl.className = "list-item-meta";
    li.appendChild(metaEl);

    const fbEl = document.createElement("div");
    fbEl.className = "list-item-body hidden";
    li.appendChild(fbEl);

    const attemptTrailEl = document.createElement("div");
    attemptTrailEl.className = "swarm-attempt-trail hidden";
    li.appendChild(attemptTrailEl);

    const actionsRow = document.createElement("div");
    actionsRow.className = "swarm-task-actions";

    const diffBtn = document.createElement("button");
    diffBtn.type = "button";
    diffBtn.className = "btn btn-small btn-secondary";
    diffBtn.textContent = "Diff";
    diffBtn.dataset.swarmAction = "diff";
    diffBtn.setAttribute("data-swarm-action", "diff");

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-small btn-secondary";
    editBtn.textContent = "Edit";
    editBtn.dataset.swarmAction = "edit";
    editBtn.setAttribute("data-swarm-action", "edit");

    const overrideBtn = document.createElement("button");
    overrideBtn.type = "button";
    overrideBtn.className = "btn btn-small btn-secondary";
    overrideBtn.textContent = "Override";
    overrideBtn.dataset.swarmAction = "override";
    overrideBtn.setAttribute("data-swarm-action", "override");

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn btn-small btn-danger";
    cancelBtn.textContent = "Cancel";
    cancelBtn.dataset.swarmAction = "task-cancel";
    cancelBtn.setAttribute("data-swarm-action", "task-cancel");

    actionsRow.appendChild(diffBtn);
    actionsRow.appendChild(editBtn);
    actionsRow.appendChild(overrideBtn);
    actionsRow.appendChild(cancelBtn);
    li.appendChild(actionsRow);

    li._swarmTaskRefs = {
      titleEl: titleEl,
      statusBadge: statusBadge,
      verifyBadge: verifyBadge,
      metaEl: metaEl,
      fbEl: fbEl,
      attemptTrailEl: attemptTrailEl,
      diffBtn: diffBtn,
      editBtn: editBtn,
      overrideBtn: overrideBtn,
      cancelBtn: cancelBtn,
    };

    diffBtn.addEventListener("click", function () {
      const current = li._swarmTask;
      if (current) {
        loadSwarmTaskDiff(current.id, current.task_key);
      }
    });
    editBtn.addEventListener("click", function () {
      if (li._swarmTask) {
        openEditDialogForTask(li._swarmTask);
      }
    });
    overrideBtn.addEventListener("click", function () {
      if (li._swarmTask) {
        openOverrideDialogForTask(li._swarmTask);
      }
    });
    cancelBtn.addEventListener("click", function () {
      const current = li._swarmTask;
      if (current) {
        postSwarmAction(
          "/api/swarm/tasks/" + encodeURIComponent(String(current.id)) + "/override",
          "Cancel Task",
          {
            method: "POST",
            payload: {
              to_status: "CANCELLED",
              reason: "Cancelled via cockpit",
              approve_external: false,
            },
          }
        );
      }
    });

    updateSwarmTaskRow(li, task, attempts);
    return li;
  }

  function updateSwarmTaskRow(li, task, attempts) {
    li._swarmTask = task;
    const refs = li._swarmTaskRefs;
    const tidStr = String(task.id);
    const st = String(task.status || "QUEUED").toUpperCase();

    refs.titleEl.textContent =
      "#" + tidStr + " " + String(task.task_key || "") + ": " + String(task.title || "");
    refs.statusBadge.className = "badge " + statusBadgeVariant(st);
    refs.statusBadge.textContent = st;

    if (task.cross_cli_verified === 0 || task.cross_cli_verified === false) {
      refs.verifyBadge.className = "badge badge-warn";
      refs.verifyBadge.textContent = "SELF_VERIFIED";
    } else if (task.cross_cli_verified === 1 || task.cross_cli_verified === true) {
      refs.verifyBadge.className = "badge badge-ok";
      refs.verifyBadge.textContent = "CROSS_CLI";
    } else {
      refs.verifyBadge.className = "badge badge-neutral hidden";
      refs.verifyBadge.textContent = "";
    }

    const pathsText = Array.isArray(task.allowed_paths) && task.allowed_paths.length > 0
      ? task.allowed_paths.join(", ")
      : "*";
    const depsText = Array.isArray(task.depends_on) && task.depends_on.length > 0
      ? task.depends_on.join(", ")
      : "none";
    refs.metaEl.textContent =
      "paths: " +
      pathsText +
      " | deps: " +
      depsText +
      " | worker: " +
      String(task.assigned_agent || task.preferred_agent || "auto") +
      " | verifier: " +
      String(task.verifier_agent || "-") +
      " | p=" +
      String(task.priority !== undefined ? task.priority : 100) +
      " | retries=" +
      String(task.retry_count || 0) +
      " | 429=" +
      String(task.rate_limit_count || 0);

    if (task.last_feedback && String(task.last_feedback).trim()) {
      refs.fbEl.textContent = String(task.last_feedback).trim();
      refs.fbEl.classList.remove("hidden");
    } else {
      refs.fbEl.textContent = "";
      refs.fbEl.classList.add("hidden");
    }

    clearChildren(refs.attemptTrailEl);
    const taskAttempts = [];
    if (Array.isArray(attempts)) {
      const targetTaskId = Number(task.id);
      for (let i = 0; i < attempts.length; i += 1) {
        const att = attempts[i];
        if (att && Number(att.task_id) === targetTaskId) {
          taskAttempts.push(att);
        }
      }
    }
    taskAttempts.sort(function (a, b) {
      const aNo = Number(a.attempt_no || 0);
      const bNo = Number(b.attempt_no || 0);
      if (aNo !== bNo) {
        return aNo - bNo;
      }
      return Number(a.id || 0) - Number(b.id || 0);
    });
    let hasNonOk = false;
    const errorEntries = [];
    for (let i = 0; i < taskAttempts.length; i += 1) {
      const att = taskAttempts[i];
      const attOutcome = String(att.outcome || "RUNNING").toUpperCase();
      if (attOutcome !== "OK" && attOutcome !== "RUNNING") {
        hasNonOk = true;
        const fullNorm = normalizeAttemptError(att.error_detail);
        if (fullNorm) {
          errorEntries.push({
            attemptNo: String(att.attempt_no || i + 1),
            workerAgent: String(att.worker_agent || "-"),
            rawDetail: att.error_detail,
            fullNorm: fullNorm,
          });
        }
      }
    }
    if (hasNonOk) {
      const pillsRow = document.createElement("div");
      pillsRow.className = "swarm-attempt-pills";
      for (let i = 0; i < taskAttempts.length; i += 1) {
        const att = taskAttempts[i];
        const attNo = String(att.attempt_no || i + 1);
        const attAgent = String(att.worker_agent || "-");
        const attOutcome = String(att.outcome || "RUNNING").toUpperCase();
        pillsRow.appendChild(
          makeBadge(
            "#" + attNo + " " + attAgent + " " + attOutcome,
            statusBadgeVariant(attOutcome)
          )
        );
      }
      refs.attemptTrailEl.appendChild(pillsRow);

      const fullFeedbackNorm = normalizeAttemptError(task.last_feedback);
      const visibleErrors = [];
      for (let i = 0; i < errorEntries.length; i += 1) {
        const entry = errorEntries[i];
        if (
          taskAttempts.length === 1 &&
          fullFeedbackNorm &&
          entry.fullNorm === fullFeedbackNorm
        ) {
          continue;
        }
        visibleErrors.push(entry);
      }
      const cappedErrors =
        visibleErrors.length > 3 ? visibleErrors.slice(-3) : visibleErrors;
      for (let i = 0; i < cappedErrors.length; i += 1) {
        const entry = cappedErrors[i];
        const errEl = document.createElement("div");
        errEl.className = "swarm-attempt-error";
        errEl.textContent =
          "#" +
          entry.attemptNo +
          " (" +
          entry.workerAgent +
          "): " +
          normalizeAttemptError(entry.rawDetail, 220);
        refs.attemptTrailEl.appendChild(errEl);
      }
      refs.attemptTrailEl.classList.remove("hidden");
    } else {
      refs.attemptTrailEl.classList.add("hidden");
    }

    const hasDiff = Boolean(findTaskDiffPath(task, attempts));
    const btns = [refs.diffBtn, refs.editBtn, refs.overrideBtn, refs.cancelBtn];
    for (let i = 0; i < btns.length; i += 1) {
      btns[i].dataset.taskId = tidStr;
      btns[i].setAttribute("data-task-id", tidStr);
    }
    refs.diffBtn.dataset.hasDiff = hasDiff ? "1" : "0";
    refs.diffBtn.setAttribute("data-has-diff", hasDiff ? "1" : "0");
  }

  function renderSwarmQueueRail(swarmState) {
    const listEl = byId("swarm-tasks-list");
    if (!listEl) {
      return;
    }
    const tasks = swarmState && Array.isArray(swarmState.tasks) ? swarmState.tasks : [];
    const attempts =
      swarmState && Array.isArray(swarmState.attempts) ? swarmState.attempts : [];

    syncQueueFilterChips(tasks);

    const visibleTasks = [];
    for (let i = 0; i < tasks.length; i += 1) {
      if (taskMatchesQueueFilter(tasks[i], swarmQueueFilter)) {
        visibleTasks.push(tasks[i]);
      }
    }

    if (visibleTasks.length === 0) {
      clearChildren(listEl);
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent =
        tasks.length === 0
          ? "No swarm tasks planned yet."
          : "No tasks match filter " + swarmQueueFilter + ".";
      listEl.appendChild(empty);
      return;
    }

    const existing = listEl.children;
    let canReconcile = existing && existing.length === visibleTasks.length;
    if (canReconcile) {
      for (let i = 0; i < visibleTasks.length; i += 1) {
        const li = existing[i];
        if (
          !li ||
          !li.dataset ||
          li.dataset.taskId !== String(visibleTasks[i].id) ||
          !li._swarmTaskRefs
        ) {
          canReconcile = false;
          break;
        }
      }
    }

    if (canReconcile) {
      for (let i = 0; i < visibleTasks.length; i += 1) {
        updateSwarmTaskRow(existing[i], visibleTasks[i], attempts);
      }
      return;
    }

    const existingById = Object.create(null);
    for (let i = 0; i < existing.length; i += 1) {
      const li = existing[i];
      if (li && li.dataset && li.dataset.taskId && li._swarmTaskRefs) {
        existingById[li.dataset.taskId] = li;
      }
    }

    clearChildren(listEl);
    for (let i = 0; i < visibleTasks.length; i += 1) {
      const task = visibleTasks[i];
      const existingRow = existingById[String(task.id)];
      if (existingRow) {
        updateSwarmTaskRow(existingRow, task, attempts);
        listEl.appendChild(existingRow);
      } else {
        listEl.appendChild(buildSwarmTaskRow(task, attempts));
      }
    }
  }

  function renderSwarmPanel(swarmState) {
    const tier1Badge = byId("swarm-tier1-badge");
    if (tier1Badge) {
      const t1 = deriveTier1StatusBadge(swarmState);
      tier1Badge.className = "badge " + t1.variant;
      tier1Badge.textContent = "Tier 1: " + t1.text;
    }

    const boardPre = byId("swarm-board-pre");
    if (boardPre) {
      const boardMd =
        swarmState && typeof swarmState.board_md === "string"
          ? swarmState.board_md
          : "";
      boardPre.textContent = boardMd.trim() ? boardMd : "No swarm board yet.";
    }

    const attList = byId("swarm-attempts-list");
    if (!attList) {
      return;
    }
    clearChildren(attList);
    const attempts =
      swarmState && Array.isArray(swarmState.attempts) ? swarmState.attempts : [];
    if (attempts.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No swarm task attempts yet.";
      attList.appendChild(empty);
      return;
    }

    for (let i = attempts.length - 1; i >= 0; i -= 1) {
      const att = attempts[i];
      if (!att) {
        continue;
      }
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent =
        "Task #" +
        String(att.task_id) +
        " Attempt #" +
        String(att.attempt_no || 1) +
        " (" +
        String(att.worker_agent || "-") +
        ")";
      row.appendChild(title);

      const badges = document.createElement("div");
      badges.className = "agent-pill-badges";
      const outcome = String(att.outcome || "RUNNING").toUpperCase();
      badges.appendChild(makeBadge(outcome, statusBadgeVariant(outcome)));
      if (att.tier1_status) {
        const t1St = String(att.tier1_status).toUpperCase();
        badges.appendChild(makeBadge("Tier 1: " + t1St, statusBadgeVariant(t1St)));
      } else if (att.tier1_checks_configured === 0) {
        badges.appendChild(makeBadge("NONE_CONFIGURED", "badge-warn"));
      }
      const taskRow = findSwarmTask(swarmState, att.task_id);
      if (
        (att.verifier_agent && att.verifier_agent === att.worker_agent) ||
        (taskRow && (taskRow.cross_cli_verified === 0 || taskRow.cross_cli_verified === false))
      ) {
        badges.appendChild(makeBadge("SELF_VERIFIED", "badge-warn"));
      } else if (att.verifier_agent) {
        badges.appendChild(makeBadge("CROSS_CLI", "badge-ok"));
      }
      row.appendChild(badges);
      li.appendChild(row);

      const meta = document.createElement("div");
      meta.className = "list-item-meta";
      meta.textContent =
        "verifier: " +
        String(att.verifier_agent || "-") +
        " | verdict: " +
        String(att.tier2_verdict || "-");
      li.appendChild(meta);

      if (att.tier1_summary || att.tier2_summary) {
        const summary = document.createElement("div");
        summary.className = "list-item-body";
        summary.textContent = [att.tier1_summary, att.tier2_summary]
          .filter(function (part) {
            return typeof part === "string" && part.trim() !== "";
          })
          .join(" | ");
        li.appendChild(summary);
      }

      const errDetailText = normalizeAttemptError(att.error_detail, 220);
      if (errDetailText) {
        const errEl = document.createElement("div");
        errEl.className = "list-item-error";
        errEl.textContent = errDetailText;
        li.appendChild(errEl);
      }

      if (att.diff_path) {
        const btnRow = document.createElement("div");
        btnRow.className = "list-item-row";
        const diffBtn = document.createElement("button");
        diffBtn.type = "button";
        diffBtn.className = "btn btn-small btn-secondary";
        diffBtn.textContent = "View Diff";
        diffBtn.dataset.swarmAction = "diff";
        diffBtn.setAttribute("data-swarm-action", "diff");
        diffBtn.dataset.hasDiff = "1";
        diffBtn.setAttribute("data-has-diff", "1");
        diffBtn.addEventListener("click", function () {
          loadSwarmTaskDiff(att.task_id, taskRow ? taskRow.task_key : "");
        });
        btnRow.appendChild(diffBtn);
        li.appendChild(btnRow);
      }

      attList.appendChild(li);
    }
  }

  function applySwarmState(swarmState) {
    if (!swarmState || typeof swarmState !== "object") {
      return;
    }
    const nextRunId =
      swarmState.run && swarmState.run.id ? String(swarmState.run.id) : null;
    if (!nextRunId || (lastSwarmRunId !== null && nextRunId !== lastSwarmRunId)) {
      swarmActivity = Object.create(null);
      if (lastSwarmRunId !== null && lastSwarmRunId !== nextRunId) {
        clearSwarmSlotStorage(lastSwarmRunId);
      }
      swarmSlotMap = Object.create(null);
      swarmSlotRunId = null;
    }
    lastSwarmRunId = nextRunId;
    lastSwarmState = swarmState;
    reconcileSwarmActivityWithState(swarmState);
    renderRoomState(lastSnapshot, swarmState);
    syncStageMode(swarmState);
    renderSwarmControlsMeta(swarmState);
    renderSwarmTopology(swarmState);
    renderSwarmQueueRail(swarmState);
    renderSwarmPanel(swarmState);
    updateSwarmAvailability(lastSnapshot, swarmState);
    syncHealthButtons();
  }

  function applySnapshot(state) {
    if (!state || typeof state !== "object") {
      return;
    }
    lastSnapshot = state;
    reconcileActivityWithSnapshot(state);
    renderRoomState(state, lastSwarmState);
    renderAgents(state.agents);
    renderSwarmRoleSelects(state);
    updateSwarmConcurrencyHint();
    renderStage(state);
    renderBrief(state.brief_md);
    renderDecisions(state.decisions, state.decisions_md);
    renderRounds(state.rounds);
    renderEvents(state.events);
    renderArtifacts(state.artifacts);
    renderWorktrees(state.worktrees);
    updateActionAvailability(state);
    updateSwarmAvailability(state, lastSwarmState);
    syncHealthButtons();
    syncStageMode(lastSwarmState);
    if (lastSwarmState) {
      renderSwarmTopology(lastSwarmState);
    }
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
    const hasTaskId = entry.task_id !== null && entry.task_id !== undefined;
    const isSwarmEntry = Boolean(entry.role) || hasTaskId;
    if (isSwarmEntry) {
      const roleKey = entry.role ? String(entry.role) : "worker";
      const taskIdNum = hasTaskId ? Number(entry.task_id) : 0;
      const act = typeof entry.activity === "string" ? entry.activity.trim() : "";
      const isReplay = entry.replay === true;
      const isTerminal = act === "done" || act === "error";
      const swarmKey = makeSwarmActivityKey(roleKey, taskIdNum, name);

      if (isReplay && isTerminal) {
        const allowed =
          (lastSwarmState &&
            isSwarmEntryAllowed(roleKey, taskIdNum, name, lastSwarmState)) ||
          Boolean(swarmActivity[swarmKey]);
        if (!allowed) {
          return;
        }
        if (act === "done") {
          const existingKeys = Object.keys(swarmActivity);
          for (let i = 0; i < existingKeys.length; i += 1) {
            const k = existingKeys[i];
            const prev = swarmActivity[k];
            if (
              prev &&
              prev.role === roleKey &&
              prev.taskId === taskIdNum &&
              prev.agentName !== name
            ) {
              delete swarmActivity[k];
            }
          }
        }
        swarmActivity[swarmKey] = {
          role: roleKey,
          taskId: taskIdNum,
          agentName: name,
          activity: act,
          detail: typeof entry.detail === "string" ? entry.detail : "",
          subActivity:
            typeof entry.sub_activity === "string" ? entry.sub_activity : "",
          settled: true,
          settledReason: act === "error" ? "fault" : "done",
        };
        if (lastSwarmState) {
          renderSwarmTopology(lastSwarmState);
        }
        return;
      }

      if (!lastSwarmState) {
        if (isReplay || isTerminal) {
          return;
        }
      } else if (!isSwarmEntryAllowed(roleKey, taskIdNum, name, lastSwarmState)) {
        return;
      }

      if (act) {
        const isFaultAct =
          act === "error" || act === "retrying" || act === "cooldown";
        const isNonFaultActive =
          Boolean(ANIMATED_WORK_STATES[act]) && !isFaultAct;
        const settledReason = isFaultAct
          ? "fault"
          : act === "done"
            ? "done"
            : null;

        const existingKeys = Object.keys(swarmActivity);
        for (let i = 0; i < existingKeys.length; i += 1) {
          const k = existingKeys[i];
          const prev = swarmActivity[k];
          if (
            prev &&
            prev.role === roleKey &&
            prev.taskId === taskIdNum &&
            prev.agentName !== name
          ) {
            if (isNonFaultActive || act === "done") {
              delete swarmActivity[k];
            } else if (!prev.settled) {
              prev.settled = true;
            }
          }
        }

        swarmActivity[swarmKey] = {
          role: roleKey,
          taskId: taskIdNum,
          agentName: name,
          activity: act,
          detail: typeof entry.detail === "string" ? entry.detail : "",
          subActivity:
            typeof entry.sub_activity === "string" ? entry.sub_activity : "",
          settled: isTerminal,
          settledReason: settledReason,
        };
        if (lastSwarmState) {
          renderSwarmTopology(lastSwarmState);
        }
      }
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

  function appendStreamFeedNode(feed, lineText, isStderr) {
    const line = document.createElement("div");
    line.className = isStderr ? "stream-line stream-line-stderr" : "stream-line";
    line.textContent = lineText;
    feed.appendChild(line);
    while (feed.childNodes.length > MAX_STREAM_LINES) {
      const removed = feed.firstChild;
      feed.removeChild(removed);
      if (removed === lastStreamLineEl) {
        resetStreamCoalesce();
      }
    }
    return line;
  }

  function appendStreamLine(entry) {
    const feed = byId("sse-stream-feed");
    if (!feed) {
      return;
    }

    if (
      entry &&
      typeof entry === "object" &&
      entry.delta === true &&
      entry.kind === "stdout"
    ) {
      const rawText =
        entry.text !== undefined && entry.text !== null
          ? String(entry.text).replace(/\r\n/g, "\n")
          : "";
      if (!rawText) {
        return;
      }
      const ts = entry.timestamp ? "[" + String(entry.timestamp) + "] " : "";
      const who = entry.agent_name ? String(entry.agent_name) : "stream";
      const kindLabel = entry.kind ? " (" + String(entry.kind) + ")" : "";
      const prefix = ts + who + kindLabel + ": ";
      const taskIdNum =
        entry.task_id !== null && entry.task_id !== undefined
          ? Number(entry.task_id) || 0
          : 0;
      const streamKey = [
        who,
        entry.role ? String(entry.role) : "",
        String(taskIdNum),
        "stdout",
        entry.replay === true ? "1" : "0",
      ].join("|");

      if (
        !lastStreamLineEl ||
        lastStreamLineEl.parentNode !== feed ||
        lastStreamKey !== streamKey
      ) {
        resetStreamCoalesce();
      }

      const parts = rawText.split("\n");
      for (let i = 0; i < parts.length; i += 1) {
        const hasNewlineAfter = i < parts.length - 1;
        let segment = parts[i];
        while (segment.length > 0) {
          if (
            lastStreamLineEl &&
            lastStreamLineEl.parentNode === feed &&
            lastStreamKey === streamKey &&
            lastStreamBodyLen < MAX_STREAM_DELTA_CHARS
          ) {
            const room = MAX_STREAM_DELTA_CHARS - lastStreamBodyLen;
            const take = segment.slice(0, room);
            lastStreamLineEl.textContent += take;
            lastStreamBodyLen += take.length;
            segment = segment.slice(take.length);
            if (lastStreamBodyLen >= MAX_STREAM_DELTA_CHARS) {
              resetStreamCoalesce();
            }
          } else {
            const take = segment.slice(0, MAX_STREAM_DELTA_CHARS);
            const node = appendStreamFeedNode(feed, prefix + take, false);
            segment = segment.slice(take.length);
            if (take.length >= MAX_STREAM_DELTA_CHARS) {
              resetStreamCoalesce();
            } else {
              lastStreamLineEl = node;
              lastStreamKey = streamKey;
              lastStreamBodyLen = take.length;
            }
          }
        }
        if (hasNewlineAfter) {
          resetStreamCoalesce();
        }
      }
      feed.scrollTop = feed.scrollHeight;
      return;
    }

    resetStreamCoalesce();
    const isStderr = Boolean(entry && entry.kind === "stderr");
    let lineText = "";
    if (entry && typeof entry === "object") {
      const ts = entry.timestamp ? "[" + String(entry.timestamp) + "] " : "";
      const who = entry.agent_name ? String(entry.agent_name) : "stream";
      const kind = entry.kind ? " (" + String(entry.kind) + ")" : "";
      const body =
        entry.text !== undefined ? String(entry.text) : JSON.stringify(entry);
      lineText = ts + who + kind + ": " + body;
    } else {
      lineText = String(entry || "");
    }
    appendStreamFeedNode(feed, lineText, isStderr);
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

  function loadSwarmTaskDiff(taskId, taskKey) {
    const safeId = encodeURIComponent(String(taskId));
    fetchInspectorText(
      "/api/swarm/tasks/" + safeId + "/diff",
      "Swarm Diff: #" +
        String(taskId) +
        (taskKey ? " (" + String(taskKey) + ")" : "")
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

  async function fetchSwarmState() {
    try {
      const resp = await fetch("/api/swarm", {
        method: "GET",
        credentials: "same-origin",
      });
      const data = await resp.json();
      if (!resp.ok) {
        setFeedback(
          "Swarm refresh failed: " + String((data && data.error) || resp.status),
          "err"
        );
        return false;
      }
      applySwarmState(data);
      return true;
    } catch (err) {
      setFeedback("Swarm refresh error: " + String(err), "err");
      return false;
    }
  }

  async function fetchSwarmConfig(options) {
    const silent = options && options.silent !== undefined ? Boolean(options.silent) : true;
    try {
      const resp = await fetch("/api/swarm/config", {
        method: "GET",
        credentials: "same-origin",
      });
      let data = null;
      try {
        data = await resp.json();
      } catch (parseErr) {
        data = null;
      }
      if (!resp.ok || !data || typeof data !== "object") {
        if (!silent) {
          setFeedback(
            "Swarm config refresh failed: " +
              String((data && data.error) || resp.status),
            "err"
          );
        }
        return false;
      }
      lastSwarmConfig = data;
      if (!swarmConfigDirty) {
        const workersEl = byId("swarm-max-workers");
        const capEl = byId("swarm-per-cli-cap");
        const parallelEl = byId("swarm-test-parallel");
        const orchSel = byId("swarm-orchestrator-select");
        const verSel = byId("swarm-verifier-select");
        if (workersEl && data.max_total_workers !== undefined && data.max_total_workers !== null) {
          workersEl.value = String(data.max_total_workers);
        }
        if (capEl && data.max_concurrent_per_cli !== undefined && data.max_concurrent_per_cli !== null) {
          capEl.value = String(data.max_concurrent_per_cli);
        }
        if (parallelEl && data.test_parallel !== undefined) {
          parallelEl.checked = Boolean(data.test_parallel);
        }
        if (orchSel && data.orchestrator_agent && selectHasOption(orchSel, String(data.orchestrator_agent))) {
          orchSel.value = String(data.orchestrator_agent);
        }
        if (verSel && data.verifier_agent && selectHasOption(verSel, String(data.verifier_agent))) {
          verSel.value = String(data.verifier_agent);
        }
      }
      updateSwarmConcurrencyHint();
      if (lastSwarmState) {
        renderSwarmTopology(lastSwarmState);
      }
      return true;
    } catch (err) {
      if (!silent) {
        setFeedback("Swarm config refresh error: " + String(err), "err");
      }
      return false;
    }
  }

  async function reprobeAgentHealth(agentNameOrNull) {
    const targetName =
      typeof agentNameOrNull === "string" && agentNameOrNull.trim()
        ? agentNameOrNull.trim()
        : null;
    const hasSaving = Object.keys(savingAgents).length > 0;
    const swarmLive = isSwarmRunLive(lastSwarmState && lastSwarmState.run);
    if (
      healthCheckInFlight ||
      actionInFlight ||
      swarmConfigInFlight ||
      hasSaving ||
      swarmLive ||
      Object.keys(reprobingAgents).length > 0
    ) {
      return false;
    }

    if (targetName) {
      reprobingAgents[targetName] = true;
    } else {
      healthCheckInFlight = true;
    }
    syncHealthButtons();
    updateSwarmAvailability(lastSnapshot, lastSwarmState);
    setFeedback(
      targetName
        ? "Re-probing " + targetName + " health (zero-token)..."
        : "Checking health for enabled agents (zero-token)...",
      "info"
    );

    const endpoint = targetName
      ? "/api/agents/" + encodeURIComponent(targetName) + "/health-check"
      : "/api/agents/health-check";

    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({}),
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
          "Health check failed (" + String(resp.status) + "): " + msg,
          "err"
        );
        if (resp.status === 409) {
          await fetchState();
        }
        return false;
      }

      const agentsMap =
        data && data.agents && typeof data.agents === "object" ? data.agents : {};
      if (targetName) {
        const entry = agentsMap[targetName] || null;
        if (entry && entry.ok && entry.reset) {
          setFeedback("Health check ok: reset " + targetName + " to READY.", "ok");
        } else if (entry && entry.ok) {
          setFeedback(targetName + " is healthy (READY).", "ok");
        } else {
          const detail =
            entry && entry.detail ? String(entry.detail) : "Probe failed";
          setFeedback(
            "Health check failed for " + targetName + ": " + detail,
            "err"
          );
        }
      } else {
        const entries = Object.keys(agentsMap).map(function (k) {
          return agentsMap[k];
        });
        const enabledEntries = entries.filter(function (e) {
          return e && e.enabled !== false;
        });
        if (enabledEntries.length === 0) {
          setFeedback("No enabled agents to check.", "info");
        } else {
          const failedNames = [];
          let healthyCount = 0;
          for (let i = 0; i < enabledEntries.length; i += 1) {
            if (enabledEntries[i].ok) {
              healthyCount += 1;
            } else {
              failedNames.push(String(enabledEntries[i].agent_name || "unknown"));
            }
          }
          const resetCount = Number((data && data.reset_count) || 0);
          if (failedNames.length > 0) {
            setFeedback(
              "Health check complete: " +
                String(healthyCount) +
                " healthy, " +
                String(failedNames.length) +
                " failed (" +
                failedNames.join(", ") +
                ").",
              healthyCount === 0 ? "err" : "info"
            );
          } else if (resetCount > 0) {
            setFeedback(
              "Health check ok: reset " + String(resetCount) + " agent(s) to READY.",
              "ok"
            );
          } else {
            setFeedback("Health check complete (all enabled agents healthy).", "ok");
          }
        }
      }

      await fetchState();
      return true;
    } catch (err) {
      setFeedback("Health check error: " + String(err), "err");
      return false;
    } finally {
      if (targetName) {
        delete reprobingAgents[targetName];
      } else {
        healthCheckInFlight = false;
      }
      syncHealthButtons();
      updateSwarmAvailability(lastSnapshot, lastSwarmState);
    }
  }

  async function postSwarmAction(url, labelOrOpts, maybeOpts) {
    let label = "Swarm Action";
    let opts = {};
    if (typeof labelOrOpts === "string") {
      label = labelOrOpts;
      opts = maybeOpts || {};
    } else if (labelOrOpts && typeof labelOrOpts === "object") {
      opts = labelOrOpts;
      if (opts.label) {
        label = String(opts.label);
      }
    }
    const method = opts.method ? String(opts.method).toUpperCase() : "POST";
    const payload = opts.payload !== undefined ? opts.payload : {};

    setFeedback("Running " + label + "...", "info");
    try {
      const resp = await fetch(url, {
        method: method,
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
        const msg =
          data && data.error
            ? String(data.error)
            : "HTTP " + String(resp.status);
        setFeedback(label + " failed (" + String(resp.status) + "): " + msg, "err");
        if (resp.status === 409) {
          await Promise.all([fetchState(), fetchSwarmState()]);
        }
        return false;
      }

      const feedback = formatActionFeedback(url, label, data);
      setFeedback(feedback.text, feedback.kind);
      await Promise.all([fetchState(), fetchSwarmState()]);
      return true;
    } catch (err) {
      setFeedback(label + " error: " + String(err), "err");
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
        if (resp.status === 409) {
          await Promise.all([fetchState(), fetchSwarmState()]);
        }
        return false;
      }

      const feedback = formatActionFeedback(endpoint, label, data);
      setFeedback(feedback.text, feedback.kind);
      await Promise.all([fetchState(), fetchSwarmState()]);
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

    source.addEventListener("swarm", function (event) {
      setSseStatus("SSE: Connected", "badge-ok");
      try {
        const parsed = JSON.parse(event.data);
        applySwarmState(parsed);
      } catch (err) {
        setFeedback("Invalid swarm event: " + String(err), "err");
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
      "tab-swarm",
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

    const checkHealthBtn = byId("check-health-btn");
    if (checkHealthBtn) {
      checkHealthBtn.addEventListener("click", function () {
        reprobeAgentHealth(null);
      });
    }

    byId("refresh-state-btn").addEventListener("click", function () {
      fetchState();
      fetchSwarmState();
      fetchSwarmConfig({ silent: true });
    });

    const stageModeBtn = byId("stage-mode-toggle-btn");
    if (stageModeBtn) {
      stageModeBtn.addEventListener("click", function () {
        const current = getEffectiveStageMode();
        manualStageMode = current === "swarm" ? "council" : "swarm";
        syncStageMode(lastSwarmState);
      });
    }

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
      resetStreamCoalesce();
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

    bindSwarmHandlers();
    bindTabs();
    bindGlobalPopoverDismissal();
  }

  function bindSwarmHandlers() {
    const workersInput = byId("swarm-max-workers");
    const capInput = byId("swarm-per-cli-cap");
    const parallelInput = byId("swarm-test-parallel");
    const orchInput = byId("swarm-orchestrator-select");
    const verInput = byId("swarm-verifier-select");

    for (const numEl of [workersInput, capInput]) {
      if (numEl) {
        numEl.addEventListener("input", function () {
          swarmConfigDirty = true;
          updateSwarmConcurrencyHint();
        });
        numEl.addEventListener("change", function () {
          swarmConfigDirty = true;
          updateSwarmConcurrencyHint();
        });
      }
    }
    if (parallelInput) {
      parallelInput.addEventListener("change", function () {
        swarmConfigDirty = true;
        updateSwarmConcurrencyHint();
      });
    }
    for (const roleEl of [orchInput, verInput]) {
      if (roleEl) {
        roleEl.addEventListener("change", function () {
          swarmConfigDirty = true;
        });
      }
    }

    const swarmForm = byId("swarm-form");
    if (swarmForm) {
      swarmForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const goalEl = byId("swarm-goal");
        const rawGoal = goalEl ? String(goalEl.value || "").trim() : "";
        const orchEl = byId("swarm-orchestrator-select");
        const verEl = byId("swarm-verifier-select");
        const revEl = byId("swarm-review-plan");
        const workersEl = byId("swarm-max-workers");
        const legacyWorkers =
          lastSwarmConfig && lastSwarmConfig.max_total_workers !== undefined
            ? lastSwarmConfig.max_total_workers
            : undefined;
        const workersRes = parseBoundedIntInput(
          workersEl,
          "Max Workers",
          1,
          6,
          legacyWorkers
        );
        if (workersRes.status === "invalid") {
          setFeedback(workersRes.error, "err");
          focusEl(workersEl);
          return;
        }
        const orchVal = orchEl ? String(orchEl.value || "").trim() : "";
        const verVal = verEl ? String(verEl.value || "").trim() : "";
        const payload = {
          goal: rawGoal ? rawGoal : null,
          from_brief: !rawGoal,
          orchestrator_agent: orchVal ? orchVal : null,
          verifier_agent: verVal ? verVal : null,
          review_plan: Boolean(revEl && revEl.checked),
        };
        if (workersRes.status === "valid") {
          payload.max_workers = workersRes.value;
        }
        const ok = await postSwarmAction("/api/swarm/start", "Start Swarm", {
          method: "POST",
          payload: payload,
        });
        if (ok && goalEl) {
          goalEl.value = "";
        }
      });
    }

    const configBtn = byId("swarm-config-btn");
    if (configBtn) {
      configBtn.addEventListener("click", async function () {
        if (
          swarmConfigInFlight ||
          actionInFlight ||
          healthCheckInFlight ||
          Object.keys(reprobingAgents).length > 0
        ) {
          return;
        }
        const orchEl = byId("swarm-orchestrator-select");
        const verEl = byId("swarm-verifier-select");
        const workersEl = byId("swarm-max-workers");
        const capEl = byId("swarm-per-cli-cap");
        const parallelEl = byId("swarm-test-parallel");

        const legacyWorkers =
          lastSwarmConfig && lastSwarmConfig.max_total_workers !== undefined
            ? lastSwarmConfig.max_total_workers
            : undefined;
        const legacyCap =
          lastSwarmConfig && lastSwarmConfig.max_concurrent_per_cli !== undefined
            ? lastSwarmConfig.max_concurrent_per_cli
            : undefined;

        const workersRes = parseBoundedIntInput(
          workersEl,
          "Max Workers",
          1,
          6,
          legacyWorkers
        );
        if (workersRes.status === "invalid") {
          setFeedback(workersRes.error, "err");
          focusEl(workersEl);
          return;
        }
        if (
          workersRes.status === "empty" &&
          swarmConfigDirty &&
          workersEl &&
          workersEl.id &&
          workersEl.tagName === "INPUT"
        ) {
          setFeedback("Max Workers must be an integer between 1 and 6.", "err");
          focusEl(workersEl);
          return;
        }

        const capRes = parseBoundedIntInput(
          capEl,
          "Per-CLI Cap",
          1,
          4,
          legacyCap
        );
        if (capRes.status === "invalid") {
          setFeedback(capRes.error, "err");
          focusEl(capEl);
          return;
        }
        if (
          capRes.status === "empty" &&
          swarmConfigDirty &&
          capEl &&
          capEl.id &&
          capEl.tagName === "INPUT"
        ) {
          setFeedback("Per-CLI Cap must be an integer between 1 and 4.", "err");
          focusEl(capEl);
          return;
        }

        const payload = {};
        if (orchEl && String(orchEl.value || "").trim()) {
          payload.orchestrator_agent = String(orchEl.value).trim();
        }
        if (verEl && String(verEl.value || "").trim()) {
          payload.verifier_agent = String(verEl.value).trim();
        }
        if (workersRes.status === "valid") {
          payload.max_total_workers = workersRes.value;
        }
        if (capRes.status === "valid") {
          payload.max_concurrent_per_cli = capRes.value;
        }
        if (parallelEl && parallelEl.type === "checkbox") {
          payload.test_parallel = Boolean(parallelEl.checked);
        }

        swarmConfigInFlight = true;
        syncHealthButtons();
        updateSwarmAvailability(lastSnapshot, lastSwarmState);
        try {
          const ok = await postSwarmAction("/api/swarm/config", "Swarm Config", {
            method: "POST",
            payload: payload,
          });
          if (ok) {
            swarmConfigDirty = false;
            await fetchSwarmConfig({ silent: true });
          }
        } finally {
          swarmConfigInFlight = false;
          syncHealthButtons();
          updateSwarmAvailability(lastSnapshot, lastSwarmState);
        }
      });
    }

    const pauseBtn = byId("swarm-pause-btn");
    if (pauseBtn) {
      pauseBtn.addEventListener("click", function () {
        postSwarmAction("/api/swarm/pause", "Pause Swarm", {
          method: "POST",
          payload: { immediate: false },
        });
      });
    }

    const pauseNowBtn = byId("swarm-pause-now-btn");
    if (pauseNowBtn) {
      pauseNowBtn.addEventListener("click", function () {
        postSwarmAction("/api/swarm/pause", "Pause Swarm Now", {
          method: "POST",
          payload: { immediate: true },
        });
      });
    }

    const resumeBtn = byId("swarm-resume-btn");
    if (resumeBtn) {
      resumeBtn.addEventListener("click", function () {
        postSwarmAction("/api/swarm/resume", "Resume Swarm", {
          method: "POST",
          payload: {},
        });
      });
    }

    const cancelBtn = byId("swarm-cancel-btn");
    if (cancelBtn) {
      cancelBtn.addEventListener("click", function () {
        postSwarmAction("/api/swarm/cancel", "Cancel Swarm", {
          method: "POST",
          payload: {},
        });
      });
    }

    const injectOpenBtn = byId("swarm-inject-open-btn");
    if (injectOpenBtn) {
      injectOpenBtn.addEventListener("click", function () {
        openSwarmDialog(byId("swarm-inject-dialog"));
      });
    }

    const injectCancelBtn = byId("swarm-inject-cancel-btn");
    if (injectCancelBtn) {
      injectCancelBtn.addEventListener("click", function () {
        closeSwarmDialog(byId("swarm-inject-dialog"));
      });
    }

    const injectForm = byId("swarm-inject-form");
    if (injectForm) {
      injectForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const titleEl = byId("swarm-inject-title");
        const descEl = byId("swarm-inject-desc");
        const pathsEl = byId("swarm-inject-paths");
        const depsEl = byId("swarm-inject-deps");
        const prefEl = byId("swarm-inject-preferred");

        const title = titleEl ? String(titleEl.value || "").trim() : "";
        if (!title) {
          setFeedback("Inject task title is required.", "err");
          focusEl(titleEl);
          return;
        }
        const paths = parseCommaSeparatedList(pathsEl ? pathsEl.value : "");
        const deps = parseCommaSeparatedList(depsEl ? depsEl.value : "");
        const preferred = prefEl ? String(prefEl.value || "").trim() : "";

        const ok = await postSwarmAction("/api/swarm/tasks", "Inject Task", {
          method: "POST",
          payload: {
            title: title,
            description: descEl ? String(descEl.value || "") : "",
            allowed_paths: paths.length > 0 ? paths : null,
            depends_on: deps.length > 0 ? deps : null,
            preferred_agent: preferred ? preferred : null,
          },
        });
        if (ok) {
          if (titleEl) titleEl.value = "";
          if (descEl) descEl.value = "";
          if (pathsEl) pathsEl.value = "";
          if (depsEl) depsEl.value = "";
          if (prefEl) prefEl.value = "";
          closeSwarmDialog(byId("swarm-inject-dialog"));
        }
      });
    }

    const editCancelBtn = byId("swarm-edit-cancel-btn");
    if (editCancelBtn) {
      editCancelBtn.addEventListener("click", function () {
        closeSwarmDialog(byId("swarm-edit-dialog"));
      });
    }

    const editForm = byId("swarm-edit-form");
    if (editForm) {
      editForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const taskId = Number(
          byId("swarm-edit-task-id") ? byId("swarm-edit-task-id").value : 0
        );
        const titleEl = byId("swarm-edit-title");
        const descEl = byId("swarm-edit-desc");
        const pathsEl = byId("swarm-edit-paths");
        const prioEl = byId("swarm-edit-priority");
        if (!taskId || taskId < 1) {
          setFeedback("Invalid task ID for edit.", "err");
          return;
        }
        const payload = {};
        const title = titleEl ? String(titleEl.value || "").trim() : "";
        if (title) {
          payload.title = title;
        }
        if (descEl) {
          payload.description = String(descEl.value || "");
        }
        const paths = parseCommaSeparatedList(pathsEl ? pathsEl.value : "");
        if (paths.length > 0) {
          payload.allowed_paths = paths;
        }
        const rawPrio = prioEl ? String(prioEl.value || "").trim() : "";
        if (rawPrio !== "") {
          const parsedPrio = Number(rawPrio);
          if (Number.isInteger(parsedPrio)) {
            payload.priority = parsedPrio;
          }
        }
        const ok = await postSwarmAction(
          "/api/swarm/tasks/" + encodeURIComponent(String(taskId)),
          "Edit Task",
          {
            method: "PATCH",
            payload: payload,
          }
        );
        if (ok) {
          closeSwarmDialog(byId("swarm-edit-dialog"));
        }
      });
    }

    const overrideCancelBtn = byId("swarm-override-cancel-btn");
    if (overrideCancelBtn) {
      overrideCancelBtn.addEventListener("click", function () {
        closeSwarmDialog(byId("swarm-override-dialog"));
      });
    }

    const overrideForm = byId("swarm-override-form");
    if (overrideForm) {
      overrideForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const taskId = Number(
          byId("swarm-override-task-id") ? byId("swarm-override-task-id").value : 0
        );
        const statusEl = byId("swarm-override-status");
        const reasonEl = byId("swarm-override-reason");
        const approveEl = byId("swarm-override-approve");
        if (!taskId || taskId < 1) {
          setFeedback("Invalid task ID for override.", "err");
          return;
        }
        const reason = reasonEl ? String(reasonEl.value || "").trim() : "";
        const ok = await postSwarmAction(
          "/api/swarm/tasks/" + encodeURIComponent(String(taskId)) + "/override",
          "Override Task",
          {
            method: "POST",
            payload: {
              to_status: statusEl ? String(statusEl.value || "QUEUED") : "QUEUED",
              reason: reason ? reason : null,
              approve_external: Boolean(approveEl && approveEl.checked),
            },
          }
        );
        if (ok) {
          closeSwarmDialog(byId("swarm-override-dialog"));
        }
      });
    }

    const promoteBtn = byId("swarm-promote-btn");
    if (promoteBtn) {
      promoteBtn.addEventListener("click", function () {
        const mergeEl = byId("swarm-promote-merge");
        const partialEl = byId("swarm-promote-partial");
        postSwarmAction("/api/swarm/promote", "Promote Swarm", {
          method: "POST",
          payload: {
            merge: Boolean(mergeEl && mergeEl.checked),
            allow_partial: Boolean(partialEl && partialEl.checked),
          },
        });
      });
    }

    const cleanBtn = byId("swarm-clean-btn");
    if (cleanBtn) {
      cleanBtn.addEventListener("click", function () {
        postSwarmAction("/api/swarm/clean", "Clean Swarm", {
          method: "POST",
          payload: {},
        });
      });
    }

    const filterBtns = document.querySelectorAll("[data-swarm-filter]");
    if (filterBtns) {
      for (let i = 0; i < filterBtns.length; i += 1) {
        (function (btn) {
          btn.addEventListener("click", function () {
            const key =
              (btn.dataset && btn.dataset.swarmFilter) ||
              (typeof btn.getAttribute === "function"
                ? btn.getAttribute("data-swarm-filter")
                : "") ||
              "ALL";
            swarmQueueFilter = String(key).toUpperCase();
            if (lastSwarmState) {
              renderSwarmQueueRail(lastSwarmState);
              updateSwarmAvailability(lastSnapshot, lastSwarmState);
            } else {
              syncQueueFilterChips([]);
            }
          });
        })(filterBtns[i]);
      }
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    updateActionAvailability(null);
    updateSwarmAvailability(null, null);
    syncHealthButtons();
    updateModelCacheBadge(null);
    syncMotionButton();
    syncStageMode(null);
    activateTab(DEFAULT_TAB_ID, false);
    bindUiHandlers();
    fetchState();
    fetchSwarmState();
    fetchSwarmConfig({ silent: true });
    discoverModels({ cacheOnly: true, silent: true });
    connectSse();
  });
})();
