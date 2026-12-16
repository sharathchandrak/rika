# 2026-12-16 — Wave 6.1 (`v0.4.0`) Spec-vs-Code Drift Report

**Scope:** `c:/Own Projects/Sandboxes/rika` (`main` across `1979b6e..fc5f0f3`: commits `9444d5e`, `2860e14`, `7a5463f`, `e05ae58`, `9df260e`, and `fc5f0f3`) audited strictly **read-only** via `egm-codebase-details` against [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](../superpowers/specs/2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md) (§1–§6), [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), and [2026-12-16_WAVE6_DRIFT_REPORT.md](2026-12-16_WAVE6_DRIFT_REPORT.md). *(Pre-bump snapshot verified prior to the `0.4.0` version bump and `ROADMAP.md` / `CHECKPOINTS.md` release commit.)*

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:** `3` Wave 6.1 minor nits (`#2` resolved in the `v0.4.0` release commit `docs/ROADMAP.md` §3 update) + `7` unchanged Wave 6 minor nits + `13` unchanged Wave 1–5 carried-forward nits + `1` carried-forward `ADAPTER_NOTES.md:69` version-label nit
- **Wave 6 Host-Blocked `claude` Verification Gap:** **Resolved** in Wave 6.1 (`fc5f0f3`: live `claude 2.1.348 (Claude Code)` `auth status`, Turn 1 `READ_ONLY`, Turn 2 `-r` resume, `WORKTREE_WRITE`, and 3-way `doctor`/`council`/`critique`/`bakeoff`/`ui` E2E verified)

---

## 1. Deliverables §1–§4 & Scope Boundary Alignment (`1979b6e..fc5f0f3`)

### Deliverable 1 — Human-Readable `#action-feedback` Banner (`src/rika/static/app.js`)
- **Aligned (`0` Blockers, `0` Majors):**
  - `src/rika/static/index.html:55-60` preserves `#action-feedback` (`role="status"`, `aria-live="polite"`, `.feedback-banner.hidden`).
  - `src/rika/static/app.js:150-344` implements `truncateFeedbackText()` (normalizes whitespace, caps `<= 240` chars with `"..."`), `roundFeedbackKind()`, and `formatActionFeedback(endpoint, label, data)` covering `/api/council`, `/api/critique`, `/api/retry` (including sparse `round_no == null` mocks), `/api/lock`, `/api/bakeoff`, `/api/clean`, and fallback endpoints.
  - `src/rika/static/app.js:2874-2875` routes `postAction()` through `formatActionFeedback()` and `setFeedback()` (`:361-380`, `textContent`-only, strictly `"ok" | "err" | "info"`, zero `JSON.stringify` dumps).
  - Verified by `tests/test_ui_static.py:2240-2590` and live Chrome DevTools E2E (`"Locked Decision D-2 (Rev 2, phase LOCKED)."`).

### Deliverable 2 — Post-Lock `total_turns` & Concise Bake-Off Lifecycle `detail`
- **Aligned (`0` Blockers, `0` Majors):**
  - `src/rika/db.py:541-554, 673-676` adds `_sql_count_agent_total_turns(conn, room_id)` and `_ReadQueryMixin.count_agent_total_turns()` counting strictly `type = 'TURN_OK'` for `author != 'rika' AND author != ''` inside `ReadOnlyDatabase.snapshot()`.
  - `src/rika/queries.py:445-460, 534-585` keeps `read_room_summary()` and `read_hot_context()` unchanged at the exact `12` agent keys, while `collect_room_state()` (`:588-620`) attaches `agent["total_turns"] = max(int(agent["turns"]), int(total_turns_by_agent.get(agent["name"], 0)))`.
  - `src/rika/static/app.js:346-359` defines shared `resolveDisplayTurns(agent)` used in both `formatAgentMeta()` (`:732`) and `deriveStageModel()` (`:1837`).
  - `src/rika/bakeoff.py:717-740` defines `_format_lifecycle_detail()`, applied across all 4 failure/completion `_emit_lifecycle_event` sites in `_run_candidate()` (`:933-942` bootstrap failure, `:1001-1010` authoring failure, `:1047-1056` diff capture failure, `:1094-1107` check completion), emitting `<= 120`-char single-line stage tickers (`"Checks passed (exit 0)"`, `22` chars) while preserving diagnostic `StreamEvent.text` and full SQLite `check_summary`.
  - Verified by `tests/test_queries.py:852-857, 940-1032` and `tests/test_bakeoff.py:1629-1824`.

