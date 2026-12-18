# Wave 10 (`v0.8.0`): Swarm Failure Diagnostics, Worktree Concurrency & Telemetry Hardening, and Wave 9 Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver `v0.8.0` by persisting per-attempt forensic `error_detail` diagnostics across SQLite, `.rika/SWARM_BOARD.md`, CLI `rika swarm status`, and `rika ui`, eliminating multi-worker git worktree concurrency races and adapter telemetry bugs, and clearing all deferred Wave 9 polish, test, timing-flake, and documentation drift items.

**Architecture:** Additive Layer 0 SQLite migration (`swarm_task_attempts.error_detail`) plus atomic pre-attempt failure recording and unified crash/abort recovery feeds one shared Layer 1 trail formatter consumed by `.rika/SWARM_BOARD.md` (including Cycle `>= 1` Orchestrator prompts) and `rika swarm status`, while `rika ui` renders `textContent`-only attempt trails on task cards and `#swarm-attempts-list` alongside Wave 9 UI/telemetry/worktree-locking hardening.

**Tech Stack:** Python `>=3.14`, SQLite WAL, `typer`, `pydantic`, `starlette`, `uvicorn`, `anyio`, `pytest`, `httpx`, vanilla ES5-compatible DOM JS + CSS (`src/rika/static/`). *(Context7 checked `pytest` `-W error` / `monkeypatch` and `typer` `CliRunner` / `typer.echo`.)*

**Spec:** [2026-12-18-wave10-swarm-diagnostics-and-polish-design.md](../specs/2026-12-18-wave10-swarm-diagnostics-and-polish-design.md)

---

## Global Constraints

- **Platform & Tooling:** Python `>= 3.14`, Windows PowerShell 5.1 (`;` and `$LASTEXITCODE`, never `&&` or `||`), `uv --offline`, `pytest -W error` (`0` warnings).
- **Dependency Lock:** Keep exact `7` runtime dependencies (`typer>=0.29.3`, `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `psutil>=7.2.2`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `anyio>=4.16.0`) and `2` dev dependencies (`pytest>=9.2.0`, `httpx>=0.29.0`).
- **Preserved Contracts:** `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys: `run`, `tasks`, `controls`, `attempts`, `board_md`), `rika mcp` (`5` read-only tools), `rika ui` (`6` `role="tab"` tabs, `0` `innerHTML`/`eval`/`.style.`/inline `<script>`/`on*`/`style=`/SVG `<defs>`, `.hidden { display: none; }` last in `styles.css`), `ClaudeAdapter.reported_model` stays `None`.
- **Governance:** Do NOT initialize `.ai-context/` (`ai-wrap`). All SQLite writes use `_write_tx` (`BEGIN IMMEDIATE` + lease check); all blackboard writes use atomic write helpers; all subprocess prompts pass via `stdin`.

## File Structure

- **Persistence (Task 1):** `src/rika/db.py`, `tests/test_db.py` — `error_detail` DDL/migration, `_normalize_error_detail()`, `finish_swarm_attempt()` / `finalize_swarm_task_merge()` `OK` clearing, `create_failed_swarm_attempt()`, `_sql_interrupt_running_attempts()`, deferred `list_dirty_agent_names` tests.
- **Swarm & Worktrees (Task 2):** `src/rika/worktrees.py`, `src/rika/swarm.py`, `tests/test_swarm.py`, `tests/test_orchestrator.py` — `format_attempt_trail()`, `_SwarmRuntime.worktree_lock`, `_SwarmRuntime._effective_worker_agents()`, teardown-safe cancellable `run_git_async` worktree lifecycle, orphan `t*_a*` branch pruning in `reconcile_swarm_git_recovery()`, `error_detail` capture across all failure/abort/pre-attempt paths, `render_swarm_board_md(..., attempts=...)` in both `_write_swarm_board()` and `_run_orchestrator_cycle()`, and Wave 8 timing-flake stabilization.
- **Adapters (Task 3):** `src/rika/adapters/codex.py`, `src/rika/adapters/base.py`, `tests/test_adapters.py` — `file_change` activity/sub_activity fix, `last_delta_sig` blank-delta suppression.
- **CLI & HTTP API (Task 4):** `src/rika/cli.py`, `tests/test_cli.py`, `tests/test_ui_server.py` — `_echo_swarm_status` attempt/error trail, deferred CLI & UI server edge tests.
- **Web UI (Task 5):** `src/rika/static/app.js`, `src/rika/static/styles.css`, `tests/test_ui_static.py` — `isSwarmRunLive()`, `applySwarmState()` `syncHealthButtons()`, terminal failover fault + tie-break fixes, `PAUSED` fallbacks, `.swarm-attempt-trail` + `#swarm-attempts-list` `error_detail`, CSS rules above `.hidden`, deferred/new Node VM tests.
- **Docs & Release (Task 6):** `docs/designs/ADAPTER_NOTES.md`, `src/rika/skills/rika/SKILL.md`, `README.md`, `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.8), `docs/ROADMAP.md`, `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `tests/test_packaging.py`.

## Review Focus

