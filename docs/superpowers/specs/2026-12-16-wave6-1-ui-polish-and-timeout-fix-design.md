# Design Document — Wave 6.1 (`v0.4.0`): Cyber-Dojo Polish, Stage Atmospheric Motion & `agy` Print-Timeout Fix

**Date:** 2026-12-16  
**Status:** Approved — Ready for Implementation Planning (`0` Unresolved Blockers / `0` Unresolved Majors — Builder Check & 4-Persona EGM Verified)  
**Parent Release:** Wave 6 (`v0.4.0`, Track A)  
**Target Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4)  
**Predecessor Spec:** [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](2026-12-16-wave6-cyber-dojo-ui-studio-design.md)  
**Successor Spec:** [2026-12-16-wave7-swarm-orchestrator-design.md](2026-12-16-wave7-swarm-orchestrator-design.md)

---

## 1. Intent & Why

Live end-to-end browser testing of `rika ui` (`86d286f`) building *Neon Orbit Breaker* surfaced three immediate UX flaws in the Cyber-Dojo Studio plus one latent `agy` timeout bug discovered during CLI log forensics:

1. **Raw JSON Dump in `#action-feedback` (`src/rika/static/app.js`):** Completing `council`, `critique`, `retry`, `lock`, `bakeoff`, or `clean` calls `setFeedback(label + " completed: " + JSON.stringify(data), "ok")`, flooding the top of the viewport with multi-paragraph Python/JSON result dumps containing file paths and multiline `node --test` output already shown cleanly inside the **Bake-Off** tab and **Inspector**.
2. **Post-Lock Turn Reset (`t:0`) & Noisy Stage Tickers (`src/rika/queries.py`, `src/rika/bakeoff.py`, `src/rika/static/app.js`):**
   - `rika lock` archives `agent_sessions` (`decisions_rev` advances), so active-session `turns` drops to `0` (`t:0`) on both the Agent Roster (`formatAgentMeta`) and Cyber-Dojo stage cards (`deriveStageModel`) even after two full discussion rounds and a bake-off completed (`3` completed `TURN_OK` turns).
   - `bakeoff.py` passes raw multiline `check_summary` / `turn_err` strings directly into `StreamEvent.detail` across `_run_candidate()`, crowding small stage cards with clipped test/error logs.
3. **Uniform Ring Animations Across Distinct Phases (`src/rika/static/styles.css`, `src/rika/static/app.js`):** Today all agents render identical spinning SVG rings regardless of whether they are debating peer deltas (`Critique`), forging worktree code + running tests (`Bake-Off`), or failing/retrying (`Error`/`Cooldown`). Live testing feedback explicitly requested **phase-aware orchestration visuals** plus **atmospheric effects** (rising forge fumes/steam while working/baking, swirling churn vapor + issue radar in Critique, curling dark smoke + spark jitter on error/retry) ahead of `Wave 7`'s Hybrid Split Cockpit.
4. **Latent `agy` `finished_reason == "print_timeout"` Silent `OK` (`src/rika/adapters/base.py`, `src/rika/adapters/agy.py`):** Live probing of `agy.exe 1.5.31` with `--input-format stream-json --output-format stream-json --print-timeout <N>s` established that when `agy`'s internal print timer fires first, `agy` exits **`0`** with `{"event": "result", "result": {"status": "SUCCESS", "response": "", "finished_reason": "print_timeout"}}` (and emits `AGY_ERROR ... "reason":"print_timeout"` on `stderr`). Because `_AgyTurnParser` does not check `finished_reason == "print_timeout"`, any turn where `agy`'s internal `--print-timeout` beats Rika's outer `asyncio` timer would otherwise be recorded as an empty `TURN_OK` instead of `TIMEOUT`.

---

## 2. Approaches Considered & Sequencing Decision