### Deliverable 3 — `agy` `finished_reason == "print_timeout"` Handling
- **Aligned (`0` Blockers, `0` Majors):**
  - `src/rika/adapters/base.py:171-181, 584-599` adds `ParsedTurnOutcome.timed_out: bool = False` and updates `CliAdapterBase.run_turn()` on `run_out.timed_out or parsed.timed_out` to return `TurnResult(status="TIMEOUT", artifact_path=None, exit_code=None if run_out.timed_out else run_out.exit_code, cooldown_sec=None, ...)` without staging writes.
  - `src/rika/adapters/agy.py:50-52, 136, 257-279, 311-332` defines `_PRINT_TIMEOUT_RE`, tracks `self.finished_reason`, emits `activity="error"` telemetry (`"agy print_timeout exceeded"`) in `on_stdout_events()`, and maps `finished_reason == "print_timeout"` (plus empty/`None`/`SUCCESS` `stderr` fallback) to `ParsedTurnOutcome(timed_out=True)`.
  - `AgyAdapter.build_turn_argv()` (`src/rika/adapters/agy.py:365-397`) remains unchanged (`--print-timeout <N>s`).
  - Verified by `tests/test_adapters.py:1651-1858`.

### Deliverable 4 — Expressive Phase-Aware Cyber-Dojo Stage & Atmospheric Motion
- **Aligned (`0` Blockers, `0` Majors):**
  - `src/rika/static/index.html:201-212` places `#stage-phase-banner` directly above `#cyber-dojo-stage` inside `.stage-card-shell`, preserving all `57` tested DOM IDs, `5` ARIA tabs/panels, and strict CSP (`0` inline `script`/`style`/`on*`).
  - `src/rika/static/app.js:23-36, 1816-2141` applies `phase-<phase_lower>` cleanly across all 5 phases, emits `.conduit-packet` on active conduits (`:2041-2046`), updates `buildMechaOrbSvg()` (`viewBox="0 0 120 120"`, `cy="64"`, `r="42"`, Council/Critique/Forge/Fault SVG layers with `setAttribute("class", ...)` and zero `innerHTML`/`element.style.*`).
  - `src/rika/static/styles.css:636-981, 1283-1586` preserves the 5-column `.cyber-dojo-stage` grid with `26px` conduits and `@media (max-width: 900px)` collapse, wraps active compositor-only (`transform`/`opacity`, `>= 1.2s` / `<= 2 Hz`) animations inside `@media (prefers-reduced-motion: no-preference)`, enforces `body.motion-paused .rika-anim { animation-play-state: paused !important; }`, renders settled errors statically, and keeps `.hidden { display: none; }` as the final `display:` rule.
  - Verified by `tests/test_ui_static.py:19-173, 2593-3152`.

### Scope & Non-Goal Boundary Verification
- **Wave 7 Spec & Code Isolation:** `docs/superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md` is completely untouched (`git diff --name-only 1979b6e..HEAD` excludes it); zero Wave 7 Swarm tables/columns in `src/rika/db.py:19-165`, zero Swarm CLI/UI/adapter additions, zero `.ai-context/`, zero Node/Vite pipelines, and zero dependency changes in `pyproject.toml` / `uv.lock`.

---

## 2. Status of Carried-Forward & New Minor / Nits

