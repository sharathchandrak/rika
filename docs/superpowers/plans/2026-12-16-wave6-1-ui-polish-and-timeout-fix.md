# Wave 6.1 (`v0.4.0`) — Cyber-Dojo Polish, Stage Atmospheric Motion & `agy` Print-Timeout Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Wave 6.1 (`v0.4.0`) of Project Rika: fix silent `OK` on `agy` `finished_reason == "print_timeout"`, project monotonic cumulative `total_turns` post-`lock` and concise single-line bake-off lifecycle `detail` strings, replace raw JSON dumps in `#action-feedback` with human-readable summaries, and upgrade `#cyber-dojo-stage` with phase banners, traveling conduit packets, and phase/fault-aware Mecha-Orb atmospheric SVG/CSS motion.

**Architecture:** Keep SQLite schema, `read_room_summary()`, `read_hot_context()`, `rika mcp`, and `AgyAdapter.build_turn_argv()` 100% unchanged. Extend `ParsedTurnOutcome` with `timed_out: bool = False` so `_AgyTurnParser` maps `finished_reason == "print_timeout"` (and empty/`SUCCESS`/truncated-delta `stderr` print-timeout fallbacks) to `TurnResult(status="TIMEOUT")` and `activity="error"`. Add `_ReadQueryMixin.count_agent_total_turns()` counting strictly `events.type = 'TURN_OK'` and project `agent["total_turns"]` exclusively in `collect_room_state()`, add `_format_lifecycle_detail()` across all 4 failure/completion `_emit_lifecycle_event` sites in `bakeoff.py`, and update `src/rika/static/{index.html,styles.css,app.js}` with `formatActionFeedback()`, shared `resolveDisplayTurns()`, `div#stage-phase-banner.stage-phase-banner` above `#cyber-dojo-stage`, traveling `.conduit-packet`, and compositor-only (`transform`/`opacity`, `<= 2 Hz`) phase & fault SVG/CSS layers guarded by `@media (prefers-reduced-motion: no-preference)` and `body.motion-paused .rika-anim { animation-play-state: paused !important; }`.

**Tech Stack:** Python `>=3.14` (`uv --offline`), stdlib (`sqlite3`, `re`, `dataclasses`), `pydantic>=2.14.4`, `pytest>=9.2.0`, `httpx>=0.29.0`, Node `v24` (`vm` static JS tests), vanilla HTML5 / CSS3 / SVG / ES6 (`src/rika/static/`). Zero new dependencies, zero frontend build pipelines, zero Wave 7 Swarm tables/engine code.

**Spec:** [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](../specs/2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md), [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](../specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4), [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).

---

## Global Constraints

1. **Scope lock (`Wave 6.1 / v0.4.0` only):** Do NOT modify `docs/superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md`, do NOT add Wave 7 Swarm tables/queues/daemon engines, do NOT add Python dependencies or Node/Vite build pipelines, and do NOT initialize `.ai-context/`.
2. **Platform & shell safety:** Windows 11 (`PowerShell 5.1` — never use `&&` or `||`; use `;` and `$?`) and POSIX. Pass external temp dirs (`$env:TEMP\rika-pytest`, `$env:TEMP\rika-wheel`) to `pytest --basetemp` and `uv build --wheel --out-dir`. Retry ONLY failing `.git/index.lock` git write commands with `BypassSandbox: true`.
3. **Zero SQLite / MCP / `read_room_summary` / `read_hot_context` drift:** `.rika/state.sqlite` schema stays unchanged; `read_room_summary()` and `read_hot_context()` preserve exact `12` agent keys; `AgyAdapter.build_turn_argv()` stays unchanged.
4. **UI Security, CSP & Static Asset Contracts (`tests/test_ui_static.py`):** Preserve all `57` tested DOM IDs (`43` preserved + `14` Wave 6), strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`), zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval(`/etc., zero `element.style.*`/inline `style=`/`on*=`, single-class toggled `display:` rules, zero `#decisions-md-view` ID selector, and `.hidden { display: none; }` as the **final** `display:` declaration in `styles.css`. Keep `setAttribute("class", ...)` on all SVG elements in `app.js` (never assign `.className` on SVG nodes because `SVGElement.prototype.className` is a read-only `SVGAnimatedString` under `"use strict"`).
5. **Stage Grid & Motion Accessibility (WCAG 2.2.2 / 2.3.1):** Keep `.cyber-dojo-stage` 5-column grid with `26px` `.stage-conduit` tracks and `@media (max-width: 900px)` collapse. Keep `div#stage-phase-banner.stage-phase-banner` inside `.stage-card-shell` strictly **above** `#cyber-dojo-stage`. Use compositor-only animations (`transform`, `opacity`), strictly `<= 2 Hz` cycle speed (`duration >= 0.5s`), wrap all active `animation:` rules in `@media (prefers-reduced-motion: no-preference)`, keep `body.motion-paused .rika-anim { animation-play-state: paused !important; }`, and ensure settled `state-error` cards show a calm static fault indicator with zero continuous animation.
6. **Strict Red-Green TDD & Clean Verification:** Observe every new test fail before writing production code; run full `uv run --offline pytest -v -W error --basetemp $env:TEMP\rika-pytest` (`0` warnings, `0` skips) before claiming completion.

## Review Focus

1. **`agy` truncated mid-delta timeout vs non-empty `SUCCESS` false positive:** An `agy` turn interrupted after partial `text_delta` chunks (missing `result` event, `stderr` matching `_PRINT_TIMEOUT_RE`) must return `TIMEOUT`, while a complete `result` (`status="SUCCESS"`, non-empty `response`, no `finished_reason="print_timeout"`) whose `stderr` mentions `"print timeout after"` must stay `OK` -> pinned in Task 1 (`tests/test_adapters.py::test_agy_print_timeout_returns_timeout_and_error_telemetry`).
2. **Monotonic `total_turns` across `lock` + config drift without double-counting `BAKEOFF_CHECK` or errors:** `collect_room_state()` must retain cumulative `TURN_OK` counts after `rika lock` archives sessions and across `config.toml` drift, ignore `BAKEOFF_CHECK`/`TURN_ERROR`/system `'rika'` rows, never fall below active `agent["turns"]`, and keep `read_room_summary()` / `read_hot_context()` strictly at `12` agent keys -> pinned in Task 2 (`tests/test_queries.py::test_collect_room_state_projects_monotonic_total_turns_without_affecting_summary_or_hot`).
3. **All 4 `bakeoff.py` failure/completion sites emit concise `detail` while keeping full `text` and SQLite `check_summary`:** Multiline `bootstrap_cmd`, authoring error/timeout, diff capture error, and `lint_cmd`/`test_cmd` output must produce single-line `<= 120`-char `StreamEvent.detail` while leaving `StreamEvent.text`, `(activity, sub_activity)` tuples, and SQLite `worktrees.check_summary` intact -> pinned in Task 2 (`tests/test_bakeoff.py::test_bakeoff_lifecycle_events_emit_concise_detail_and_keep_full_diagnostics`).
4. **Sparse mocks, `<= 240`-char truncation, `"ok"|"err"|"info"` variants & XSS safety in `formatActionFeedback()`:** Sparse `{ status: "COMPLETED" }` / `{ status: "FAILED" }` / `{}` payloads, `0`-agent bake-offs, long multi-agent bake-offs (`> 240` chars -> truncated with `"..."`), non-object (`null`) and array (`[]`) responses, and HTML-like strings in agent names must never leak raw JSON, `"undefined"`, or `"warn"` classes (with the unknown-endpoint default fallback kept inside `formatActionFeedback()`) -> pinned in Task 3 (`tests/test_ui_static.py::test_app_js_action_feedback_formatting_and_cumulative_turns`).
5. **Phase transition class replacement, settled `state-error` stillness, SVG class-sync safety & `!important` motion pause:** In-place `renderStage()` updates across all 5 phases must swap `phase-*` cleanly on `#cyber-dojo-stage` and `#stage-phase-banner`; settled `state-error` (`is_running=false`, `room.status="IDLE"`) must drop `card-fault-active`; `app.js` must keep `setAttribute("class", ...)` on SVG nodes; and `body.motion-paused .rika-anim` must keep `animation-play-state: paused !important;` before `.hidden { display: none; }` -> pinned in Task 4 (`tests/test_ui_static.py::test_wave61_stage_phase_banner_and_motion_css_contracts` & `tests/test_ui_static.py::test_app_js_phase_aware_stage_banner_and_atmospheric_motion`).