1. **Legacy unmigrated DB under `?mode=ro`:** Opening a `v0.5–v0.7` `state.sqlite` missing `swarm_task_attempts.error_detail` via `ReadOnlyDatabase` must return `"error_detail": None` without raising `OperationalError` or `KeyError` (Task 1).
2. **Pre-attempt `git worktree add` failure/timeout:** Leaving `attempt_id=None`, calling `create_failed_swarm_attempt()` (atomic `attempt_no`), cleaning partial branch/worktree in `finally:`, and pruning orphaned `t*_a*` branches in `reconcile_swarm_git_recovery()` without touching `integration` (Task 2).
3. **Teardown racing `worktree_lock`:** Cancelling/aborting while workers wait on or execute `worktree_lock` must release `cli_count`/`slot_queue` synchronously at top of `finally:`, skip `finally:` git cleanup under `_is_teardown_active()`, and honor the `0.25s`/`0.40s` DB-first SLA (Task 2).
4. **Secrets & XSS inside `error_detail`:** Secrets (`sk-...`, `Bearer ...`) are redacted in `db.py` / `worktrees.format_attempt_trail()` / `queries.py` and XSS payloads (`<script>`, `<img ...>`) render strictly via `textContent` in both `.swarm-attempt-trail` and `#swarm-attempts-list` (Tasks 1, 2, 4, 5).
5. **Terminal `INTERRUPTED` after earlier failover fault:** `findActiveOrchestratorTelemetryAgent(baseOrchAgent)` prefers `baseOrchAgent`'s non-fault settled record so an `INTERRUPTED` run (e.g., `max_cycles`) does not resurrect a stale backup fault from an earlier cycle, while genuine terminal failover preserves the backup CLI's error caption (Task 5).

---

### Task 1: SQLite `error_detail` Schema, Migration, Pre-Attempt Failure API, Unified Crash Recovery & Deferred DB Tests

**Files:**
- Modify: `src/rika/db.py:243-266, 441-443, 634-638, 2742-2753, 3198-3325, 3664-3672`
- Test: `tests/test_db.py:1814-1820`

**Interfaces:**
- Produces:
  - `swarm_task_attempts.error_detail TEXT` column + migration
  - `Database.finish_swarm_attempt(..., error_detail: str | None = None)`
  - `Database.create_failed_swarm_attempt(*, task_id: int, run_id: str, worker_agent: str, start_commit: str = "", error_detail: str, outcome: str = "ERROR", tier1_status: str = "SKIPPED", worktree_path: str | None = None, tier1_checks_configured: bool = False, attempt_no: int | None = None, lease_token: str, room_id: str = "default") -> int`
  - `_sql_interrupt_running_attempts(conn: sqlite3.Connection, *, run_id: str | None, room_id: str | None, reason: str, now_str: str) -> int`

- [ ] **Step 1: Write failing DB tests in `tests/test_db.py`**

Add two tests at the end of `tests/test_db.py`:
- `test_swarm_attempt_error_detail_migration_pre_attempt_ok_clear_and_recovery(tmp_path: Path)`:
  - Assert `error_detail` exists on fresh `swarm_task_attempts` schema, and creating a legacy `swarm_task_attempts` table without `error_detail` returns `"error_detail": None` via `ReadOnlyDatabase` (`?mode=ro`) and upgrades cleanly on first `_write_tx` (plus rollback safety if a later migration statement fails).
  - Assert `create_failed_swarm_attempt(task_id=tid, run_id="r1", worker_agent="agy", start_commit="", error_detail="Pre-attempt setup failed sk-secret1234", lease_token=tok)` atomically assigns `attempt_no == 1` (`COALESCE(MAX(attempt_no), 0) + 1`), sets `worktree_path is None`, sets `finished_at == started_at`, and redacts `"sk-secret1234"`.
  - Assert `finish_swarm_attempt(..., outcome="ERROR", error_detail="  worker err sk-abc1234  ")` strips, redacts, and stores `"worker err [REDACTED]"`, while whitespace-only `error_detail="   "` normalizes to `None`.
  - Assert `finish_swarm_attempt(..., outcome="OK", error_detail="should be cleared")` forces `error_detail is None`, and `finalize_swarm_task_merge(...)` sets `error_detail is None` even if the `RUNNING` row had non-null `error_detail`.
  - Assert both `reconcile_startup_recovery()` (`reason="Interrupted by process exit / crash recovery"`) and `recover_aborted_swarm_run(..., stop_reason="Aborted sk-xyz999")` populate `error_detail` on `RUNNING` attempts (via `COALESCE(error_detail, ?)`) with secrets redacted.
