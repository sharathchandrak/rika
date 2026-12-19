# Wave 10 Drift Report — `v0.8.0` Swarm Failure Diagnostics, Worktree Concurrency & Telemetry Hardening, and Wave 9 Polish

**Date:** 2026-12-19  
**Audit Scope:** Strictly read-only static code/doc verification by `egm-codebase-details` against `2d6d0e6`, followed by consolidated fix wave `4c60562` + scoped re-review (`4/4 ADDRESSED`, `0` new breakage).  
**Authoritative Docs Audited:**
- `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.8)
- `docs/designs/ADAPTER_NOTES.md`
- `docs/superpowers/specs/2026-12-18-wave10-swarm-diagnostics-and-polish-design.md`

**Supporting Release & Governance Surfaces Checked:** `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `src/rika/skills/rika/SKILL.md`, `README.md`, `docs/ROADMAP.md`, `docs/designs/2026-12-18_WAVE9_DRIFT_REPORT.md`, `src/rika/*`, `tests/*`

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0` *(the single `egm-codebase-details` Major — `src/rika/static/app.js:5520-5581` attempt-trail visibility predicate — was resolved in `4c60562` and verified `ADDRESSED` by scoped re-review)*
- **🔵 Minor / Nits:** `4` remaining non-blocking observations (`3` Wave 10 minor doc/tie-break observations + `1` historical spec line-reference shift; Nits 1, 4, and 6 from initial audit were resolved in `4c60562`)

---

## 1. Confirmed Implementation-to-Documentation Alignment

### 1.1 Per-Attempt Forensic Diagnostics (`src/rika/db.py`, `src/rika/worktrees.py`, `src/rika/swarm.py`, `src/rika/cli.py`, `src/rika/static/{app.js,styles.css}`)
- **SQLite Schema, Migration & Read-Only Fallback (`src/rika/db.py`):** `swarm_task_attempts.error_detail TEXT` (nullable `worktree_path TEXT`), `_SWARM_TASK_ATTEMPTS_MIGRATIONS`, `_decode_swarm_attempt_row()` default `None` for `?mode=ro`, Layer 0 `_normalize_error_detail()` (strip -> `None` -> `_redact_text()` -> `[:1500]`), atomic `Database.create_failed_swarm_attempt()`, `OK`/merge `error_detail = NULL` clearing (`finish_swarm_attempt()`, `finalize_swarm_task_merge()`), and unified `_sql_interrupt_running_attempts()` shared by `reconcile_startup_recovery()` and `recover_aborted_swarm_run()`.
- **Swarm Failure Capture & Pre-Attempt Persistence (`src/rika/swarm.py`):** `self.run_base_commit`, `_bound_error_detail()` reusing `worktrees.bound_summary()`, all **12** `finish_swarm_attempt()` sites threading bounded redacted `error_detail`, and pre-attempt `create_failed_swarm_attempt()` keeping `attempt_id=None` so `finally:` cleans partial branches.
- **Shared Trail Formatting, Board & Orchestrator Prompts (`src/rika/worktrees.py`, `src/rika/swarm.py`):** `worktrees.format_attempt_trail()` (`has_non_ok`, chronological sort, `max_attempts=4` `... -> ` compaction, `redact_secrets()`, `max_error_chars=160`, `max_errors=3`), `render_swarm_board_md(..., attempts=None)` with pre-truncation full-string `last_feedback` deduplication, and `attempts` passed from both `_write_swarm_board()` and `_run_orchestrator_cycle()`.
- **CLI `rika swarm status [--json]` (`src/rika/cli.py`):** `_LAZY_EXPORTS["worktrees"]`, guarded `int(tid)` grouping and `if trail_str:` echo (`4c60562`), matching Board formatter parameters and exposing redacted `error_detail` under `--json`.
- **Web UI Task Cards & `#swarm-attempts-list` (`src/rika/static/app.js`, `src/rika/static/styles.css`):** Unified `hasNonOk` (`outcome !== "OK" && outcome !== "RUNNING"`) gating `.swarm-attempt-trail` and `errorEntries` (`4c60562`), `statusBadgeVariant(attOutcome)` pills, pre-truncation deduplication when `taskAttempts.length === 1`, latest `3` chronological `.swarm-attempt-error` lines (`<= 220` chars via `normalizeAttemptError()`), `.list-item-error` on `#swarm-attempts-list`, pure `createElement`/`textContent`, and CSS rules strictly above `.hidden { display: none; }`.