---

## File Structure

| File | Responsibility in Wave 6.1 |
| :--- | :--- |
| `src/rika/adapters/base.py` | Add `timed_out: bool = False` on `ParsedTurnOutcome`; handle `run_out.timed_out or parsed.timed_out` in `CliAdapterBase.run_turn()` preserving `exit_code=None` on OS kill and CLI `exit_code` + `cooldown_sec=None` on CLI self-timeout. |
| `src/rika/adapters/agy.py` | Add `_PRINT_TIMEOUT_RE`, track `self.finished_reason` in `_AgyTurnParser`, emit `activity="error"` telemetry on `finished_reason == "print_timeout"`, and detect primary + empty/`SUCCESS`/truncated-delta `stderr` print-timeout in `finalize()`. Keep `build_turn_argv()` unchanged. |
| `src/rika/db.py` | Add `_sql_count_agent_total_turns(conn, room_id)` and `_ReadQueryMixin.count_agent_total_turns(room_id="default")` counting strictly `events.type = 'TURN_OK'` for non-system authors (`author != 'rika' AND author != ''`). |
| `src/rika/queries.py` | Attach `agent["total_turns"] = max(int(agent["turns"]), total_turns_by_agent.get(agent["name"], 0))` exclusively inside `collect_room_state()`. Keep `read_room_summary()` and `read_hot_context()` unchanged (`12` agent keys). |
| `src/rika/bakeoff.py` | Add `_format_lifecycle_detail()` and pass concise single-line `detail` strings at all 4 failure/completion `_emit_lifecycle_event` sites in `_run_candidate()` (`bootstrap`, `authoring`, `diff`, `checks`), preserving `StreamEvent.text`, `(activity, sub_activity)` tuples, and SQLite `worktrees.check_summary`. |
| `src/rika/static/index.html` | Insert `<div id="stage-phase-banner" class="stage-phase-banner phase-init">INIT: Domain ready — enter a task brief to launch Council</div>` inside `.stage-card-shell` strictly above `#cyber-dojo-stage`. Preserve all `57` tested DOM IDs and CSP compliance. |
| `src/rika/static/app.js` | Add `truncateFeedbackText()`, `formatActionFeedback()`, `resolveDisplayTurns()`, `PHASE_BANNER_COPY`, `normalizeStagePhase()`; wire `formatActionFeedback()` into `postAction()`, `resolveDisplayTurns()` into `formatAgentMeta()` and `deriveStageModel()`; add `workActive`/`faultActive` flags, `.conduit-packet`, updated `buildMechaOrbSvg()` (`cy="64"`, `r="42"`, Council/Critique/Forge/Fault SVG layers using `setAttribute("class", ...)`), and `phase-*` + `#stage-phase-banner` updates in `renderStage()`. |
| `src/rika/static/styles.css` | Add `.stage-phase-banner` + 5 phase color accents, `.conduit-packet`, Mecha-Orb phase/activity/atmospheric layers with `--rika-delay` custom property stagger and exact selector->keyframe bindings, compositor-only `<= 2 Hz` `@keyframes` inside `@media (prefers-reduced-motion: no-preference)`, calm static settled `.state-error` indicator, and `body.motion-paused .rika-anim { animation-play-state: paused !important; }` — all strictly before `.hidden { display: none; }`. |
| `tests/{test_adapters.py,test_queries.py,test_bakeoff.py,test_ui_static.py}` | Strict Red-Green TDD unit, contract, and Node VM tests (including syncing `setAttribute("class", ...)` / `removeAttribute("class")` in `_NODE_MAKE_ELEMENT_JS`) covering all Wave 6.1 deliverables and Review Focus items. |

---

### Task 1: Fix `agy` `finished_reason == "print_timeout"` Silent `OK`

**Files:**
- Modify: `src/rika/adapters/base.py:171-181,583-599`
- Modify: `src/rika/adapters/agy.py:47-51,126-135,238-309`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Consumes: existing `RunOutput`, `TurnResult`, `StreamEvent`, `_build_stderr_snippet`, `redact_secrets`, `AgyAdapter.build_turn_argv` (untouched).
- Produces:
  - `ParsedTurnOutcome.timed_out: bool = False` in `src/rika/adapters/base.py`
  - `CliAdapterBase.run_turn()` returning `TurnResult(status="TIMEOUT", exit_code=None if run_out.timed_out else run_out.exit_code, cooldown_sec=None, artifact_path=None, ...)` when `run_out.timed_out or parsed.timed_out`
  - `_PRINT_TIMEOUT_RE` and `_AgyTurnParser.finished_reason` handling in `src/rika/adapters/agy.py`

- [ ] **Step 1: Write failing tests in `tests/test_adapters.py`**

Append `test_agy_print_timeout_returns_timeout_and_error_telemetry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None` to `tests/test_adapters.py` verifying:
1. Fake `agy` exiting `0` with `init` (`conversation_id="c-pt1"`, `model="gemini-4-neon"`), `result` (`status="SUCCESS"`, `response=""`, `finished_reason="print_timeout"`), and `stderr` `AGY_ERROR: {"short_error":"print timeout after 30s","status":"DEADLINE_EXCEEDED","reason":"print_timeout"}`:
   - `res.status == "TIMEOUT"`, `res.exit_code == 0`, `res.artifact_path is None`, `res.cooldown_sec is None`, `res.cli_session_id == "c-pt1"`, `res.reported_model == "gemini-4-neon"`, `"print_timeout"` in `res.stderr_snippet`.
   - Emitted `result` `StreamEvent` has `activity == "error"` and `detail == "agy print_timeout exceeded"` (NOT `"done"`).
2. Mixed-case `finished_reason="PRINT_TIMEOUT"` with empty `stderr` and non-empty partial `response="partial"` still returns `TurnResult(status="TIMEOUT", exit_code=0, artifact_path=None, cooldown_sec=None)` and `stderr_snippet == "agy print_timeout exceeded"`.
3. Secondary defensive fallback:
   - Empty `result` (`status="SUCCESS"`, `response=""`, no `finished_reason`) + `stderr` `"AGY_ERROR: print timeout after 60s"` -> `TurnResult(status="TIMEOUT", exit_code=0, cooldown_sec=None)`.
   - Truncated mid-delta turn (emitted `step_update` `text_delta="partial"`, no `result` event, `exit_code=0`) + `stderr` `'AGY_ERROR: {"reason": "print_timeout"}'` -> `TurnResult(status="TIMEOUT", exit_code=0, artifact_path=None)`.