- `test_list_dirty_agent_names_expired_last_error_only_and_missing_table(tmp_path: Path)` *(Wave 9 deferred + Review Focus)*:
  - Assert expired `cooldown_until` is returned by `list_dirty_agent_names(now_utc=now)`, an agent with `status="READY"` and `last_error="stale err"` is treated as dirty, and a DB missing `agent_health` returns `set()`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_db.py -k "error_detail_migration_pre_attempt or list_dirty_agent_names_expired" -v -W error`
Expected: FAIL (`no such column: error_detail` / `unexpected keyword argument 'error_detail'` / missing `create_failed_swarm_attempt`).

- [ ] **Step 3: Implement `error_detail` schema, helpers, and recovery in `src/rika/db.py`**

Implement in `src/rika/db.py`:
- Add `error_detail TEXT` to `_SWARM_SCHEMA_STATEMENTS` (`swarm_task_attempts`) and append `("error_detail", "TEXT")` to `_SWARM_TASK_ATTEMPTS_MIGRATIONS`.
- In `_decode_swarm_attempt_row()`, add `data.setdefault("error_detail", None)`.
- Add self-contained Layer 0 helper `_normalize_error_detail(value: str | None, *, max_chars: int = 1500) -> str | None`: strip whitespace -> return `None` if empty -> call `_redact_text()` -> slice `[:max_chars]` (keeping `db.py` decoupled from `worktrees.py`).
- In `finish_swarm_attempt(..., error_detail: str | None = None)`: when `outcome == "OK"`, set `assignments["error_detail"] = None`; else when `error_detail is not None`, set `assignments["error_detail"] = _normalize_error_detail(error_detail)`.
- In `finalize_swarm_task_merge(...)`, add `error_detail = NULL` to the `UPDATE swarm_task_attempts` query.
- Implement `Database.create_failed_swarm_attempt(...)` inside `_write_tx(lease_token=lease_token, room_id=room_id)`: when `attempt_no is None`, query `SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM swarm_task_attempts WHERE run_id = ? AND task_id = ?`, normalize `error_detail`, and insert the finished row (`finished_at = started_at`).
- Implement `_sql_interrupt_running_attempts(conn, *, run_id, room_id, reason, now_str) -> int` validating `(run_id is not None or room_id is not None)`, checking `if not _table_exists(conn, "swarm_task_attempts"): return 0`, and setting `outcome = 'INTERRUPTED', finished_at = COALESCE(finished_at, ?), error_detail = COALESCE(error_detail, ?)` with `_normalize_error_detail(reason)`, called from both `reconcile_startup_recovery()` (`db.py:2742-2753`) and `recover_aborted_swarm_run()` (`db.py:3664-3672`).

- [ ] **Step 4: Run `tests/test_db.py` to verify all tests pass**

Run: `uv run --offline pytest tests/test_db.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/db.py tests/test_db.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "feat(db): add swarm_task_attempts.error_detail, pre-attempt records, and unified crash recovery"
```

---

### Task 2: Shared Trail Formatter, Swarm `error_detail` Capture, `worktree_lock`, Orphan Branch Recovery, `_effective_worker_agents()` & Timing-Flake Stabilization

**Files:**
- Modify: `src/rika/worktrees.py:90-100`, `src/rika/swarm.py:902-1054, 1185-1260, 1844-1850, 2990-3055, 3506-3580, 3743-3752, 4054-4150, 4600-5456, 5522-5534, 5672-5690, 5854-5860`
- Test: `tests/test_swarm.py`, `tests/test_orchestrator.py:1292-1368`

**Interfaces:**
- Consumes: Task 1's `finish_swarm_attempt(..., error_detail=...)`, `create_failed_swarm_attempt(...)`.
- Produces:
  - `worktrees.format_attempt_trail(task_attempts: list[dict[str, Any]], *, max_attempts: int = 4, max_error_chars: int = 160, max_errors: int = 3) -> tuple[bool, str, list[tuple[int, str, str, str]]]`
  - `swarm.render_swarm_board_md(repo_root: Path, run: dict[str, Any], tasks: list[dict[str, Any]], *, attempts: list[dict[str, Any]] | None = None, max_chars: int = 6000) -> str`
  - `_SwarmRuntime.worktree_lock: asyncio.Lock` (strictly disjoint from `merge_lock`)
  - `_SwarmRuntime._effective_worker_agents(self) -> list[str]`

- [ ] **Step 1: Write failing tests in `tests/test_swarm.py` and stabilize timing tests**

Add tests in `tests/test_swarm.py`:
- `test_format_attempt_trail_and_board_orchestrator_visibility(tmp_path: Path)`:
  - Assert `worktrees.format_attempt_trail()` sorts chronologically, returns `has_non_ok=False` for `OK`/`RUNNING`-only attempts, caps trail to `max_attempts` with `... -> ` prefix, normalizes/redacts/truncates `error_detail` to `max_error_chars` (`...` suffix), and keeps at most `max_errors` chronological failed entries.
  - Assert `render_swarm_board_md(..., attempts=None)` remains backward-compatible, while passing `attempts` includes `attempts:` and deduplicates `last_error:` against normalized full `task.last_feedback` *before* truncation (yet shows `last_error:` once a later retry succeeds and replaces `last_feedback`), staying strictly `<= max_chars`.
- `test_swarm_error_detail_persistence_pre_attempt_failure_and_abort_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch)`:
  - Exercise Attempt #1 `ERROR` (`"Worker 'agy' ERROR: ... sk-secret555"`) followed by Attempt #2 `OK` -> assert Attempt #1 keeps its redacted `error_detail` permanently and Attempt #2 has `error_detail is None`, AND Cycle 1 `_run_orchestrator_cycle()` receives the attempt trail in `board_md`.
  - Exercise pre-attempt `git worktree add` failure before `create_swarm_attempt()` -> assert `create_failed_swarm_attempt()` persists a synthetic `ERROR` row with `worktree_path is None` and atomic `attempt_no`, partial branch/worktree is cleaned in `finally:`, and task requeues cleanly.
  - Exercise `_abort_and_finalize()`, `_finalize_interrupted()`, `_apply_cancel_to_db()`, and `_recover_aborted_coordinator_state()` -> assert interrupted `RUNNING` attempts persist redacted `error_detail`.
- `test_swarm_worktree_lock_serialization_teardown_sla_and_orphan_branch_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch)`:
  - Run 2 parallel tasks and spy on `worktrees.run_git_async` to assert `worktree add` and `worktree remove` never overlap concurrently (`active_wt_ops <= 1`), and `worktree_lock` is never acquired while `merge_lock.locked()` is true.
  - Test teardown skip (`_is_teardown_active()`) does not block `_run_task_pipeline()` `finally:`, and `reconcile_swarm_git_recovery()` prunes orphaned `rika/swarm/{run_id}/t1_a1` branches while preserving `integration`.
  - Unit-test `_SwarmRuntime._effective_worker_agents()` with and without `run_excluded_workers` fallback.
- **Timing stabilization check:**
  - In `tests/test_orchestrator.py:1303` and `1363` (`test_deadline_kill_attribution_and_mid_round_disabled_agent_completion`), update `"round_timeout_sec = 300": "round_timeout_sec = 3"` (and `"round_timeout_sec = 3": "round_timeout_sec = 30"`) so spawning 3 Python processes under full-suite Windows load cannot false-timeout while staying `10x` below `straggler_grace_sec = 30`.
  - Inspect `tests/test_swarm.py:1243` (`test_swarm_crash_cancel_start_rollback_and_pausing_resume_race`): if any readiness polling/timeout (`10.0`s active_processes wait) is tight under full-suite load, increase deadline cleanly to `15.0s` without relaxing any contract assertion.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_swarm.py -k "format_attempt_trail or error_detail_persistence or worktree_lock_serialization" -v -W error`
