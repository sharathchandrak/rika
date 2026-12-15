"use strict";

(function () {
  const MAX_STREAM_LINES = 250;

  let actionInFlight = false;
  let discoverInFlight = false;
  let hasLiveDiscovery = false;
  let showDecisionsMarkdown = false;
  let lastSnapshot = null;
  let eventSource = null;
  let inspectorSeq = 0;
  let agentRowSeq = 0;
  let discoveredModels = Object.create(null);
  let openEditors = Object.create(null);
  let editorDrafts = Object.create(null);
  let savingAgents = Object.create(null);
  let renderedDatalistKeys = Object.create(null);
  let renderedEffortKeys = Object.create(null);

  function byId(id) {
    return document.getElementById(id);
  }

  function clearChildren(el) {
    while (el.firstChild) {
      el.removeChild(el.firstChild);
    }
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
    byId("room-phase").textContent = room.phase ? String(room.phase) : "-";
    byId("room-status").textContent = room.status ? String(room.status) : "-";
    byId("room-round").textContent = String(
      room.current_round !== undefined && room.current_round !== null
        ? room.current_round
        : 0
    );
    byId("room-decisions-rev").textContent = String(
      room.decisions_rev !== undefined && room.decisions_rev !== null
        ? room.decisions_rev
        : 0
    );
    const eff = quorum.effective_quorum !== undefined ? quorum.effective_quorum : 0;
    const minQ = quorum.min_quorum !== undefined ? quorum.min_quorum : 0;
    byId("room-quorum").textContent = String(eff) + " / " + String(minQ);
  }

  function snapshotDraftForAgent(agent) {
    return {
      enabled: Boolean(agent && agent.enabled),
      model: agent && agent.configured_model ? String(agent.configured_model) : "",
      effort: agent && agent.configured_effort ? String(agent.configured_effort) : "",
    };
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
    parts.push(
      "turns: " +
        String(
          agent && agent.turns !== undefined && agent.turns !== null
            ? agent.turns
            : 0
        )
    );
    if (agent && agent.cooldown_until) {
      parts.push("cooldown_until: " + String(agent.cooldown_until));
    }
    return parts.join(" | ");
  }

  function syncAgentDatalist(name, datalistEl) {
    const discovery = discoveredModels[name] || null;
    const models =
      discovery && Array.isArray(discovery.models) ? discovery.models : [];
    const items = [];
    const seen = Object.create(null);
    for (let i = 0; i < models.length; i += 1) {
      const m = models[i];
      if (m && typeof m.id === "string" && m.id && !seen[m.id]) {
        seen[m.id] = true;
        items.push({
          id: m.id,
          label: typeof m.label === "string" && m.label ? m.label : m.id,
        });
      }
    }
    if (
      discovery &&
      typeof discovery.default_model === "string" &&
      discovery.default_model &&
      !seen[discovery.default_model]
    ) {
      seen[discovery.default_model] = true;
      items.push({
        id: discovery.default_model,
        label: discovery.default_model + " (CLI default)",
      });
    }
    const signature = JSON.stringify(items);
    if (renderedDatalistKeys[name] === signature) {
      return;
    }
    renderedDatalistKeys[name] = signature;
    clearChildren(datalistEl);
    for (let i = 0; i < items.length; i += 1) {
      const opt = document.createElement("option");
      opt.value = items[i].id;
      opt.textContent = items[i].label;
      datalistEl.appendChild(opt);
    }
  }

  function syncAgentEffortOptions(name, effortSelect, agent) {
    const rawOptions =
      agent && Array.isArray(agent.effort_options) ? agent.effort_options : [];
    const effortOptions = [];
    const seen = Object.create(null);
    for (let i = 0; i < rawOptions.length; i += 1) {
      const val = String(rawOptions[i] || "");
      if (val && !seen[val]) {
        seen[val] = true;
        effortOptions.push(val);
      }
    }
    const configuredEffort =
      agent && agent.configured_effort ? String(agent.configured_effort) : "";
    if (configuredEffort && !seen[configuredEffort]) {
      seen[configuredEffort] = true;
      effortOptions.push(configuredEffort);
    }
    const signature = JSON.stringify(effortOptions);
    if (renderedEffortKeys[name] === signature) {
      return false;
    }
    renderedEffortKeys[name] = signature;
    clearChildren(effortSelect);
    const defaultOpt = document.createElement("option");
    defaultOpt.value = "";
    defaultOpt.textContent = "CLI default";
    effortSelect.appendChild(defaultOpt);
    for (let i = 0; i < effortOptions.length; i += 1) {
      const opt = document.createElement("option");
      opt.value = effortOptions[i];
      opt.textContent = effortOptions[i];
      effortSelect.appendChild(opt);
    }
    return true;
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
  }

  async function saveAgentConfig(name, li) {
    if (savingAgents[name]) {
      return false;
    }
    const refs = li._rikaRefs;
    const enabled = Boolean(refs.enabledInput.checked);
    const rawModel = String(refs.modelInput.value || "").trim();
    const rawEffort = String(refs.effortSelect.value || "").trim();
    editorDrafts[name] = {
      enabled: enabled,
      model: rawModel,
      effort: rawEffort,
    };

    savingAgents[name] = true;
    syncEditorButtons(refs, name);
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
    }
    refs.configureBtn.classList.toggle("hidden", !configurable);

    const isOpen = configurable && Boolean(openEditors[name]);
    refs.configureBtn.textContent = isOpen ? "Close" : "Configure";
    refs.editorEl.classList.toggle("hidden", !isOpen);

    const prevEffort = isOpen
      ? String(
          refs.effortSelect.value ||
            (editorDrafts[name] ? editorDrafts[name].effort : "") ||
            ""
        )
      : "";
    syncAgentDatalist(name, refs.datalistEl);
    const effortRebuilt = syncAgentEffortOptions(name, refs.effortSelect, agent);

    if (!isOpen) {
      const base = snapshotDraftForAgent(agent);
      refs.enabledInput.checked = base.enabled;
      refs.modelInput.value = base.model;
      refs.effortSelect.value = base.effort;
    } else if (forceSyncInputs) {
      const draft = editorDrafts[name] || snapshotDraftForAgent(agent);
      refs.enabledInput.checked = Boolean(draft.enabled);
      refs.modelInput.value = String(draft.model || "");
      refs.effortSelect.value = String(draft.effort || "");
    } else if (effortRebuilt) {
      refs.effortSelect.value = prevEffort;
    }

    syncEditorButtons(refs, name);
  }

  function buildAgentRow(name, agent) {
    const rowUid = ++agentRowSeq;
    const li = document.createElement("li");
    li.className = "list-item";
    li.dataset.agent = name;

    const row = document.createElement("div");
    row.className = "list-item-row";

    const titleEl = document.createElement("span");
    titleEl.className = "list-item-title";
    row.appendChild(titleEl);

    const badges = document.createElement("div");
    badges.className = "list-item-row";
    const enabledBadge = makeBadge("ENABLED", "badge-neutral");
    const statusBadge = makeBadge("READY", "badge-ok");
    const configureBtn = document.createElement("button");
    configureBtn.type = "button";
    configureBtn.className = "btn btn-small btn-secondary";
    configureBtn.textContent = "Configure";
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

    const editorEl = document.createElement("div");
    editorEl.className = "agent-editor hidden";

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
    const modelInput = document.createElement("input");
    modelInput.type = "text";
    modelInput.className = "input-text";
    modelInput.id = "agent-model-" + String(rowUid);
    modelInput.placeholder = "CLI default";
    modelLabel.htmlFor = modelInput.id;
    const datalistEl = document.createElement("datalist");
    datalistEl.id = "agent-models-" + String(rowUid);
    modelInput.setAttribute("list", datalistEl.id);
    modelField.appendChild(modelLabel);
    modelField.appendChild(modelInput);
    modelField.appendChild(datalistEl);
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

    editorEl.appendChild(grid);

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
    editorEl.appendChild(actionsRow);

    li.appendChild(editorEl);

    li._rikaRefs = {
      titleEl: titleEl,
      enabledBadge: enabledBadge,
      statusBadge: statusBadge,
      configureBtn: configureBtn,
      metaEl: metaEl,
      discoveryEl: discoveryEl,
      errEl: errEl,
      editorEl: editorEl,
      enabledInput: enabledInput,
      modelInput: modelInput,
      datalistEl: datalistEl,
      effortSelect: effortSelect,
      saveBtn: saveBtn,
      cancelBtn: cancelBtn,
    };
    li._rikaAgent = agent;

    configureBtn.addEventListener("click", function () {
      if (openEditors[name]) {
        delete openEditors[name];
        delete editorDrafts[name];
        updateAgentRow(li, li._rikaAgent, true);
      } else {
        openEditors[name] = true;
        editorDrafts[name] = snapshotDraftForAgent(li._rikaAgent);
        updateAgentRow(li, li._rikaAgent, true);
      }
    });

    enabledInput.addEventListener("change", function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(li._rikaAgent);
      }
      editorDrafts[name].enabled = Boolean(enabledInput.checked);
    });

    const syncModelDraft = function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(li._rikaAgent);
      }
      editorDrafts[name].model = String(modelInput.value || "");
    };
    modelInput.addEventListener("input", syncModelDraft);
    modelInput.addEventListener("change", syncModelDraft);

    effortSelect.addEventListener("change", function () {
      if (!editorDrafts[name]) {
        editorDrafts[name] = snapshotDraftForAgent(li._rikaAgent);
      }
      editorDrafts[name].effort = String(effortSelect.value || "");
    });

    cancelBtn.addEventListener("click", function () {
      delete openEditors[name];
      delete editorDrafts[name];
      updateAgentRow(li, li._rikaAgent, true);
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
      renderedDatalistKeys = Object.create(null);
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
    const openKeys = Object.keys(openEditors);
    for (let i = 0; i < openKeys.length; i += 1) {
      if (!activeNames[openKeys[i]]) {
        delete openEditors[openKeys[i]];
      }
    }
    const draftKeys = Object.keys(editorDrafts);
    for (let i = 0; i < draftKeys.length; i += 1) {
      if (!activeNames[draftKeys[i]]) {
        delete editorDrafts[draftKeys[i]];
      }
    }
    renderedDatalistKeys = Object.create(null);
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

  function renderBrief(briefMd) {
    const pre = byId("brief-content");
    if (!pre) {
      return;
    }
    const text = typeof briefMd === "string" ? briefMd : "";
    pre.textContent = text.trim() ? text : "No task brief yet.";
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
      let parts = [];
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
          String(wt.check_exit_code !== null && wt.check_exit_code !== undefined ? wt.check_exit_code : "-") +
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
    renderRoomState(state);
    renderAgents(state.agents);
    renderBrief(state.brief_md);
    renderDecisions(state.decisions, state.decisions_md);
    renderRounds(state.rounds);
    renderEvents(state.events);
    renderArtifacts(state.artifacts);
    renderWorktrees(state.worktrees);
    updateActionAvailability(state);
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
      const body = entry.text !== undefined ? String(entry.text) : JSON.stringify(entry);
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
      "Diff: #" + String(worktreeId) + " " + String(agentName || "") + " (" + String(runId || "") + ")"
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

    if (!cacheOnly && discoverInFlight) {
      return false;
    }
    if (!cacheOnly) {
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
        if (
          !hasLiveDiscovery &&
          !discoverInFlight &&
          data &&
          data.cached &&
          data.agents &&
          typeof data.agents === "object"
        ) {
          discoveredModels = data.agents;
          if (lastSnapshot && Array.isArray(lastSnapshot.agents)) {
            renderAgents(lastSnapshot.agents);
          }
        }
        return true;
      }

      hasLiveDiscovery = true;
      if (data && data.agents && typeof data.agents === "object") {
        discoveredModels = data.agents;
      } else {
        discoveredModels = {};
      }
      if (lastSnapshot && Array.isArray(lastSnapshot.agents)) {
        renderAgents(lastSnapshot.agents);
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
      if (!cacheOnly) {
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
        return;
      }
      applySnapshot(data);
    } catch (err) {
      setFeedback("State refresh error: " + String(err), "err");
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

      setFeedback(
        label + " completed: " + JSON.stringify(data),
        "ok"
      );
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

  function bindUiHandlers() {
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

    byId("council-form").addEventListener("submit", function (event) {
      event.preventDefault();
      const rawTask = byId("council-task").value.trim();
      const allowPartial = byId("council-allow-partial").checked;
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
  }

  document.addEventListener("DOMContentLoaded", function () {
    updateActionAvailability(null);
    bindUiHandlers();
    fetchState();
    discoverModels({ cacheOnly: true, silent: true });
    connectSse();
  });
})();