4. Non-false-positive guards:
   - Completed `result` (`status="SUCCESS"`, `response="Explained print timeout after 5s."`, no `finished_reason`) + `stderr` `"note: print timeout after 5s"` -> `TurnResult(status="OK")` (NOT `TIMEOUT`).
   - Explicit `result` (`status="ERROR"`, `error="rate limit"`) + `stderr` `"print timeout after"` -> `TurnResult(status="RATE_LIMITED")` (NOT overridden to `TIMEOUT`).
   - Existing OS timeout (`run_out.timed_out=True`) still yields `exit_code is None`, and `"jetski: no output produced"` still yields `status == "ERROR"`.
   - `AgyAdapter.build_turn_argv(["agy"], "READ_ONLY", tmp_path, tmp_path, None, 90)` still includes `["--print-timeout", "90s"]`.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --offline pytest tests/test_adapters.py::test_agy_print_timeout_returns_timeout_and_error_telemetry -v --basetemp $env:TEMP\rika-pytest`
Expected: FAIL (`res.status == "OK"` instead of `"TIMEOUT"` and `activity == "done"` instead of `"error"`).

- [ ] **Step 3: Implement `ParsedTurnOutcome.timed_out` and `_AgyTurnParser` `print_timeout` handling**

1. In `src/rika/adapters/base.py`:
   - Add `timed_out: bool = False` to `ParsedTurnOutcome` (lines 171-180).
   - Update `CliAdapterBase.run_turn()` (lines 583-599) to check `if run_out.timed_out or parsed.timed_out:` and set `exit_code=None if run_out.timed_out else run_out.exit_code` (keeping `artifact_path=None`, `cooldown_sec=None`, `reported_model=reported_model`, and `_build_stderr_snippet(run_out.stderr, parsed.error_detail or f"Timed out after {timeout_sec}s", run_out.stdout, is_failure=True)`).
2. In `src/rika/adapters/agy.py`:
   - Add `_PRINT_TIMEOUT_RE = re.compile(r'(?i)"reason"\s*:\s*"print_timeout"|print timeout after\b')` at module level.
   - Add `self.finished_reason: str | None = None` in `_AgyTurnParser.__init__()`.
   - In `_AgyTurnParser.on_stdout_events()` inside `if ev == "result":` -> `if isinstance(res, dict):`:
     - Extract `fr = res.get("finished_reason")`; if `isinstance(fr, str) and fr.strip(): self.finished_reason = fr.strip().lower()`.
     - Compute `is_print_timeout = self.finished_reason == "print_timeout"`.
     - Require `not is_print_timeout` for `is_ok`; when `is_print_timeout`, emit `res_act = "error"` and `res_detail = self.result_error or "agy print_timeout exceeded"`.
   - In `_AgyTurnParser.finalize(self, output: RunOutput) -> ParsedTurnOutcome`:
     - Set `timed_out = self.finished_reason == "print_timeout"`.
     - If `not timed_out and (self.result_response is None or not self.result_response.strip()) and (self.result_status is None or self.result_status.upper() == "SUCCESS") and _PRINT_TIMEOUT_RE.search(output.stderr) is not None`: set `timed_out = True`.
     - If `timed_out`: set `is_error = True` and `error_detail = error_detail or "agy print_timeout exceeded"`.
     - Else preserve the existing `if not response_text.strip() and "no output produced" in output.stderr.lower():` check.
     - Return `ParsedTurnOutcome(..., timed_out=timed_out)`.
   - Keep `AgyAdapter.build_turn_argv()` completely unchanged.

- [ ] **Step 4: Run adapter tests and verify PASS**

Run: `uv run --offline pytest tests/test_adapters.py -v -W error --basetemp $env:TEMP\rika-pytest`
Expected: PASS (all tests in `tests/test_adapters.py`, `0` warnings).

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/rika/adapters/base.py src/rika/adapters/agy.py tests/test_adapters.py
git commit -m "fix(adapters): treat agy print_timeout finished_reason as TIMEOUT"
```
*(Retry ONLY the git write command with `BypassSandbox: true` if `.git/index.lock` hits `Permission denied`.)*

---

### Task 2: Post-Lock `total_turns` Projection & Concise Bake-Off Lifecycle `detail`

**Files:**
- Modify: `src/rika/db.py:528-540,652-660`
- Modify: `src/rika/queries.py:593-616`
- Modify: `src/rika/bakeoff.py:887-1078`
- Test: `tests/test_queries.py:855-857` (update `collect_room_state` keyset + add new test), `tests/test_bakeoff.py`

**Interfaces:**
- Consumes: `events` SQLite table (`type = 'TURN_OK'`, `author`), `ReadOnlyDatabase.snapshot()`, `bakeoff._emit_lifecycle_event()`.
- Produces:
  - `db._sql_count_agent_total_turns(conn: sqlite3.Connection, room_id: str) -> dict[str, int]`
  - `_ReadQueryMixin.count_agent_total_turns(self, room_id: str = "default") -> dict[str, int]`
  - `collect_room_state(repo_root)["agents"][i]["total_turns"]: int` (additive UI cockpit key; `read_room_summary()` and `read_hot_context()` remain at exact `12` agent keys)
  - `bakeoff._format_lifecycle_detail(stage, *, status=None, exit_code=None) -> str` emitting single-line `<= 120`-char `StreamEvent.detail` across all 4 failure/completion sites in `_run_candidate()`

- [ ] **Step 1: Write failing tests in `tests/test_queries.py` and `tests/test_bakeoff.py`**

1. In `tests/test_queries.py`:
   - Update line 856 in `test_queries_project_none_reported_model_and_zero_turns_on_config_drift` to assert:
     `assert set(agent) == expected_agent_keys | {"is_running", "active_command", "total_turns"}`
     while keeping lines 852-854 (`read_room_summary` and `read_hot_context`) asserting exact `expected_agent_keys` (`12` keys).
   - Add `test_collect_room_state_projects_monotonic_total_turns_without_affecting_summary_or_hot(tmp_path: Path) -> None`:
     - Initialize room, record:
       - `agy`: 2 `TURN_OK` events (rounds 1 and 2) + 1 `TURN_OK` (bake-off) + 1 `BAKEOFF_CHECK` + 1 `TURN_ERROR`
       - `codex`: 1 `TURN_OK` + 1 `BAKEOFF_CHECK` + active session with `turn_count=2`, `model=""`, `effort=""` (verifies `max(agent["turns"], total_turns_count)` never drops below active `turns`)
       - `'rika'` system `TURN_OK` and `''` empty-author `TURN_OK` (must be excluded)
       - Archive active `agy` session (simulating `rika lock` archiving sessions so `agy["turns"] == 0`).
     - Assert `state.sqlite` `st_mtime_ns` is unchanged across reads.
     - Assert `read_room_summary(repo)` and `read_hot_context(repo)` agents do NOT contain `"total_turns"` (exact `12` keys).
     - Assert `collect_room_state(repo)` reports:
       - `agy["turns"] == 0` and `agy["total_turns"] == 3` (not 4 from `BAKEOFF_CHECK`, not 5 from `TURN_ERROR`).
       - `codex["turns"] == 2` and `codex["total_turns"] == 2` (`max(2, 1)`).
       - `claude["turns"] == 0` and `claude["total_turns"] == 0`.
     - Simulate config drift by updating `[agents.codex].model = "drifted-model"` in `.rika/config.toml` without touching SQLite; re-read `collect_room_state(repo)` and assert `codex["turns"] == 0` while `codex["total_turns"] == 1` (cumulative `TURN_OK` preserved across config drift) and `state.sqlite` `st_mtime_ns` stays unchanged.