Expected: FAIL (`AttributeError` / missing `format_attempt_trail` / missing `worktree_lock` / missing `attempts` kwarg).

- [ ] **Step 3: Implement `worktrees.format_attempt_trail` and Wave 10 hardening in `src/rika/swarm.py`**

Implement cleanly:
- In `src/rika/worktrees.py`: add `format_attempt_trail(...)` implementing the exact sorting, `has_non_ok`, trail compaction, single-line normalization, `redact_secrets()`, and `max_error_chars`/`max_errors` bounds.
- In `src/rika/swarm.py`:
  - Add `self.run_base_commit = str(run.get("base_commit") or "")` and `self.worktree_lock = asyncio.Lock()` in `_SwarmRuntime.__init__()`.
  - Extract `_effective_worker_agents(self) -> list[str]` and replace the 3 inline copies (`4056-4061`, `5524-5527`, `5673-5676`).
  - In `_run_task_pipeline()`:
    - Pre-`try:` initialize `attempt_no: int | None = None`, `start_commit: str | None = None`, `wt_add_started = False`.
    - Convert `rev-parse` to `await worktrees.run_git_async(self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=5.0)`.
    - Guard `worktree add` (`timeout=30.0`) inside `async with self.worktree_lock:` checking `self._is_teardown_active()` before and inside the lock, setting `wt_add_started = True` and `created_worker_branch = worker_branch` right before `run_git_async`.
    - In `except Exception as exc:`, when `attempt_id is None` and not teardown, call `self.db.create_failed_swarm_attempt(..., start_commit=start_commit or self.run_base_commit, error_detail=f"Pre-attempt worker setup failed: {exc}", lease_token=self.lease_token)` (catching `sqlite3.Error` best-effort, re-raising `LeaseError`) and keep `attempt_id = None`.
    - In `finally:`, call `_release_cli_count()` and `_release_slot()` synchronously first, and **never use `return` inside `finally:`** (so active `asyncio.CancelledError` and `LeaseError` propagate intact). Guard cleanup with `if wt_add_started and worker_wt is not None and not self._is_teardown_active():`, acquire `async with self.worktree_lock:`, re-check `if not self._is_teardown_active():`, and inside `try ... except (worktrees.WorktreeOpError, SwarmError, OSError): pass` (never catching `asyncio.CancelledError`): (a) if `is_link_or_junction(worker_wt)` unlink safely before any git remove, else run cancellable `worktrees.run_git_async(..., timeout=15.0)` for `["worktree", "remove", "--force", str(worker_wt)]` (with `is_link_or_junction` + `shutil.rmtree(..., ignore_errors=True)` fallback if directory lingers); (b) run `worktrees.run_git_async(..., ["worktree", "prune"], timeout=15.0)`; and (c) when `attempt_id is None and created_worker_branch is not None`, run `worktrees.run_git_async(..., ["branch", "-D", created_worker_branch], timeout=15.0)` (ignoring not-found errors).
  - In `reconcile_swarm_git_recovery()`: after pruning worktrees, list `refs/heads/rika/swarm/{run_id}/` and delete (`branch -D`) any branch whose suffix matches `_TASK_WT_DIR_RE` for removed/missing/interrupted worktrees (preserving `integration`).
  - Thread bounded `error_detail` (`worktrees.bound_summary(detail.strip(), max_chars=self.cfg.budgets.swarm_feedback_max_chars)`) through `_finish_attempt_and_requeue_or_unfinished()` and every non-`OK` `finish_swarm_attempt()` site (`RATE_LIMITED`, `ERROR`/`TIMEOUT`, bootstrap, diff validation, `[SCOPE_ESCALATION]`, Step B rebase `CONFLICT`, Tier 1 `FAILED`, Tier 2 `None` / `REDO` / `INVALID` / `UNFINISHED`, Phase 1 `CONFLICT` / `[POST_REBASE_RETEST]`, Phase 2 `merge --ff-only`, `_reserve_llm_turn`, internal exception, `_abort_and_finalize`, `_finalize_interrupted`, `_apply_cancel_to_db`, `_recover_aborted_coordinator_state`).
  - Update `render_swarm_board_md(..., attempts=None)` to render `attempts:` (using `worktrees.format_attempt_trail()`) and `last_error:` (normalizing the latest failed attempt's raw `att.get("error_detail")` directly and comparing against full normalized `task.get("last_feedback")` *before* truncation so messages `> 160` chars deduplicate properly), and pass `attempts=db.list_swarm_task_attempts(run_id)` from both `_write_swarm_board()` and `_run_orchestrator_cycle()`.

- [ ] **Step 4: Run `tests/test_swarm.py` and `tests/test_orchestrator.py` to verify pass**

Run: `uv run --offline pytest tests/test_swarm.py tests/test_orchestrator.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/worktrees.py src/rika/swarm.py tests/test_swarm.py tests/test_orchestrator.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "feat(swarm): persist per-attempt error_detail, serialize worktree_lock, and clean orphan branches"
```

---

### Task 3: Adapter Telemetry Fixes (`codex.py` `file_change` & `base.py` Blank `delta=true` Suppression)

**Files:**
- Modify: `src/rika/adapters/codex.py:75-109`, `src/rika/adapters/base.py:568-621`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Modifies internal `_CodexTurnParser.on_stdout_events` and `CliAdapterBase.run_turn` `_emit` closure (preserving existing public `TurnResult` and `StreamEvent` schemas).

- [ ] **Step 1: Write failing adapter tests in `tests/test_adapters.py`**

Add tests at the end of `tests/test_adapters.py`:
- `test_codex_file_change_emits_coding_in_worktree_write_and_reading_in_read_only()`:
  - Feed `{"type": "item.started", "item": {"id": "fc1", "type": "file_change"}}` and `item.completed` to `_CodexTurnParser.on_stdout_events`: assert `WORKTREE_WRITE` emits `("tool", ..., "coding", "file_change", "edit")` and `READ_ONLY` emits `("tool", ..., "reading", "file_change", "read")`.
- `test_base_adapter_suppresses_repeated_empty_delta_events_while_preserving_transitions(tmp_path: Path)`:
  - Stream multiple partial line chunks (without `\n`) emitted as `("stdout", chunk, "coding", "Drafting output", None, True)` followed by `\n` and a non-delta status event and a second delta phase -> assert `on_event` receives only **1** `activity="coding", text=""` transition event during buffering (zero duplicate empty-text `delta=true` lines), receives the flushed redacted line upon `\n`, resets `last_delta_sig` on the non-delta event, emits the next phase transition cleanly, and completes the turn `status="OK"`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_adapters.py -k "file_change_emits_coding or suppresses_repeated_empty_delta" -v -W error`
Expected: FAIL (`activity == "reading"` for `codex` `file_change`; multiple empty `delta=true` events emitted in `base.py`).

- [ ] **Step 3: Implement `codex.py` and `base.py` telemetry fixes**

- In `src/rika/adapters/codex.py` (`_CodexTurnParser.on_stdout_events`): add explicit `if itype == "file_change":` branch returning `[("tool", f"{ev_type} {itype}", "coding" if mode == "WORKTREE_WRITE" else "reading", "file_change", "edit" if mode == "WORKTREE_WRITE" else "read")]`.
- In `src/rika/adapters/base.py` (`CliAdapterBase.run_turn`): track `last_delta_sig: tuple[ActivityState | None, str | None, str | None] | None = None`; in `_flush_delta_redactor()` and non-delta `_emit()`, reset `last_delta_sig = None`; in `is_delta` branch of `_emit()`, compute `sig = (activity, detail, sub_activity)` and if `redacted_delta == ""` and `(activity is None or sig == last_delta_sig)`, `return` from `_emit` (never from `run_turn()`), else update `last_delta_sig = sig` and write event.

- [ ] **Step 4: Run `tests/test_adapters.py` to verify pass**

Run: `uv run --offline pytest tests/test_adapters.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/adapters/codex.py src/rika/adapters/base.py tests/test_adapters.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "fix(adapters): classify codex file_change as coding/edit and suppress duplicate blank delta events"
```

---

### Task 4: CLI `rika swarm status` Attempt Diagnostics & Deferred CLI / HTTP Edge Tests

**Files:**
- Modify: `src/rika/cli.py:47-98, 687-735`
- Test: `tests/test_cli.py`, `tests/test_ui_server.py`

**Interfaces:**
- Consumes: Task 1's `error_detail` via `queries.read_swarm_state()`, Task 2's `worktrees.format_attempt_trail()`.

- [ ] **Step 1: Write failing tests in `tests/test_cli.py` and `tests/test_ui_server.py`**

Add tests at the end of `tests/test_cli.py` and `tests/test_ui_server.py`:
- `tests/test_cli.py`:
  - `test_cli_swarm_config_readonly_and_no_test_parallel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch)` *(Wave 9 deferred)*: read-only `rika swarm config` (human & `--json`) writes zero DB rows/leases, and `--no-test-parallel` persists `test_parallel = False`.
  - `test_cli_swarm_status_attempt_trail_and_json_error_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch)`: populate Task 1 with `#1 agy ERROR` (`"Worker 'agy' failed sk-cli123"`) + `#2 codex OK`, Task 2 with 4 failed attempts (testing `max_errors=3` cap), and Task 3 with single `OK` attempt -> assert `rika swarm status` prints `attempts:` and `error #...` (secret redacted, Task 2 capped to latest 3, Task 3 keeps clean 1-line output) and `rika swarm status --json` includes redacted `error_detail` on every attempt object.