### Resolved Since Wave 6
- **Host-Blocked `claude` Verification (`2026-12-16_WAVE6_DRIFT_REPORT.md:12`):** Resolved in `fc5f0f3` (`docs/designs/ADAPTER_NOTES.md:106-127`, `docs/ROADMAP.md:53`) with live `claude 2.1.348 (Claude Code)` Turn 1 `READ_ONLY`, Turn 2 `-r` resume, `WORKTREE_WRITE`, and 3-way `doctor`/`council`/`critique`/`bakeoff` verification.

### Wave 6.1 Minor / Nits (`3` 🔵 Minor / Nit)
1. **`ADAPTER_NOTES.md` omits `agy` `finished_reason == "print_timeout"` schema & retains Wave 5 `Scope:` header (`docs/designs/ADAPTER_NOTES.md:4, 58-65, 130`):** `Scope:` stops at Wave 5 (`2026-12-15`) and `agy` Output Events / §3 do not yet note the `result.finished_reason == "print_timeout"` envelope. *(Cosmetic doc nit; deferred.)*
2. **Wave 6 `ROADMAP.md` §3 status heading (`docs/ROADMAP.md:21`):** Pre-bump snapshot still read `*(Track A — Design Spec Drafted)*`; updated immediately in the `v0.4.0` release commit.
3. **Minor CSS stroke-color palette choice vs. Design Doc §3.4 prose (`src/rika/static/styles.css:875-885, 917-923` vs. Design Doc §3.4 `:121-123`):** `styles.css` maps `.orb-loop-radar` to `var(--cyan)`, `.orb-forge-aura` to `var(--violet)` (paired with `var(--ok)` on `.orb-verify-ring`), `.orb-smoke` to `var(--warn)`, and `.orb-spark` to `var(--err)` instead of literal prose color words ("amber radar", "ember/emerald forge", "slate/crimson smoke"). *(Cosmetic styling choice; keep as-is.)*

### Unchanged Carried-Forward Items (`7` Wave 6 + `13` Wave 1–5 + `1` `ADAPTER_NOTES.md:69`)
- **Wave 6 (`7`):** `orchestrator.py:181` `--task` wording; `settings.py:640,648,650,712` sync stat calls inside `discover_domain_models`; `settings.py:409-417` `discovered_at: None` fallback; duplicated `agy` effort order (`agy.py:24`, `config.py:26`); `app.js:1804-1806, 2142-2146, 1309-1314` BOM slice / `.join(",")` / pre-discovery draft; `README.md:70` & `tests/test_ui_static.py:1,496` `"3-column"` / `"manifest-view"`; Wave 6 edge-case assertion density.
- **Wave 1–5 (`13` + `ADAPTER_NOTES.md:69`):** Unchanged from [2026-12-16_WAVE6_DRIFT_REPORT.md](2026-12-16_WAVE6_DRIFT_REPORT.md#L25-L42) (`ADAPTER_NOTES.md:69` `1.5.30` `--help` note, `queries.py`/`config.py` constant exports, `db.py` `connect_read_only()` text & `CREATE TABLE` order, writable legacy `get_agent_health`/`list_agent_health`, `log_event` default, `lock --edit` post-editor check, cancelled `TIMEOUT` `duration_ms=0`, `compiler.py`, `blackboard.py`, `cli.py` `doctor --smoke`, `claude.py`/`agy.py` Wave 1 flags, residual `"room"` prose, and `settings.py`/`queries.py` `assert`/aliases).

---

## 3. Documented Wave 6.1 SDD Rulings

1. Whole-branch `pro` code review (`1979b6e..9df260e`) returned **`Ready to merge? Yes`** (`0` Critical, `0` Important) and ruled to **proceed without a pre-verification fix wave** over `5` cosmetic/synthetic-mock deferred minors (trailing JSON newlines on synthetic errors and non-int round-number mock formatting).