2. In `tests/test_bakeoff.py`:
   - Add `test_bakeoff_lifecycle_events_emit_concise_detail_and_keep_full_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None` verifying all 4 `_emit_lifecycle_event` failure/completion sites in `_run_candidate()`:
     - **Site 1 (bootstrap failure with exit code `2` & multiline stderr):** final event has `(activity, sub_activity) == ("error", "bootstrap")`, `detail == "Bootstrap failed (exit 2)"`, `"\n" not in (ev.detail or "")`, full diagnostic present in `ev.text` and SQLite `worktrees.check_summary`. Also test `bs_code=None` (monkeypatch `_run_single_check_step` async stub returning `(False, None, "bootstrap_cmd timed out after 1s", 1000)`) producing `detail == "Bootstrap failed"`.
     - **Site 2 (authoring turn error/timeout with multiline stderr):** event has `(activity, sub_activity) == ("error", None)`, `detail == "Authoring failed (ERROR)"` (and `"Authoring failed (TIMEOUT)"` when fake `agy` emits `finished_reason="print_timeout"` or timeout), full diagnostic preserved in `ev.text` and `worktrees.check_summary`.
     - **Site 3 (diff capture failure with multiline error):** monkeypatch sync `bakeoff_mod._capture_git_diff_sync` (or an `async def` stub on `bakeoff_mod._capture_and_publish_diff`) returning `(False, "line1\nline2 diff error")`, assert event has `(activity, sub_activity) == ("error", "diff")`, `detail == "Diff capture failed"`, `"line2 diff error"` preserved in `ev.text` and `worktrees.check_summary`.
     - **Site 4 (verification checks pass & fail with multiline output):**
       - Passing `test_cmd` printing multiline test lines: final event has `(activity, sub_activity) == ("done", None)`, `detail == "Checks passed (exit 0)"`, full multiline summary preserved in `ev.text` and `worktrees.check_summary`.
       - Failing `test_cmd` exiting `4` with multiline failure trace: final event has `(activity, sub_activity) == ("error", None)`, `detail == "Checks failed (exit 4)"`, full multiline summary preserved in `ev.text` and `worktrees.check_summary`.
       - Failing check with `check_exit_code=None` (timeout via async `_run_verification_checks` stub returning `("FAILED", None, "test_cmd timed out\ndetail", 1000)`): `detail == "Checks failed"`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run --offline pytest tests/test_queries.py::test_collect_room_state_projects_monotonic_total_turns_without_affecting_summary_or_hot tests/test_bakeoff.py::test_bakeoff_lifecycle_events_emit_concise_detail_and_keep_full_diagnostics -v --basetemp $env:TEMP\rika-pytest`
Expected: FAIL (`KeyError: 'total_turns'` and multiline `check_summary` in `ev.detail`).

- [ ] **Step 3: Implement `count_agent_total_turns`, `collect_room_state` projection, and `bakeoff._format_lifecycle_detail`**

1. In `src/rika/db.py`:
   - Add `_sql_count_agent_total_turns(conn: sqlite3.Connection, room_id: str) -> dict[str, int]` executing:
     ```sql
     SELECT author, COUNT(*) AS cnt
     FROM events
     WHERE room_id = ?
       AND author != 'rika'
       AND author != ''
       AND type = 'TURN_OK'
     GROUP BY author
     ```
   - Add `count_agent_total_turns(self, room_id: str = "default") -> dict[str, int]` on `_ReadQueryMixin`.
2. In `src/rika/queries.py`:
   - Inside `collect_room_state()`'s `with ReadOnlyDatabase(db_path).snapshot() as ro_db:` block, call `total_turns_by_agent = ro_db.count_agent_total_turns()`.
   - Inside `for agent in summary["agents"]:`, attach:
     `agent["total_turns"] = max(int(agent["turns"]), int(total_turns_by_agent.get(agent["name"], 0)))`
   - Do NOT modify `read_room_summary()` or `read_hot_context()`.
3. In `src/rika/bakeoff.py`:
   - Add helper `_format_lifecycle_detail(stage: Literal["bootstrap", "authoring", "diff", "checks"], *, status: str | None = None, exit_code: int | None = None) -> str` returning exact spec strings:
     - `bootstrap`: `f"Bootstrap failed (exit {exit_code})"` if `exit_code is not None` else `"Bootstrap failed"`
     - `authoring`: `f"Authoring failed ({status or 'ERROR'})"`
     - `diff`: `"Diff capture failed"`
     - `checks`: `"Checks passed (exit 0)"` if `status == "PASSED"` else (`f"Checks failed (exit {exit_code})"` if `exit_code is not None` else `"Checks failed"`)
   - Update all 4 `_emit_lifecycle_event` call sites in `_run_candidate()` (lines 907-916, 975-984, 1021-1030, 1068-1077) to pass `detail=_format_lifecycle_detail(...)` while keeping `text`, `kind`, `activity`, `sub_activity`, `db.update_worktree_result`, and `db.log_event` untouched.

- [ ] **Step 4: Run query & bakeoff test suites and verify PASS**

Run: `uv run --offline pytest tests/test_queries.py tests/test_bakeoff.py -v -W error --basetemp $env:TEMP\rika-pytest`
Expected: PASS (`0` warnings).

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/rika/db.py src/rika/queries.py src/rika/bakeoff.py tests/test_queries.py tests/test_bakeoff.py
git commit -m "feat(queries,bakeoff): project cumulative total_turns and emit concise lifecycle details"
```

---

### Task 3: Human-Readable `#action-feedback` Banner & Shared `resolveDisplayTurns()`

**Files:**
- Modify: `src/rika/static/app.js:136-156,478-520,1600-1615,2509-2550`
- Test: `tests/test_ui_static.py`

**Interfaces:**
- Consumes: `collect_room_state()` `agent.total_turns` (optional, from Task 2), HTTP JSON responses from `/api/{council,critique,retry,lock,bakeoff,clean}`, existing `setFeedback(text, kind)` (`"ok" | "err" | "info"` only).
- Produces:
  - `truncateFeedbackText(text, maxLen)` (`maxLen = 240`, collapses newlines/tabs, appends `"..."` when exceeding `240` chars -> max length `240`)
  - `formatActionFeedback(endpoint, label, data) -> { text: string, kind: "ok" | "err" | "info" }`
  - `resolveDisplayTurns(agent) -> number` shared by `formatAgentMeta()` and `deriveStageModel()`

- [ ] **Step 1: Write failing Node VM test in `tests/test_ui_static.py`**