- `tests/test_ui_server.py`:
  - `test_health_check_route_forwarding_errors_and_swarm_error_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch)` *(Wave 9 deferred + Wave 10)*: assert `POST /api/agents/claude/health-check` forwards `agent_name="claude"`, returns `404` on `KeyError`, returns `409` on `LeaseError`, and `GET /api/swarm` includes secret-redacted `error_detail` on attempts.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_cli.py -k "readonly_and_no_test_parallel or status_attempt_trail" -v -W error`
Expected: FAIL (`attempts:` / `error #1` missing from `rika swarm status` output).

- [ ] **Step 3: Implement `_echo_swarm_status` attempt trail in `src/rika/cli.py`**

In `src/rika/cli.py`:
- Register `"worktrees": ("rika.worktrees", None)` in `_LAZY_EXPORTS` (`cli.py:47-98`).
- In `_echo_swarm_status(state)` (`cli.py:687-735`):
  - Group `state.get("attempts") or []` by `int(att["task_id"])` (skipping entries with missing `task_id`).
  - For each task, call `_lazy("worktrees").format_attempt_trail(by_task.get(int(task["id"]), []), max_attempts=4, max_error_chars=160, max_errors=3)`.
- When `has_non_ok` is `True`:
  - `typer.echo(f"    attempts: {trail_str}")`
  - For `(att_no, worker_name, outcome, err_line)` in `error_lines`:
    `typer.echo(f"    error #{att_no} ({worker_name}, {outcome}): {err_line}")`

