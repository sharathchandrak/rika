"use strict";

(function () {
  const MAX_STREAM_LINES = 250;

  let actionInFlight = false;
  let showDecisionsMarkdown = false;
  let lastSnapshot = null;
  let eventSource = null;
  let inspectorSeq = 0;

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

  function setActionsDisabled(disabled) {
    actionInFlight = disabled;
    const buttons = document.querySelectorAll("button[data-action]");
    for (let i = 0; i < buttons.length; i += 1) {
      buttons[i].disabled = disabled;
    }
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
      nameBadge.textContent = room.name ? String(room.name) : "Room";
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

  function renderAgents(agents) {
    const list = byId("agent-list");
    clearChildren(list);
    if (!Array.isArray(agents) || agents.length === 0) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No agents configured.";
      list.appendChild(empty);
      return;
    }

    for (let i = 0; i < agents.length; i += 1) {
      const agent = agents[i];
      const li = document.createElement("li");
      li.className = "list-item";

      const row = document.createElement("div");
      row.className = "list-item-row";

      const title = document.createElement("span");
      title.className = "list-item-title";
      title.textContent =
        String(agent.name || "unknown") +
        " (" +
        String(agent.adapter || agent.name || "-") +
        ")";
      row.appendChild(title);

      const badges = document.createElement("div");
      badges.className = "list-item-row";
      badges.appendChild(
        makeBadge(
          agent.enabled ? "ENABLED" : "DISABLED",
          agent.enabled ? "badge-neutral" : "badge-warn"
        )
      );
      badges.appendChild(
        makeBadge(
          String(agent.status || "READY"),
          statusBadgeVariant(agent.status)
        )
      );
      row.appendChild(badges);
      li.appendChild(row);

      const meta = document.createElement("div");
      meta.className = "list-item-meta";
      let metaText = "turns: " + String(agent.turns !== undefined ? agent.turns : 0);
      if (agent.cooldown_until) {
        metaText += " | cooldown_until: " + String(agent.cooldown_until);
      }
      meta.textContent = metaText;
      li.appendChild(meta);

      if (agent.last_error) {
        const err = document.createElement("div");
        err.className = "list-item-error";
        err.textContent = String(agent.last_error);
        li.appendChild(err);
      }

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
    bindUiHandlers();
    fetchState();
    connectSse();
  });
})();