Add `test_app_js_action_feedback_formatting_and_cumulative_turns() -> None` using `_run_app_js_in_node(...)` verifying:
1. Submitting forms through `postAction()` updates `#action-feedback` via `textContent` with ZERO raw JSON (`"{"` / `"}"` absence, zero child nodes) and strictly `"feedback-ok" | "feedback-err" | "feedback-info"` classes (never `"feedback-warn"`):
   - `/api/council` full payload `{ round_no: 1, attempt_no: 1, status: "COMPLETED", succeeded_agents: ["agy", "codex"], failed_agents: [], skipped_agents: [] }` -> `"Council R1: COMPLETED — 2 ok."` (`feedback-ok`).
   - `/api/critique` partial retry payload `{ round_no: 2, attempt_no: 2, status: "PARTIAL_OK", succeeded_agents: ["agy"], failed_agents: ["codex"], skipped_agents: ["claude"] }` -> `"Critique R2 (attempt 2): PARTIAL_OK — 1 ok, 1 failed, 1 skipped."` (`feedback-info`).
   - `/api/retry` failed payload `{ round_no: 2, attempt_no: 3, status: "QUORUM_NOT_MET", succeeded_agents: [], failed_agents: ["codex"], skipped_agents: [] }` -> `"Retry R2 (attempt 3): QUORUM_NOT_MET — 0 ok, 1 failed."` (`feedback-err`).
   - `/api/council` sparse mocks (`round_no == null`):
     - `{ status: "COMPLETED" }` -> `"Council completed: COMPLETED."` (`feedback-ok`)
     - `{ status: "FAILED" }` -> `"Council completed: FAILED."` (`feedback-err`)
     - `{}` (no `status`) -> `"Council completed."` (`feedback-ok`)
   - `/api/lock` `{ decision_id: 3, decisions_rev: 2, phase: "LOCKED" }` -> `"Locked Decision D-3 (Rev 2, phase LOCKED)."` (`feedback-ok`); sparse `{}` -> `"Lock Decision completed."` (`feedback-ok`).
   - `/api/bakeoff` (note `app.js:2878` passes `label = "Bakeoff"`, so object responses hardcode `"Bake-Off ..."`, while non-object/array fallbacks return `"Bakeoff completed."`):
     - `{ results: [] }` -> `"Bake-Off completed (0 agents ran)."` (`feedback-info`).
     - all passed (`agy PASSED, codex PASSED`) -> `"Bake-Off 2/2 passed (agy PASSED, codex PASSED) — inspect diffs in Bake-Off tab."` (`feedback-ok`).
     - partial pass (`agy PASSED, codex FAILED`) -> `"Bake-Off 1/2 passed (agy PASSED, codex FAILED) — inspect diffs in Bake-Off tab."` (`feedback-info`).
     - zero passed (`agy FAILED, codex ERROR`) -> `"Bake-Off 0/2 passed (agy FAILED, codex ERROR) — inspect diffs in Bake-Off tab."` (`feedback-err`).
     - 15 long agent names (> 240 chars total) -> `textContent.length === 240` and ends with `"..."` (no JSON, no overflow).
     - XSS-like agent name `<img src=x onerror=alert(1)>` rendered literally via `textContent` with zero child nodes inside `#action-feedback`.
     - Array payload `[]` -> `"Bakeoff completed."` (`feedback-ok`).
   - `/api/clean` `{ removed_worktrees: 2, removed_branches: 2, pruned_logs: 4 }` -> `"Cleanup done: 2 worktrees, 2 branches, 4 logs removed."` (`feedback-ok`); sparse `{}` -> `"Clean completed."` (`feedback-ok`); non-object `null` -> `"Clean completed."` (`feedback-ok`).
2. Post-`lock` cumulative turns (`resolveDisplayTurns()`):
   - Snapshot with `agy: { turns: 0, total_turns: 3 }` and `codex: { turns: 1 }` (sparse mock without `total_turns`):
     - Agent Roster (`#agent-list`) shows `turns: 3` for `agy` and `turns: 1` for `codex`.
     - Cyber-Dojo Stage (`#cyber-dojo-stage`) `.stage-model-meta` shows `t:3` for `agy` and `t:1` for `codex`.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --offline pytest tests/test_ui_static.py::test_app_js_action_feedback_formatting_and_cumulative_turns -v --basetemp $env:TEMP\rika-pytest`
Expected: FAIL (`#action-feedback` contains raw JSON `"Council completed: {..."` and `agy` shows `turns: 0` / `t:0`).

- [ ] **Step 3: Implement `truncateFeedbackText`, `formatActionFeedback`, and `resolveDisplayTurns` in `src/rika/static/app.js`**

1. Add `truncateFeedbackText(text, maxLen)` (default `maxLen = 240`): replaces `/[\r\n\t]+/g` with `" "`, trims, and if `str.length > limit` returns `str.slice(0, limit - 3) + "..."`.
2. Add `formatActionFeedback(endpoint, label, data)` with exact branch rules:
   - `safeLabel = label ? String(label).trim() : "Action"`.
   - Non-object guard: if `!data || typeof data !== "object" || Array.isArray(data)` return `{ text: truncateFeedbackText(safeLabel + " completed."), kind: "ok" }`.
   - Helper `roundKind(statusStr)`: `"COMPLETED"` -> `"ok"`, `"FAILED"` or `"QUORUM_NOT_MET"` -> `"err"`, else `"info"`.
   - `/api/council`, `/api/critique`, `/api/retry`:
     - If `data.round_no === undefined || data.round_no === null`:
       - If `data.status !== undefined && data.status !== null && String(data.status).trim()`: `st = String(data.status).trim()`, return `{ text: truncateFeedbackText(safeLabel + " completed: " + st + "."), kind: roundKind(st) }`.
       - Else return `{ text: truncateFeedbackText(safeLabel + " completed."), kind: "ok" }`.
     - Otherwise:
       - `attemptNo = Number(data.attempt_no || 1)`; `attemptSuffix = attemptNo > 1 ? " (attempt " + String(attemptNo) + ")" : ""`.
       - `status = data.status !== undefined && data.status !== null && String(data.status).trim() ? String(data.status).trim() : "UNKNOWN"`.
       - `okCount = Array.isArray(data.succeeded_agents) ? data.succeeded_agents.length : 0`, `failCount = Array.isArray(data.failed_agents) ? data.failed_agents.length : 0`, `skipCount = Array.isArray(data.skipped_agents) ? data.skipped_agents.length : 0`.
       - `parts = [String(okCount) + " ok"]`; push `String(failCount) + " failed"` if `failCount > 0`; push `String(skipCount) + " skipped"` if `skipCount > 0`.
       - Return `{ text: truncateFeedbackText(safeLabel + " R" + String(data.round_no) + attemptSuffix + ": " + status + " \u2014 " + parts.join(", ") + "."), kind: roundKind(status) }`.
   - `/api/lock`:
     - If `data.decision_id !== undefined && data.decision_id !== null`:
       - `rev = data.decisions_rev !== undefined && data.decisions_rev !== null ? String(data.decisions_rev) : "?"`.
       - `phase = data.phase !== undefined && data.phase !== null && String(data.phase).trim() ? String(data.phase).trim() : "?"`.
       - Return `{ text: truncateFeedbackText("Locked Decision D-" + String(data.decision_id) + " (Rev " + rev + ", phase " + phase + ")."), kind: "ok" }`.
     - Else fallback `{ text: truncateFeedbackText(safeLabel + " completed."), kind: "ok" }`.
   - `/api/bakeoff`:
     - `results = Array.isArray(data.results) ? data.results : []`.
     - If `results.length === 0`: return `{ text: "Bake-Off completed (0 agents ran).", kind: "info" }`.
     - Count `passed` (`r && r.status === "PASSED"`) out of `total = results.length`; build `agentParts` (`String((r && r.agent_name) || "agent") + " " + String((r && r.status) || "UNKNOWN")`).
     - `kind = passed > 0 && passed === total ? "ok" : (passed === 0 ? "err" : "info")`.
     - Return `{ text: truncateFeedbackText("Bake-Off " + String(passed) + "/" + String(total) + " passed (" + agentParts.join(", ") + ") \u2014 inspect diffs in Bake-Off tab."), kind: kind }`.
   - `/api/clean`:
     - If `typeof data.removed_worktrees === "number" && Number.isFinite(data.removed_worktrees) && typeof data.removed_branches === "number" && Number.isFinite(data.removed_branches) && typeof data.pruned_logs === "number" && Number.isFinite(data.pruned_logs)`:
       - Return `{ text: truncateFeedbackText("Cleanup done: " + String(data.removed_worktrees) + " worktrees, " + String(data.removed_branches) + " branches, " + String(data.pruned_logs) + " logs removed."), kind: "ok" }`.
     - Else fallback `{ text: truncateFeedbackText(safeLabel + " completed."), kind: "ok" }`.
   - Default (unknown endpoint): `{ text: truncateFeedbackText(safeLabel + " completed."), kind: "ok" }`.