| Approach | Summary | Tradeoffs | Verdict |
| :--- | :--- | :--- | :--- |
| **Approach 1: Clean `v0.4.0` Polish First, Then Full Parallel Wave 7 Swarm (`v0.5.0`)** | Ship the self-contained Wave 6.1 fixes (`#action-feedback`, `total_turns` + clean check ticker, `finished_reason=print_timeout`, expressive phase animations + fumes/smoke, and live 3-way Claude verification) as `v0.4.0`; design & build Wave 7 Autonomous Swarm Engine + Option C queue rail in `v0.5.0`. | Ships already-tested Wave 6 cleanly without holding `v0.4.0` hostage to a multi-table Swarm backend; keeps each release reviewable. | **Selected** |
| **Approach 2: Monolithic Single Release (`v0.4.0` + Swarm)** | Defer all polish and build Wave 7 Swarm + Option C queue rail together before cutting one release. | Only edits stage UI once, but conflates trivial UX/bug fixes with high-risk DAG/git-merge concurrency. | Rejected |
| **Approach 3: Sequential-First Swarm (`Wave 7a`)** | Same Approach 1 split, except Swarm runs sequentially in `Wave 7a` before parallel worktrees in `Wave 7b`. | Avoids merge logic initially, but loses simultaneous worker execution requested in Wave 7. | Rejected (see [Wave 7 Spec](2026-12-16-wave7-swarm-orchestrator-design.md) for parallel scope) |

### Out of Scope for Wave 6.1 (Deferred to `Wave 7 / v0.5.0`)
- Dynamic Main Orchestrator task queue, worker task DAG scheduling, `SWARM` SQLite tables/phase, cross-CLI verifier loop, out-of-tree integration branch merging, and the interactive Queue Rail (`+ Inject`, `Pause Swarm`, task `Override`).
- New Python dependencies, `vite`/Node build pipelines, or relaxing CSP / DOM-safety rules.

---

## 3. Technical Design

### 3.1 Human-Readable `#action-feedback` Banner (`src/rika/static/app.js`)
Replace `setFeedback(label + " completed: " + JSON.stringify(data), "ok")` in `postAction()` with a deterministic helper `formatActionFeedback(endpoint, label, data)` returning `{ text, kind }` capped at `<= 240` characters (truncating cleanly with `"..."` when exceeding `240` chars, plain text rendered strictly via `textContent`, zero JSON dumps), using strictly the existing banner variants `"ok" | "err" | "info"` (`setFeedback()` / `styles.css` intentionally have no `"warn"` variant):

- `/api/council`, `/api/critique`, `/api/retry`:
  - Guard sparse mocks cleanly (e.g., `{ status: "COMPLETED" }` without `round_no`): if `round_no == null`, format `"{label} completed: {status}."` (or `label + " completed."` when `status == null`).
  - Otherwise read `round_no`, `attempt_no`, `status`, `succeeded_agents`, `failed_agents`, `skipped_agents` from `RoundRunSummary` JSON and format:
    `"{label} R{round_no}{ (attempt N) if > 1}: {status} — {len(ok)} ok{, N failed}{, M skipped}."` (`kind = "ok"` if `status == "COMPLETED"`, `"err"` if `status in ("FAILED", "QUORUM_NOT_MET")`, else `"info"`).
- `/api/lock`:
  - When `decision_id != null`: format `"Locked Decision D-{decision_id} (Rev {decisions_rev}, phase {phase})."` with `kind = "ok"`. Otherwise fallback cleanly.
- `/api/bakeoff`:
  - Read `results` list (default `[]`).
  - If `results.length === 0`: return `"Bake-Off completed (0 agents ran)."` with `kind = "info"`.
  - Otherwise count `passed` (`r.status === "PASSED"`) out of `total = results.length` and format compact per-agent chips (`"agy PASSED, codex PASSED"`):
    `"Bake-Off {passed}/{total} passed ({agent_parts}) — inspect diffs in Bake-Off tab."` (truncated cleanly at 240 chars with `"..."`). Use `kind = "ok"` when `passed > 0 && passed === total`, `kind = "err"` when `passed === 0`, and `kind = "info"` on partial passes (`0 < passed < total`).
- `/api/clean`:
  - When numeric counters are present, format: `"Cleanup done: {removed_worktrees} worktrees, {removed_branches} branches, {pruned_logs} logs removed."` (`kind = "ok"`).
- Fallback for any unknown endpoint or non-object payload: `{ text: label + " completed.", kind: "ok" }`.
- Keep interactive DOM parity: banner retains `role="status"` / `aria-live="polite"`, `textContent`-only rendering, no `innerHTML`.

### 3.2 Post-Lock Turn Counter & Clean Stage Card Ticker (`queries.py`, `bakeoff.py`, `app.js`)