- [ ] **Step 4: Run `tests/test_cli.py` and `tests/test_ui_server.py` to verify pass**

Run: `uv run --offline pytest tests/test_cli.py tests/test_ui_server.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/cli.py tests/test_cli.py tests/test_ui_server.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "feat(cli): surface swarm attempt trails and error_detail in swarm status + deferred HTTP/CLI tests"
```

---

### Task 5: Web UI Attempt Trails, `#swarm-attempts-list` Errors & Wave 9 Deferred UI Polish

**Files:**
- Modify: `src/rika/static/app.js:4454-4631, 4751-4896, 5260-5445, 5539-5665, 6244-6260, 6995-7031, 960-983, 1501-1545, 2072-2080`
- Modify: `src/rika/static/styles.css:2342-2346`
- Test: `tests/test_ui_static.py`

**Interfaces:**
- Consumes: Task 1's `attempt.error_detail` via `GET /api/swarm` and `event: swarm`.
- Preserves: `6` `role="tab"` tabs, `0` `innerHTML`/`eval`/`.style.`/inline handlers/`<defs>`, `.hidden` last in `styles.css`.

- [ ] **Step 1: Write failing UI static & Node VM tests in `tests/test_ui_static.py`**

Add tests at the end of `tests/test_ui_static.py` exercising all Wave 9 deferred + Wave 10 UI requirements:
1. **Task Card Attempt Trail & `#swarm-attempts-list` + XSS:**
   - Single `OK`/`RUNNING` attempt keeps `.swarm-attempt-trail.hidden`.
   - Retried task (`#1 agy ERROR` with `error_detail="Worker failed <script>alert(1)</script>"`, `#2 codex OK`) reveals `.swarm-attempt-trail`, uses `statusBadgeVariant(outcome)` (`badge-err`, `badge-ok`), renders `#1 (agy): ...` literally via `textContent` (`0` `<script>`/`<img>` DOM nodes), and caps displayed errors to latest `3` chronological failed attempts.
   - Pre-truncation deduplication skips redundant error line only when `taskAttempts.length === 1` and normalized full `error_detail` equals normalized full `task.last_feedback` (>220 chars tested!).
   - `#swarm-attempts-list` displays `att.error_detail` in `.list-item-error` when `tier1_status === "SKIPPED"`.