3. In `postAction()` (line 2541): replace `setFeedback(label + " completed: " + JSON.stringify(data), "ok");` with:
   ```js
   const feedback = formatActionFeedback(endpoint, label, data);
   setFeedback(feedback.text, feedback.kind);
   ```
4. Add `resolveDisplayTurns(agent)`:
   - Return `Number(agent.total_turns)` when `agent && agent.total_turns !== undefined && agent.total_turns !== null && !Number.isNaN(Number(agent.total_turns))`, else `Number((agent && agent.turns) || 0)` (clamped to `0` on `NaN`).
5. Call `resolveDisplayTurns(agent)` in BOTH `formatAgentMeta()` (line 507) and `deriveStageModel()` (line 1611).

- [ ] **Step 4: Run UI static tests and verify PASS**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error --basetemp $env:TEMP\rika-pytest`
Expected: PASS (all existing + new tests in `tests/test_ui_static.py`, `0` warnings).

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat(ui): format human-readable action feedback and show cumulative turns"
```

---

### Task 4: Expressive Phase-Aware Cyber-Dojo Stage & Atmospheric Motion

**Files:**
- Modify: `src/rika/static/index.html:201-210`
- Modify: `src/rika/static/app.js:1-25,1574-1918`
- Modify: `src/rika/static/styles.css:630-937,1094-1244`
- Test: `tests/test_ui_static.py:287-303` (`_NODE_MAKE_ELEMENT_JS` `class` attribute sync) + new tests

**Interfaces:**
- Consumes: `snapshot.room.phase`, `snapshot.room.status`, `agent.is_running`, `ANIMATED_WORK_STATES`, `resolveStageActivity()`, `resolveDisplayTurns()`.
- Produces:
  - `div#stage-phase-banner.stage-phase-banner` strictly above `#cyber-dojo-stage` inside `.stage-card-shell`
  - `PHASE_BANNER_COPY` and prototype-safe `normalizeStagePhase(rawPhase)` in `src/rika/static/app.js`
  - `#cyber-dojo-stage` classes `cyber-dojo-stage phase-<phase_lower>` (`phase-init`, `phase-council`, `phase-critique`, `phase-locked`, `phase-bakeoff`)
  - `.cyber-card` classes `cyber-card state-<activity>` + conditional `card-active` (when `ANIMATED_WORK_STATES[activity]`) + conditional `card-fault-active` (when `retrying`, `cooldown`, or `error` while `active || roomRunning`)
  - Traveling `circle.rika-anim.conduit-packet` inside `.stage-conduit-svg`
  - Enhanced `buildMechaOrbSvg()` (`viewBox="0 0 120 120"`, `cy="64"`, `r="42"` outer ring, using `setAttribute("class", ...)` on all SVG nodes) with `.orb-scan-ring`, `.orb-churn-arcs` (containing `.orb-churn-arc.orb-churn-cyan` & `.orb-churn-arc.orb-churn-violet`), `.orb-critique-reticle`, `.orb-loop-radar`, `.orb-forge-aura`, `.orb-verify-ring`, `.orb-fume-1..3`, `.orb-smoke-1..3`, `.orb-spark`
  - Compositor-only `<= 2 Hz` animations inside `@media (prefers-reduced-motion: no-preference)` and `body.motion-paused .rika-anim { animation-play-state: paused !important; }` strictly before `.hidden { display: none; }`

- [ ] **Step 1: Update `_NODE_MAKE_ELEMENT_JS` `class` sync & write failing static + Node VM tests in `tests/test_ui_static.py`**

1. In `_NODE_MAKE_ELEMENT_JS` (`tests/test_ui_static.py:287-303`):
   - In `setAttribute(name, value)`: add `if (name === "class") this.className = strVal;` so SVG elements styled via `setAttribute("class", ...)` sync to `classList`/`className` cleanly (preserving browser-safe `setAttribute("class", ...)` in `app.js`).
   - In `removeAttribute(name)`: add `if (name === "class") this.className = "";`.
2. Add `test_wave61_stage_phase_banner_and_motion_css_contracts() -> None` asserting:
   - In `index.html`: `id="stage-phase-banner"` appears inside `class="card stage-card-shell"` strictly BEFORE `id="cyber-dojo-stage"`, and NOT inside `#cyber-dojo-stage`.
   - In `styles.css`:
     - `.stage-phase-banner`, `.conduit-packet`, `.orb-scan-ring`, `.orb-churn-arcs`, `.orb-critique-reticle`, `.orb-loop-radar`, `.orb-forge-aura`, `.orb-verify-ring`, `.orb-fume-1`, `.orb-fume-2`, `.orb-fume-3`, `.orb-smoke-1`, `.orb-smoke-2`, `.orb-smoke-3`, `.orb-spark` all exist strictly BEFORE `.hidden { display: none; }`.
     - `--rika-delay` custom property declarations exist on `.orb-fume-1..3` / `.orb-smoke-1..3` and `var(--rika-delay, 0s)` is used in `animation:` shorthands.
     - `body.motion-paused .rika-anim` block contains `animation-play-state: paused !important;`.
     - `.cyber-dojo-stage` preserves `26px` conduit columns and `@media (max-width: 900px)` collapse.
     - Every `@keyframes` block animates strictly `transform` and/or `opacity` (compositor-only).
     - All `(?<![a-z-])animation\s*:` declarations appear inside `@media (prefers-reduced-motion: no-preference)`, and parsing both `s` and `ms` (`ms / 1000.0`) on the first time token verifies `duration_sec >= 0.5` (`<= 2 Hz`).
     - `.orb-churn-cyan` and `.orb-churn-violet` do NOT declare `opacity: 0` (preventing invisible child paths).