### 1.2 Worktree Concurrency & Adapter Telemetry Hardening
- **`worktree_lock` & Teardown Safety (`src/rika/swarm.py`):** Strictly disjoint from `merge_lock`; async `rev-parse` (`5.0s`) and `worktree add -b` (`30.0s`) under `worktree_lock`; synchronous `_release_cli_count()`/`_release_slot()` at top of `finally:`; zero `return` statements in `finally:`; skips `finally:` git cleanup under `_is_teardown_active()`; reuses `worktrees._unlink_symlink_or_junction()` before git remove and before `shutil.rmtree(..., ignore_errors=True)` fallback; cancellable `run_git_async(..., timeout=15.0)`; and orphan `t*_a*` branch pruning in `reconcile_swarm_git_recovery()`.
- **`_effective_worker_agents()` (`src/rika/swarm.py`):** Extracted once and reused across all 3 call sites (`_select_worker_agent`, `_dispatch_ready_tasks`, `run`).
- **Adapters (`src/rika/adapters/codex.py`, `src/rika/adapters/base.py`):** `codex.py` classifies `file_change` as `coding`/`edit` (`WORKTREE_WRITE`) and `reading`/`read` (`READ_ONLY`); `base.py` `last_delta_sig` suppresses duplicate empty `text=""` `delta=true` events inside `_emit()` while preserving activity transitions and resetting on `_flush_delta_redactor()` / non-delta writes.

### 1.3 Wave 9 Deferred UI Polish & Packaging (`src/rika/static/app.js`, `pyproject.toml`, `uv.lock`)
- `isSwarmRunLive(run)` reused in `renderRoomState()`, `syncHealthButtons()`, and `reprobeAgentHealth()`; `syncHealthButtons()` invoked in `applySwarmState()`, `saveAgentConfig()`, and both `renderAgents()` branches; `hasSaving`/`swarmLive` guards in `syncHealthButtons()` and `reprobeAgentHealth()`.
- Terminal `FAILED`/`INTERRUPTED` failover-orchestrator preservation (`findActiveOrchestratorTelemetryAgent()` + `renderSwarmTopology()`), primary-agent fault tie-break (`findLiveVerifierEntry()` Pass 2 with `fallbackFault`), dirty empty validation without `lastSwarmConfig`, `PAUSED` fallback captions, and `fetchState()`-before-`fetchSwarmConfig()` startup ordering.
- `pyproject.toml`, `src/rika/__init__.py`, and `uv.lock` all at **`0.8.0`**; `rika-0.8.0-py3-none-any.whl` (`36` entries, `7` runtime deps, `SKILL.md` `76` lines `< 500`, `HAS_STATIC: True`, `HAS_LIC: True`).

### 1.4 Preserved Contracts Verification Table