2. **Wave 9 Deferred Polish & Guards:**
   - Terminal `FAILED` / `INTERRUPTED` backup-orchestrator failover preserves the backup CLI's `settledReason === "fault"` caption on `.swarm-node-orchestrator`, while `INTERRUPTED` (e.g., `max_cycles`) when `baseOrchAgent` has a non-fault settled record does NOT show an earlier cycle's stale backup fault.
   - Primary-agent fault tie-breaks in `findLiveVerifierEntry()` (`vt.verifier_agent && ...`) and `findActiveOrchestratorTelemetryAgent()`.
   - `syncHealthButtons()` disables `#check-health-btn` and `.agent-reprobe-btn` during `savingAgents` AND live `RUNNING`/`PAUSING` `swarm` state (updated immediately by `applySwarmState()` and `renderAgents()` rebuild branch), and `reprobeAgentHealth()` rejects while `savingAgents` or `isSwarmRunLive` is active.
   - `#swarm-config-btn` empty input validation fires when `swarmConfigDirty` is true even if `lastSwarmConfig === null`.
   - `PAUSED` empty-detail fallback displays `"Paused on #<id>"` / `"Paused verifying #<id>"` instead of `"Working on ..."` / `"Verifying ..."`.
   - Wave 9 deferred checks: bulk partial-failure health toast formatting and `fetchState`-before-`fetchSwarmConfig` startup call ordering.

- [ ] **Step 2: Run `tests/test_ui_static.py` to verify failure**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error`
Expected: FAIL on the newly added Node VM assertions.

- [ ] **Step 3: Implement UI updates in `src/rika/static/app.js` and `src/rika/static/styles.css`**

- In `src/rika/static/app.js`:
  - Add `isSwarmRunLive(run)` and reuse in `renderRoomState()`, `syncHealthButtons()`, `reprobeAgentHealth()`.
  - Update `syncHealthButtons()` (`hasSaving`, `swarmLive`), call `syncHealthButtons()` in `applySwarmState()` and at end of `renderAgents()` rebuild branch, and add `hasSaving`/`swarmLive` guards to `reprobeAgentHealth()`.
  - Remove `&& lastSwarmConfig` from `#swarm-config-btn` empty validation checks (`6998`, `7023`).
  - Update `findActiveOrchestratorTelemetryAgent(preferredAgent)` and `renderSwarmTopology()` (`isLiveRun || runStatus === "FAILED" || runStatus === "INTERRUPTED"`).
  - Guard `findLiveVerifierEntry()` Pass 2 with `vt.verifier_agent && rec.agentName === String(vt.verifier_agent)`.
  - Extract `const runStatus = String((emptyCtx && emptyCtx.runStatus) || "IDLE").toUpperCase();` at the top of `updateSwarmWorkerCard()` (removing the inner `const runStatus = ctx.runStatus || "IDLE";` shadowing at `app.js:4525`) and use `"Paused on #..."` / `"Paused verifying #..."` when `!isLiveRun && runStatus === "PAUSED"`.
  - Add a shared local `normalizeAttemptError(text, maxChars)` helper (single-line whitespace normalization + `<= maxChars` truncation with `"..."`), add `.swarm-attempt-trail.hidden` (`attemptTrailEl`) to `buildSwarmTaskRow()` / `updateSwarmTaskRow()` (`statusBadgeVariant`, chronological latest `3` errors bounded `<= 220` chars via `normalizeAttemptError`, pre-truncation deduplication), and render `.list-item-error` for `att.error_detail` (bounded `<= 220` chars via `normalizeAttemptError`) in `renderSwarmPanel()` (`#swarm-attempts-list`), strictly using `document.createElement` + `textContent`.
- In `src/rika/static/styles.css`: add `.swarm-attempt-trail`, `.swarm-attempt-pills`, and `.swarm-attempt-error` strictly above `.hidden { display: none; }` (`styles.css:2344`).

- [ ] **Step 4: Run `tests/test_ui_static.py` to verify pass**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/static/app.js src/rika/static/styles.css tests/test_ui_static.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "feat(ui): display swarm attempt trails/errors and complete Wave 9 UI polish"
```

---

### Task 6: Rev 1.8 Architecture Spec, Wave 9 Drift Doc Sweep, `ROADMAP.md` & `v0.8.0` Packaging

**Files:**
- Modify: `docs/designs/ADAPTER_NOTES.md`, `src/rika/skills/rika/SKILL.md`, `README.md`, `docs/designs/RIKA_ARCHITECTURE_SPEC.md`, `docs/ROADMAP.md`, `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `tests/test_packaging.py`