3. Add `test_app_js_phase_aware_stage_banner_and_atmospheric_motion() -> None` using `_run_app_js_in_node(...)` asserting:
   - Across all 5 phases (`INIT`, `COUNCIL`, `CRITIQUE`, `LOCKED`, `BAKEOFF`, both initial render and in-place reconcile):
     - `#cyber-dojo-stage` has exact `cyber-dojo-stage phase-<phase_lower>` (previous `phase-*` class removed).
     - `#stage-phase-banner` has `stage-phase-banner phase-<phase_lower>` and exact spec choreography copy:
       - `INIT`: `"INIT: Domain ready — enter a task brief to launch Council"`
       - `COUNCIL`: `"COUNCIL: Independent drafting"`
       - `CRITIQUE`: `"CRITIQUE: Cross-examining peer deltas & highlighting risks"`
       - `LOCKED`: `"LOCKED: Canonical decisions binding — ready for Bake-Off"`
       - `BAKEOFF`: `"BAKEOFF: Forging isolated worktrees & running verification"`
     - Unknown phase (e.g., `"UNKNOWN"`) and prototype key (`"toString"`) safely fall back to `phase-init` and `INIT` banner copy.
   - Stage conduits contain `circle.rika-anim.conduit-packet`.
   - Each Mecha-Orb SVG keeps `viewBox="0 0 120 120"`, `.orb-outer-ring` has `cy="64"` and `r="42"`, and contains `.orb-scan-ring`, `.orb-churn-arcs` (with `.orb-churn-cyan` and `.orb-churn-violet` children), `.orb-critique-reticle`, `.orb-loop-radar`, `.orb-forge-aura`, `.orb-verify-ring`, `.orb-fume-1`, `.orb-fume-2`, `.orb-fume-3`, `.orb-smoke-1`, `.orb-smoke-2`, `.orb-smoke-3`, `.orb-spark` (every animated SVG node carries `rika-anim`).
   - Active vs settled card classes:
     - Active `coding` (`is_running: true`) -> `state-coding`, `card-active`, NOT `card-fault-active`.
     - Active `error` while `room.status === "RUNNING"` (or `is_running: true`) -> `state-error`, `card-fault-active`, NOT `card-active`.
     - Settled `error` (`is_running: false`, `room.status === "IDLE"`) -> `state-error`, NOT `card-fault-active`, NOT `card-active`.
     - `retrying` -> `state-retrying`, `card-active`, `card-fault-active`.
     - `cooldown` -> `state-cooldown`, `card-fault-active`, NOT `card-active`.
     - Settled `done` in `BAKEOFF` -> `state-done`, NOT `card-active`, NOT `card-fault-active`.

- [ ] **Step 2: Run new UI static tests to verify they fail**

Run: `uv run --offline pytest tests/test_ui_static.py::test_wave61_stage_phase_banner_and_motion_css_contracts tests/test_ui_static.py::test_app_js_phase_aware_stage_banner_and_atmospheric_motion -v --basetemp $env:TEMP\rika-pytest`
Expected: FAIL (missing `#stage-phase-banner`, `phase-*` classes, SVG atmospheric layers, and `!important` pause rule).

- [ ] **Step 3: Implement HTML banner, SVG/JS stage choreography, and CSS atmospheric motion**

1. In `src/rika/static/index.html` (lines 201-210):
   - Insert `<div id="stage-phase-banner" class="stage-phase-banner phase-init">INIT: Domain ready — enter a task brief to launch Council</div>` inside `<section class="card stage-card-shell">` directly after `.card-header-row` and strictly before `<section id="cyber-dojo-stage">`.
2. In `src/rika/static/app.js`:
   - Define `PHASE_BANNER_COPY` (all 5 exact strings) and `normalizeStagePhase(rawPhase)` checking `Object.prototype.hasOwnProperty.call(PHASE_BANNER_COPY, upper)` (returning `"INIT"` fallback otherwise).
   - In `deriveStageModel()`: compute `roomRunning = String(room.status || "").toUpperCase() === "RUNNING"`, `workActive = Boolean(ANIMATED_WORK_STATES[resolved.activity])`, and `faultActive = resolved.activity === "retrying" || resolved.activity === "cooldown" || (resolved.activity === "error" && (active || roomRunning))` on each card object.
   - Keep `setAttribute("class", ...)` on ALL SVG elements (never assign `.className` on SVG nodes!).
   - In `buildConduitNode()`: append `circle` with `setAttribute("class", "rika-anim conduit-packet")`, `cx="6"`, `cy="12"`, `r="2.5"`.
   - In `buildMechaOrbSvg()`: keep `viewBox="0 0 120 120"`, shift orb circle centers to `cy="64"` (`outerCircle` `r="42"`, `orbitArc` `r="36"`, `satDot` `cy="28"` `r="3.5"`, `innerRing` `r="26"`, `coreGlow` `r="16"`, `coreNode` `r="6"`), and add:
     - Council scan ring: `circle` (`class="rika-anim orb-scan-ring"`, `cx="60"`, `cy="64"`, `r="46"`).
     - Critique layer (`g` `class="orb-layer-critique"`): `g` (`class="rika-anim orb-churn-arcs"`) containing 2 curved paths (`class="orb-churn-arc orb-churn-cyan"` and `class="orb-churn-arc orb-churn-violet"`), `circle` (`class="rika-anim orb-critique-reticle"`, `cx="60"`, `cy="64"`, `r="32"`), `circle` (`class="rika-anim orb-loop-radar"`, `cx="60"`, `cy="64"`, `r="34"`).
     - Forge layer (`g` `class="orb-layer-forge"`): `circle` (`class="rika-anim orb-forge-aura"`, `cx="60"`, `cy="64"`, `r="40"`), `circle` (`class="rika-anim orb-verify-ring"`, `cx="60"`, `cy="64"`, `r="45"`), and 3 rising wavy vapor paths (`class="rika-anim orb-fume orb-fume-1"`, `orb-fume-2`, `orb-fume-3`) positioned in upper headroom (`y=4..32`).
     - Fault layer (`g` `class="orb-layer-fault"`): 3 curling smoke paths (`class="rika-anim orb-smoke orb-smoke-1"`, `orb-smoke-2`, `orb-smoke-3`) in upper headroom (`y=7..30`) + jagged micro-spark path (`class="rika-anim orb-spark"`).
   - In `buildStageCard()` and `updateStageCard()`: set `article.className = "cyber-card state-" + card.activity + (card.workActive ? " card-active" : "") + (card.faultActive ? " card-fault-active" : "")`.
   - In `renderStage()` (executed at the top before the early reconcile return, so both initial render and in-place reconcile update it): compute `phase = normalizeStagePhase(model.brief.phase)` and `phaseClass = "phase-" + phase.toLowerCase()`, set `stageEl.className = "cyber-dojo-stage " + phaseClass`, and update `byId("stage-phase-banner")` (`className = "stage-phase-banner " + phaseClass`, `textContent = PHASE_BANNER_COPY[phase]`).