1. **`total_turns` Additive Projection (`src/rika/db.py`, `src/rika/queries.py`):**
   - Preserve exact existing semantics of `agent["turns"]` (current active session turns for adaptive resume tracking) and keep `read_room_summary()` and `read_hot_context()` keysets untouched (`12` keys) so CLI `rika status` and MCP `rika_status` / `rika_hot_context` remain 100% backward-compatible. *(Boundary note: `total_turns` is an additive UI cockpit projection on `collect_room_state()`, separate from Wave 7 swarm task tracking so Swarm does not pollute `events`.)*
   - Add `_sql_count_agent_total_turns(conn, room_id) -> dict[str, int]` on `_ReadQueryMixin.count_agent_total_turns(room_id="default")`, counting **strictly completed turns** in `events`:
     `SELECT author, COUNT(*) AS cnt FROM events WHERE room_id = ? AND author != 'rika' AND author != '' AND type = 'TURN_OK' GROUP BY author`
     *(Note: `_record_turn_outcome()` in `bakeoff.py:548-556` already logs `TURN_OK` for every successful bake-off turn, matching `orchestrator.py`'s `TURN_OK` on every successful council/critique/retry turn; counting `BAKEOFF_CHECK` would double-count passing bake-offs and count pre-turn `bootstrap_cmd` errors as turns.)*
   - Attach `agent["total_turns"] = max(agent["turns"], total_turns_by_agent.get(agent["name"], 0))` exclusively inside `collect_room_state()` alongside `is_running` and `active_command` (updating the agent keyset assertion in `tests/test_queries.py` accordingly).
   - **Frontend rendering (`src/rika/static/app.js`):**
     - Add one shared helper `resolveDisplayTurns(agent)` checking `agent && agent.total_turns !== undefined && agent.total_turns !== null ? Number(agent.total_turns) : Number((agent && agent.turns) || 0)` and call it from **both** `formatAgentMeta()` (Agent Roster) and `deriveStageModel()` (Cyber-Dojo Stage cards) so sparse mocks without `total_turns` keep passing unchanged (`turns: 1`) while live sessions show cumulative counts (`t:3` / `turns: 3`) across `rika lock` and `rika bakeoff`.

2. **Concise Bake-Off Check `detail` on `StreamEvent` (`src/rika/bakeoff.py`):**
   - Keep full multiline `check_summary` (command output tail) stored in SQLite (`worktrees.check_summary`, `events.summary_md`) and returned by `GET /api/state` -> **Bake-Off** tab / **Inspector**.
   - Keep `StreamEvent.text` carrying the redacted diagnostic text so stream logs retain full command diagnostics.
   - Update **all 4** failure/completion `_emit_lifecycle_event` sites in `_run_candidate()` (`src/rika/bakeoff.py:907-916, 975-984, 1020-1030, 1068-1077`) to pass concise single-line `detail` strings (`<= 120` chars) via a shared helper:
     - Line `907-916` (`bootstrap_cmd` failure): `f"Bootstrap failed (exit {bs_code})"` when `bs_code is not None` else `"Bootstrap failed"`.
     - Line `975-984` (authoring turn error/timeout/rate-limit): `f"Authoring failed ({turn_res.status})"`.
     - Line `1020-1030` (diff capture error): `"Diff capture failed"`.
     - Line `1068-1077` (`_run_verification_checks` completion): `"Checks passed (exit 0)"` when `status == "PASSED"`, else `f"Checks failed (exit {check_exit_code})"` when `check_exit_code is not None` else `"Checks failed"`.
   - Exact `(activity, sub_activity)` tuples emitted across `bakeoff.py` remain unchanged.

### 3.3 Fix `agy` `finished_reason == "print_timeout"` Handling (`adapters/base.py`, `adapters/agy.py`)

Live verification on `agy.exe 1.5.31` showed that `--input-format stream-json --output-format stream-json --print-timeout <N>s` returns:
```text
[STDERR] AGY_ERROR: {"short_error":"print timeout after ...","status":"DEADLINE_EXCEEDED",...,"reason":"print_timeout"}
[STDOUT] {"event":"result","result":{"conversation_id":"...","status":"SUCCESS","response":"","finished_reason":"print_timeout"}}
[EXIT] 0
```
Fixes:
1. **`ParsedTurnOutcome` (`src/rika/adapters/base.py`):** Add `timed_out: bool = False`.
2. **`CliAdapterBase.run_turn()` (`src/rika/adapters/base.py`):** Check `if run_out.timed_out or parsed.timed_out:` -> return `TurnResult(status="TIMEOUT", cli_session_id=parsed.cli_session_id, artifact_path=None, exit_code=None if run_out.timed_out else run_out.exit_code, stderr_snippet=_build_stderr_snippet(run_out.stderr, parsed.error_detail or f"Timed out after {timeout_sec}s", run_out.stdout, is_failure=True), cooldown_sec=None, duration_ms=run_out.duration_ms, reported_model=reported_model)` (preserving `exit_code=None` on OS kill required by existing tests, and keeping process `exit_code` + `cooldown_sec=None` when CLI self-timed out).
3. **`_AgyTurnParser` (`src/rika/adapters/agy.py`):**
   - Keep `AgyAdapter.build_turn_argv()` unchanged (`--print-timeout {timeout_sec}s`) so existing CLI argv contract tests remain green.
   - Track `self.finished_reason: str | None = None`. Define module regex `_PRINT_TIMEOUT_RE = re.compile(r'(?i)"reason"\s*:\s*"print_timeout"|print timeout after\b')`.
   - Inside `on_stdout_events()` when `ev == "result"`:
     - Read `fr = res.get("finished_reason")`; if `isinstance(fr, str) and fr.strip()`: store `self.finished_reason = fr.strip().lower()`.
     - Treat `is_print_timeout = (self.finished_reason == "print_timeout")`.
     - Treat `is_ok = False` whenever `is_print_timeout` is True, emitting `activity = "error"` and `detail = self.result_error or "agy print_timeout exceeded"` instead of `"done"`.
   - Inside `finalize(self, output: RunOutput)`:
     - Set `timed_out = (self.finished_reason == "print_timeout")`.
     - Secondary defensive fallback: if `(self.result_response is None or not self.result_response.strip()) and (self.result_status is None or self.result_status.upper() == "SUCCESS") and _PRINT_TIMEOUT_RE.search(output.stderr)`: set `timed_out = True` (also catches turns interrupted mid-delta where `result` was truncated).
     - Whenever `timed_out` is True: set `is_error = True` and ensure `error_detail` falls back to `"agy print_timeout exceeded"` if empty.

### 3.4 Expressive Phase-Aware Cyber-Dojo Stage & Atmospheric Effects (`src/rika/static/{app.js,styles.css}`)

Keep **all** Wave 6 DOM IDs (`43` preserved IDs + `14` Wave 6 studio IDs = `57` tested IDs total), strict CSP (`default-src 'self'`), zero `innerHTML`/`element.style.*`, and `.hidden { display: none; }` as the final `display:` rule in `styles.css`. Keep `.cyber-dojo-stage` (`5`-column grid with existing `26px` `.stage-conduit` tracks and `@media (max-width: 900px)` collapse) intact so Wave 6.1 adds zero throwaway grid churn ahead of Wave 7's Hybrid Split Cockpit.

1. **Stage Phase Marking, Connectors & Phase Banner (`app.js`, `styles.css`):**
   - Apply phase class cleanly on `#cyber-dojo-stage`: `cyber-dojo-stage phase-<phase_lower>` (`phase-init`, `phase-council`, `phase-critique`, `phase-locked`, `phase-bakeoff`).
   - Add a slim `div.stage-phase-banner` inside `.stage-card-shell` **strictly above `#cyber-dojo-stage`** (outside the 5-column grid!) displaying active choreography text across all 5 phases:
     - `INIT`: `"INIT: Domain ready — enter a task brief to launch Council"`
     - `COUNCIL`: `"COUNCIL: Independent drafting"`
     - `CRITIQUE`: `"CRITIQUE: Cross-examining peer deltas & highlighting risks"` *(pure CSS/SVG visual choreography — no client-side conflict parsing)*
     - `LOCKED`: `"LOCKED: Canonical decisions binding — ready for Bake-Off"`
     - `BAKEOFF`: `"BAKEOFF: Forging isolated worktrees & running verification"`
   - Enhance `.stage-conduit` SVG (`26px` width preserved) with an animated traveling energy dot (`circle.rika-anim.conduit-packet`) inside `.conduit-active` while keeping mobile collapse at `@media (max-width: 900px)`.

2. **Phase & Activity Visual Layers inside Each Mecha-Orb SVG (`buildMechaOrbSvg` in `app.js` + CSS `@keyframes` in `styles.css`):**
   Keep `viewBox="0 0 120 120"`, adjusting orb circle centers slightly downward (`cy="64"` with `r="42"` outer ring) so `y=4..24` provides generous headroom for rising atmospheric plumes without SVG clipping (strictly CSS `transform`/`opacity`, zero JS animation timers):
   - **Council Orbit & Scan (`phase-council` active `ANIMATED_WORK_STATES` / `is_running`):** Cyan orbital sweep + blueprint scan ring.
   - **Critique Churn & Issue/Loop Radar (`phase-critique` active `ANIMATED_WORK_STATES` / `is_running`):** Swirling translucent cyan/violet churn vapor arcs + counter-rotating critique reticle + subtle amber radar ripple (`orb-loop-radar`).
   - **Bake-Off Forge Glow & Rising Fumes (`phase-bakeoff` / `state-coding` / `state-testing` / `state-validating` when active):** Three staggered wavy vapor paths (`.rika-anim.orb-fume-1..3`) rising cleanly into upper headroom with ember/emerald forge aura + emerald verification pulse ring during `testing`/`validating`.
   - **Retry / Active Fault Smoke & Spark (`state-retrying` / `state-cooldown`, plus `state-error` while `is_running` or `room.status === "RUNNING"`, switching to calm static fault indicator once settled):** Curling muted slate/crimson smoke puffs (`.rika-anim.orb-smoke-1..3`) drifting upward + jagged micro-spark arc (`.rika-anim.orb-spark`) — subtle, crisp, strictly capped under `<= 2 Hz` cycle speed (no rapid flashing; zero continuous GPU burn on idle settled cards).
   - **WCAG 2.2.2 Motion Safety:** Wrap `@keyframes` / active `animation:` rules inside `@media (prefers-reduced-motion: no-preference)`, and **keep** `body.motion-paused .rika-anim { animation-play-state: paused !important; }` (matching `tests/test_ui_static.py:172` and ensuring `Pause Motion` freezes every multi-class animation cleanly mid-frame rather than resetting to `0%`). Insert all new CSS rules strictly **before** `.hidden { display: none; }`.

### 3.5 Live 3-Way Verification (`agy` + `codex` + `claude`) & `v0.4.0` Release Gate
- Once user signs into Claude Code (`claude auth login`), run a bounded live verification of `ClaudeAdapter` (auth check, Turn 1 + Turn 2 `-r` resume, `WORKTREE_WRITE`) and record verified output formats in `docs/designs/ADAPTER_NOTES.md`; run a 3-way (`agy` + `codex` + `claude`) live UI E2E session via `chrome-devtools-plugin` (`browser` subagent) + desktop & mobile responsive verification (`0` console/page/CSP errors). *(Fallback per `ROADMAP.md:53`: if the user chooses to defer `claude auth login`, `ClaudeAdapter` remains contract-tested and `v0.4.0` ships cleanly without blocking on live Claude auth.)*
- Run `uv lock --check --offline`, `uv build --offline --wheel`, CI-env `tests/test_cli.py`, full `uv run --offline pytest -v -W error`, `sonar`/MCP check, EGM drift check, bump version `0.3.0 -> 0.4.0` (`pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `docs/CHECKPOINTS.md`), refresh global `uv tool install`, tag `v0.4.0`, push `main` + tag, and publish.

---

## 4. Verification Criteria (Red-Green TDD)
- **Unit & Contract Tests:**
  - `tests/test_adapters.py`: `AgyAdapter` exiting `0` with `status="SUCCESS"` and `finished_reason="print_timeout"` (plus empty/partial-delta `stderr` `"print_timeout"` / `"print timeout after"` fallback regex) returns `TurnResult(status="TIMEOUT")` and emits `activity="error"` telemetry.
  - `tests/test_queries.py`: `read_room_summary()` and `read_hot_context()` preserve exact `12` agent keys; `collect_room_state()` includes `total_turns` counting strictly `type = 'TURN_OK'` (`0` double-count on bake-offs, `0` count on bootstrap errors) and remains monotonic after `rika lock` archives active sessions.
  - `tests/test_bakeoff.py`: All 4 `_emit_lifecycle_event` failure/completion sites emit concise single-line `StreamEvent.detail` check/error strings while retaining redacted diagnostics in `StreamEvent.text` and full `check_summary` in SQLite `worktrees`.
  - `tests/test_ui_static.py`: `formatActionFeedback()` handles full and sparse payloads cleanly (zero raw JSON dumps, strictly `"ok"|"err"|"info"` variants, `240`-char truncation); `formatAgentMeta()` and `deriveStageModel()` both use `resolveDisplayTurns()`; stage renders `phase-*` class, `.stage-phase-banner` across all 5 phases, atmospheric fume/smoke SVG nodes, `body.motion-paused .rika-anim` `!important` preservation, and CSP/DOM-safety/`.hidden`-last static guards remain 100% green.