- [ ] **Step 1: Update `tests/test_packaging.py` for `0.8.0` and Wave 10 doc assertions (failing pre-edit)**

Update `test_wave9_docs_and_version()` (updating its `rika.__version__ == "0.7.0"` check to `"0.8.0"` so it does not fail after bump) and add `test_wave10_docs_and_version()` in `tests/test_packaging.py` asserting:
- `rika.__version__ == "0.8.0"`
- `README.md` mentions `5` additive tables and `POST`/`PUT`/`PATCH`/`DELETE` + `GET /api/stream`
- `SKILL.md` mentions `config` in Rule 2, `[--edit]`, `[--description`, `[--task-key`, and `< 500` lines
- `RIKA_ARCHITECTURE_SPEC.md` is Rev `1.8` and documents `error_detail` + `worktree_lock`.

- [ ] **Step 2: Run `tests/test_packaging.py` to verify failure**

Run: `uv run --offline pytest tests/test_packaging.py -v -W error`
Expected: FAIL (`0.7.0 != 0.8.0` and doc assertions missing).

- [ ] **Step 3: Apply all doc, spec Rev 1.8, and `0.8.0` version updates**

- `docs/designs/ADAPTER_NOTES.md`: update `Scope:` header to `Wave 0..Wave 10 (2026-12-18)` and add Wave 10 live `WORKTREE_WRITE` (`agy 1.6.0`, `codex-cli 0.177.4` `file_change`, `claude 2.1.348`) and `base.py` delta suppression notes.
- `src/rika/skills/rika/SKILL.md`: fix Rule 2 (`config` added), document `[--edit]` on `rika lock`, `[--description TEXT]` / `[--task-key KEY]` on `rika swarm inject`, active-swarm `swarm_*` log guard on `rika clean [--all]`, and `error_detail` diagnostics on `rika swarm status [--json]` (`< 500` lines).
- `README.md`: update `4 purely additive tables` -> `5 purely additive tables` (`swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`, `domain_memories`), and `POST`/`PATCH` -> `POST`/`PUT`/`PATCH`/`DELETE` CSRF + `GET /api/stream` CSWSH checks.
- `docs/designs/RIKA_ARCHITECTURE_SPEC.md`: advance to **Rev 1.8**, documenting `swarm_task_attempts.error_detail`, `create_failed_swarm_attempt()`, `_sql_interrupt_running_attempts()`, `worktree_lock` + orphan branch cleanup, `codex.py`/`base.py` telemetry fixes, UI trails, and clearing all 4 carried-forward spec nits (backtick rejection in `allowed_paths`, `RIKA:BRIEF` any-field non-empty check, `.worktrees/` defense-in-depth note, and `NOT NULL` on the 5 `CHECK`-constrained `swarm_*` columns + `idx_domain_memories_room_confirmed`).
- `docs/ROADMAP.md`: add Wave 10 (`v0.8.0`) completed summary section.
- Bump version `0.7.0 -> 0.8.0` in `pyproject.toml`, `src/rika/__init__.py`, and refresh lockfile via `uv lock --offline`.

- [ ] **Step 4: Run packaging & build verification**

Run:
```powershell
uv lock --check --offline; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; uv build --wheel --offline; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; uv run --offline pytest tests/test_packaging.py -v -W error
```
Expected: `uv lock --check --offline` exits `0`, `rika-0.8.0-py3-none-any.whl` builds cleanly with `7` runtime deps, and `tests/test_packaging.py` passes (`0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add docs/designs/ADAPTER_NOTES.md src/rika/skills/rika/SKILL.md README.md docs/designs/RIKA_ARCHITECTURE_SPEC.md docs/ROADMAP.md pyproject.toml src/rika/__init__.py uv.lock tests/test_packaging.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m "docs(release): resolve Wave 9 drift nits, update Spec Rev 1.8 & ROADMAP, and bump to v0.8.0"
```

---

## Final Wave 10 Exit Gates (Post-Task 6 Execution)

1. Run full offline suite: `uv run --offline pytest -v -W error` (`0` warnings, `0` skips) + CI-env `tests/test_cli.py` (`FORCE_COLOR=1`, `GITHUB_ACTIONS=true`).
2. Whole-branch `superpowers:requesting-code-review` (`pro`) + `/egm:egm-drift-report docs/designs/` (`0` Blockers, `0` Majors) + SonarQube MCP check (`search_my_sonarqube_projects`).
3. Live Chrome DevTools `browser` E2E on `rika ui --port 0` (verifying `.swarm-attempt-trail` badges + `#swarm-attempts-list` `error_detail`, terminal failover fault + `INTERRUPTED` non-leakage, `syncHealthButtons()` during live Swarm, XSS escaping, `0` app JS/CSP/4xx/5xx errors).
4. Live 3-CLI parallel `rika swarm start` dogfood check (verifying parallel `worktree_lock`, clean `promote`/`clean`, and any failed-attempt `error_detail` diagnostics in `rika swarm status` & `.rika/SWARM_BOARD.md`), update `docs/CHECKPOINTS.md`, and push/tag `v0.8.0` after explicit human sign-off.