3. In `src/rika/static/styles.css` (strictly before `.hidden { display: none; }`):
   - Style `.stage-phase-banner` (slim bar with left accent border, monospace/sans readable `>= 12px`) and phase variants `.stage-phase-banner.phase-init`, `.phase-council`, `.phase-critique`, `.phase-locked`, `.phase-bakeoff`.
   - Keep `.cyber-dojo-stage` 5-column grid (`26px` conduits) and `@media (max-width: 900px)` collapse intact.
   - Base inactive `opacity: 0` ONLY on top-level/standalone animated layers: `.conduit-packet`, `.orb-scan-ring`, `.orb-churn-arcs`, `.orb-critique-reticle`, `.orb-loop-radar`, `.orb-forge-aura`, `.orb-verify-ring`, `.orb-fume`, `.orb-smoke`, `.orb-spark`. Style `.orb-churn-cyan` (`stroke: var(--cyan)`) and `.orb-churn-violet` (`stroke: var(--violet)`) without `opacity: 0`.
   - Reduced-motion static visual states on active/fault cards (outside `@media`):
     - `.conduit-active .conduit-packet { opacity: 0.9; }`
     - `.phase-council .cyber-card.card-active:not(.state-retrying) .orb-scan-ring { opacity: 0.45; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-churn-arcs { opacity: 0.55; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-critique-reticle { opacity: 0.65; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-loop-radar { opacity: 0.45; }`
     - `.phase-bakeoff .cyber-card.card-active:not(.state-retrying) .orb-forge-aura`, `.cyber-card.state-coding.card-active .orb-forge-aura`, `.cyber-card.state-testing.card-active .orb-forge-aura`, `.cyber-card.state-validating.card-active .orb-forge-aura` -> `{ opacity: 0.45; }`
     - `.cyber-card.state-testing.card-active .orb-verify-ring`, `.cyber-card.state-validating.card-active .orb-verify-ring` -> `{ opacity: 0.6; }`
     - `.cyber-card.card-fault-active .orb-spark { opacity: 0.8; }`
     - Settled calm fault indicator: `.cyber-card.state-error:not(.card-fault-active) .orb-outer-ring { stroke: var(--err); opacity: 0.75; }` (zero animations).
   - Stagger delay custom properties:
     - `.orb-fume-1 { --rika-delay: 0s; }`, `.orb-fume-2 { --rika-delay: 0.9s; }`, `.orb-fume-3 { --rika-delay: 1.8s; }`
     - `.orb-smoke-1 { --rika-delay: 0s; }`, `.orb-smoke-2 { --rika-delay: 1.0s; }`, `.orb-smoke-3 { --rika-delay: 2.0s; }`
   - Compositor-only (`transform`, `opacity`) `@keyframes`: `rika-conduit-packet`, `rika-scan-sweep`, `rika-churn-spin`, `rika-radar-ripple`, `rika-fume-rise`, `rika-forge-glow`, `rika-smoke-curl`, `rika-spark-flicker`.
   - Exact selector -> keyframe/duration bindings inside `@media (prefers-reduced-motion: no-preference)`:
     - `.conduit-active .conduit-packet { animation: rika-conduit-packet 1.4s ease-in-out infinite; }`
     - `.phase-council .cyber-card.card-active:not(.state-retrying) .orb-scan-ring { animation: rika-scan-sweep 3.8s linear infinite; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-churn-arcs { animation: rika-churn-spin 4.2s linear infinite; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-critique-reticle { animation: rika-ring-spin 3.4s linear infinite reverse; }`
     - `.phase-critique .cyber-card.card-active:not(.state-retrying) .orb-loop-radar { animation: rika-radar-ripple 2.6s ease-out infinite; }`
     - Forge glow & fumes on `.phase-bakeoff .cyber-card.card-active:not(.state-retrying)`, `.cyber-card.state-coding.card-active`, `.cyber-card.state-testing.card-active`, `.cyber-card.state-validating.card-active`:
       - `... .orb-forge-aura { animation: rika-forge-glow 2.4s ease-in-out infinite; }`
       - `... .orb-fume { animation: rika-fume-rise 2.8s ease-in-out var(--rika-delay, 0s) infinite; }`
     - `.cyber-card.state-testing.card-active .orb-verify-ring`, `.cyber-card.state-validating.card-active .orb-verify-ring` -> `{ animation: rika-radar-ripple 2.2s ease-out infinite; }`
     - Active fault/retry smoke & spark on `.cyber-card.card-fault-active`:
       - `.cyber-card.card-fault-active .orb-smoke { animation: rika-smoke-curl 3.2s ease-in-out var(--rika-delay, 0s) infinite; }`
       - `.cyber-card.card-fault-active .orb-spark { animation: rika-spark-flicker 1.2s ease-in-out infinite; }` (`0.83 Hz <= 2 Hz`).
   - Update `body.motion-paused .rika-anim { animation-play-state: paused !important; }`.
   - Keep `.hidden { display: none; }` as the final `display:` rule in `styles.css`.

- [ ] **Step 4: Run full UI static suite and verify PASS**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error --basetemp $env:TEMP\rika-pytest`
Expected: PASS (`0` warnings, `0` skips).

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/rika/static/index.html src/rika/static/styles.css src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat(ui): add phase-aware cyber-dojo stage banner and atmospheric orb motion"
```

---

## Final Verification, Live 3-Way E2E, Gates & `v0.4.0` Release Checklist

*(Executed sequentially after Tasks 1–4 pass per-task SDD reviews.)*

1. **Whole-Branch Review:** Run `superpowers:requesting-code-review` (`pro` model) on `1979b6e..HEAD`, apply any Critical/Important fixes in a consolidated fix commit, and run scoped re-review.
2. **Offline Packaging & CI-Env Suite:**
   - `uv lock --check --offline` -> exit `0`
   - `uv build --wheel --offline --out-dir $env:TEMP\rika-wheel` -> inspect zip entries verifying `rika/static/{index.html,styles.css,app.js}`
   - `$env:FORCE_COLOR='1'; $env:GITHUB_ACTIONS='true'; uv run --offline pytest tests/test_cli.py -v -W error --basetemp $env:TEMP\rika-pytest-ci; Remove-Item Env:FORCE_COLOR, Env:GITHUB_ACTIONS -ErrorAction SilentlyContinue` -> `17/17` pass
   - `uv run --offline pytest -v -W error --basetemp $env:TEMP\rika-pytest` -> `100%` pass, `0` warnings, `0` skips
3. **Live Verification & Chrome DevTools E2E (`$env:TEMP\rika-wave61-smoke`):**
   - Check `claude auth status`:
     - If `loggedIn: true`, run bounded live `ClaudeAdapter` verification (auth check, Turn 1 + Turn 2 `-r` resume, `WORKTREE_WRITE`) and record verified output details in `docs/designs/ADAPTER_NOTES.md`, then run live 3-way (`agy` + `codex` + `claude`) CLI + UI E2E.
     - If still `loggedIn: false`, pause once to let user finish `claude auth login` (per user instruction A1) or confirm `ROADMAP.md:53` fallback.
   - Run live CLI flow (`init` -> `doctor` -> `council` -> `critique` -> `lock` -> `bakeoff` -> `status`) in disposable `$env:TEMP\rika-wave61-smoke`, then start `rika ui --port 0` (`BypassSandbox: true`, `IsDaemon: true`) and delegate E2E to `browser` subagent at desktop (`1280x800`) and mobile (`390x844`) verifying clean `#action-feedback` banners, post-`lock` cumulative `total_turns`, `#stage-phase-banner` + `phase-*` classes + atmospheric SVG layers + `Pause Motion` mid-frame freeze, concise bake-off ticker + Inspector details, and `0` console/page/CSP errors.
   - Stop `rika ui` daemon and remove `$env:TEMP\rika-wave61-smoke` + all temporary worktrees/staging dirs (`rika clean --all` before delete).
4. **Exit Gates & Release (`v0.4.0`):**
   - Run `/egm:egm-drift-report` (`docs/designs/2026-12-16_WAVE6_1_DRIFT_REPORT.md`: `0` Blockers, `0` Majors).
   - Run SonarQube check via `sonarqube` MCP (`search_my_sonarqube_projects` fallback per `AGENTS.md`).
   - Bump version `0.3.0 -> 0.4.0` in `pyproject.toml`, `src/rika/__init__.py`, refresh `uv.lock` (`uv lock --offline`), update `docs/CHECKPOINTS.md` (keeping Wave 7 spec untouched!).
   - Run final `uv lock --check --offline`, `uv build --wheel --offline --out-dir $env:TEMP\rika-wheel-v040`, CI-env `tests/test_cli.py` (with `Remove-Item Env:FORCE_COLOR, Env:GITHUB_ACTIONS -ErrorAction SilentlyContinue`), and full `uv run --offline pytest -v -W error --basetemp $env:TEMP\rika-pytest-final`.
   - Refresh global `uv tool install --offline --force .` (`rika==0.4.0`) and verify `rika --help`.
   - Commit release bump, create tag `v0.4.0`, and push `main` + `v0.4.0` to `origin` (no PyPI upload per user decision).