| Preserved Contract | Verified Implementation | Location |
|---|---|---|
| Exact `7` Runtime Deps / `2` Dev Deps | `typer`, `pydantic`, `tomli-w`, `psutil`, `starlette`, `uvicorn`, `anyio` + `pytest`, `httpx` | `pyproject.toml:9-17, 27-31`; `uv.lock:304-339` |
| `12`-Key `collect_room_state()` | `room, quorum, lease_active, brief_md, decisions_md, manifest_md, decisions, agents, rounds, events, artifacts, worktrees` | `src/rika/queries.py:705-718` |
| `5`-Key `read_swarm_state()` | `run, tasks, controls, attempts, board_md` (recursively redacted via `_redact_swarm_value()`) | `src/rika/queries.py:868-917` |
| `5`-Tool `rika mcp` Surface | `rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff` | `src/rika/mcp_server.py:179-236` |
| `6` `role="tab"` UI Tabs | `Artifacts`, `Bake-Off`, `Swarm`, `Decisions`, `History`, `Brief` | `src/rika/static/index.html:451-518` |
| CSP / XSS Safety | Strict `_CSP_VALUE` + `nosniff` + `no-referrer`, `_MUTATING_METHODS` (`POST`/`PUT`/`PATCH`/`DELETE`), `createElement`/`textContent`-only DOM, `.hidden` last | `src/rika/ui_server.py:83-93`; `src/rika/static/styles.css:2365-2367` |
| `ClaudeAdapter.reported_model = None` | `_ClaudeTurnParser.finalize()` omits `reported_model` | `src/rika/adapters/claude.py:134-139` |

---

## 2. Wave 9 Drift Report Nit Resolution Ledger (`2026-12-18_WAVE9_DRIFT_REPORT.md`)

- **Nits 1–2:** Historical immutable Wave 9 design spec (`docs/superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md:191, 356`).
- **Nits 3–10:** **8/8 RESOLVED** (`ADAPTER_NOTES.md:4`, `SKILL.md:23, 48, 50, 53`, `README.md:144, 157`, `RIKA_ARCHITECTURE_SPEC.md:132, 143, 197-201, 323`).

---

## 3. Resolved & Remaining Findings

### Resolved in Consolidated Fix Wave `4c60562`
- **Major (Resolved):** `src/rika/static/app.js:5520-5586` — unified `hasNonOk` (`outcome !== "OK" && outcome !== "RUNNING"`) gating `.swarm-attempt-trail` and `errorEntries`; regression assertions added in `tests/test_ui_static.py:6950-6974`.
- **Minor (Resolved):** `docs/designs/ADAPTER_NOTES.md:70, 124-128` (`agy 1.6.0` bullet moved to `### agy`; `base.py` note under shared base section).
- **Minor (Resolved):** `docs/designs/RIKA_ARCHITECTURE_SPEC.md:66` (`POST`/`PATCH`/`PUT`/`DELETE` parenthetical) and `README.md:101` (`rika swarm status [--json]` per-attempt diagnostics).
- **Minor (Resolved):** `src/rika/cli.py:730-758` (`try/except (TypeError, ValueError)` on `int(tid)` and `if trail_str:`).

### Remaining Non-Blocking Minor / Nits (`4`)
1. `src/rika/static/app.js:4494-4496`: `findActiveOrchestratorTelemetryAgent()` Pass 1 returns the first `!rec.settled` entry rather than preferring `preferredAgent` when multiple unsettled orchestrator records coexist (normal turns are sequential).
2. `src/rika/static/app.js:5543`: Attempt pill text omits the colon (`"#1 agy ERROR"` vs Spec `#1 agy: ERROR`); matches `tests/test_ui_static.py`.
3. `src/rika/skills/rika/SKILL.md:50` & `README.md:98`: `"active swarm_* logs"` shorthand covers `RUNNING`/`PAUSED`/`PAUSING`/`INTERRUPTED` with `cleaned_at IS NULL` in `bakeoff._inspect_swarm_clean_guard()`.
4. `docs/superpowers/specs/2026-12-18-wave10-swarm-diagnostics-and-polish-design.md`: Post-edit line-reference shifts (historical Wave 10 spec snapshot; `Roadmap §7` became `## 8.` when Wave 10 became `## 7.`).

---

## Verdict

**PASS (`v0.8.0` / Wave 10 Clear to Ship)** — **0 🔴 Blockers**, **0 🟡 Majors**, **4 🔵 Minor / Nits** (zero preserved-contract breaks, zero security/CSP regressions, **8/8** live Wave 9 doc nits resolved, and `4c60562` verified clean).
