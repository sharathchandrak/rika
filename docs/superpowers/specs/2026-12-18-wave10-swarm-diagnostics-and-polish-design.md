# Wave 10 (`v0.8.0`) Design Spec — Swarm Failure Diagnostics, Worktree Concurrency & Telemetry Hardening, and Wave 9 Polish

**Date:** 2026-12-18  
**Target Release:** `v0.8.0`  
**Baseline:** `ce2c2db` (`v0.7.0`, `390/390` tests passing under `-W error`)  
**Authoritative References:** [AGENTS.md](../../../AGENTS.md), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (advances to Rev 1.8), [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md), [ROADMAP.md](../../ROADMAP.md), [LIFECYCLE_GATES.md](../../LIFECYCLE_GATES.md), and [2026-12-18_WAVE9_DRIFT_REPORT.md](../../designs/2026-12-18_WAVE9_DRIFT_REPORT.md)

---

## 1. Intent, Domain Context & Why Now

### Domain Glossary (Key Rika Concepts)
- **Swarm (`rika swarm`, `src/rika/swarm.py`):** Bounded multi-CLI autonomous orchestrator loop (`_SwarmRuntime`) where a `READ_ONLY` **Orchestrator** plans a task DAG on an out-of-tree `integration` branch (`rika/swarm/<run_id>/integration`), parallel **Workers** (`agy`, `codex`, `claude`) implement tasks in `WORKTREE_WRITE` isolated git worktrees (`t<task_id>_a<attempt_no>`), **Tier 1** runs deterministic checks (`[bakeoff].lint_cmd` / `test_cmd`), and **Tier 2** runs a `READ_ONLY` cross-CLI **Verifier** before merging onto `integration` under `merge_lock`.
- **DB-First Teardown & `reconcile_swarm_git_recovery()`:** On abort/pause/cancel/crash, Rika persists terminal SQLite state (`INTERRUPTED`/`CANCELLED`/`PAUSED`) within a `0.25s` worker-drain / `0.40s` teardown slice before running best-effort git worktree cleanup.
- **Room Lease (`leases`, `LeaseError`, `leaseActive`):** Advisory SQLite domain mutex ensuring only one mutating command writes `.rika/` / `state.sqlite` at a time.
- **State Contracts:** `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys: `run`, `tasks`, `controls`, `attempts`, `board_md`), `rika mcp` (`5` read-only tools), and `rika ui` (`6` `role="tab"` tabs, `textContent`-only DOM, strict CSP).

### Why Wave 10 Now
Wave 9 (`v0.7.0`) delivered parallel multi-CLI Swarm execution, fair least-used scheduling, zero-token health recovery, and role-locked Chibi Mecha Workshop Bot choreography. During the live `v0.7.0` `strkit` 3-CLI dogfood (`run 20261218T144804Z-689c06`), the run completed `4/4` modules (`140` passing unit tests), **but exposed three operational blind spots and polish gaps**:

1. **Disappearing Attempt Failure History:** Attempt #1 (`agy`, 11s) and Attempt #2 (`codex`, 19s) both ended `outcome=ERROR`, `tier1_status=SKIPPED` before succeeding on retries, and Task #4 (`truncate-module`, `worker=agy`) had zero attempt rows after a pre-attempt setup failure (leading the Orchestrator to cancel `#4` and spawn `truncate-module-v2`). Today, `swarm_task_attempts` lacks an `error_detail` column, so `swarm.py` writes worker/setup errors only into `swarm_tasks.last_feedback`—which later retries overwrite. Neither `.rika/SWARM_BOARD.md`, the Orchestrator's replanning prompt, `rika swarm status`, `#swarm-attempts-list`, nor Swarm task cards in `rika ui` expose per-attempt failure causes.
2. **Unlocked Concurrent Git Worktree Operations & Live Telemetry Bugs:** `_SwarmRuntime._run_task_pipeline()` currently runs synchronous `git rev-parse` and `git worktree add` (`10s` timeout) before `create_swarm_attempt()` and runs `remove_worktree_entry` + `git worktree prune` in `finally:` without an async lock—allowing parallel Windows workers to contend on `.git/worktrees`. In addition, a Wave 10 live 3-CLI `WORKTREE_WRITE` diagnostic probe (`agy 1.6.0` OK `84.6s`, `codex 0.177.4` OK `41.4s`, `claude 2.1.348` OK `56.0s`) confirmed all three CLIs edit worktrees cleanly while surfacing two live adapter telemetry bugs:
   - `codex.py` classifies `file_change` items as `activity="reading"` instead of `"coding"`.
   - `base.py` emits repeated empty `text=""` `delta=true` NDJSON/SSE events while `StreamingSecretRedactor.feed()` buffers incomplete lines.
3. **Wave 9 Deferred Polish, Test & Doc Cleanup:** Wave 9 (`v0.7.0`) deferred `app.js:4752` terminal failover-orchestrator fault detail preservation, `syncHealthButtons()` guards, `_effective_worker_agents()` extraction, deferred unit/UI edge assertions, Windows timing-test stabilization checks, and `10` minor documentation nits logged in `2026-12-18_WAVE9_DRIFT_REPORT.md`.

Wave 10 (`v0.8.0`) is a **dedicated hardening, failure-visibility, and polish wave** clearing every known failure, diagnostic blind spot, and deferred item before starting any new Roadmap §7 feature track.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Permanent Per-Attempt Forensic Diagnostics:** Persist secret-redacted `error_detail` on every non-`OK` `swarm_task_attempts` row (including pre-attempt setup failures and crash/startup recovery), and expose compact, bounded attempt trails and failure details in `.rika/SWARM_BOARD.md` (including Orchestrator replanning prompts), `rika swarm status [--json]`, `#swarm-attempts-list`, and `rika ui` Swarm task cards.
2. **Worktree Concurrency & Telemetry Hardening:** Serialize `_SwarmRuntime` git worktree add/remove/prune operations off the event loop under a dedicated async `worktree_lock` (strictly disjoint from `merge_lock`, preserving the `0.25s`/`0.40s` DB-first teardown SLA, and cleaning orphaned `t*_a*` branches in `reconcile_swarm_git_recovery`), extract `_effective_worker_agents()`, fix `codex.py` `file_change` activity mapping, and suppress redundant empty-text `delta=true` spam in `base.py`.
3. **Complete Wave 9 Polish, Test & Doc Sweep:** Fix all deferred `app.js` UI polish items, add all deferred Wave 9 test assertions plus Wave 10 regression tests, stabilize the two Wave 8 Windows timing-sensitive tests (`tests/test_orchestrator.py:1292` and `tests/test_swarm.py:1243`), and resolve all `10` minor nits from `2026-12-18_WAVE9_DRIFT_REPORT.md` (advancing `RIKA_ARCHITECTURE_SPEC.md` to Rev 1.8 and bumping package version to `0.8.0`).

### Non-Goals
- Roadmap §7 structural tracks (`rika[ui]` extra/wheel split, optional BYOK Python SDK adapters, Rust core rewrite evaluation).
- SonarQube Cloud onboarding (deferred low-priority maintenance item).
- Changing `ClaudeAdapter.reported_model` (remains `None`; avoids brittle `modelUsage` key heuristics).
- Adding a 7th UI tab (strictly preserves the `6` `role="tab"` workspace tabs) or adding Python runtime dependencies (strictly preserves `7` runtime dependencies).

### Anti-Goals
- Overloading `tier1_summary` or `tier2_summary` with pre-Tier-1 worker/bootstrap/worktree errors.
- Storing unredacted secrets, full stack traces, or unbounded logs inside `error_detail` or `.rika/SWARM_BOARD.md`.
- Breaking invariant contracts: `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), or `rika mcp` (`5` read-only tools).
- Introducing `innerHTML`, `eval`, inline `<script>`/`on*`/`style=`, `.style.` mutations, SVG `<defs>`, or background auto-polling timers in `rika ui`.

---

## 3. Approaches Considered & Selected

1. **Approach 1 — Full Forensic Diagnostics + Worktree Hardening + Complete Wave 9 Polish:** Add `swarm_task_attempts.error_detail`, capture pre-attempt failures, expose trails in Board/CLI/UI, add async `worktree_lock`, extract `_effective_worker_agents()`, fix all Wave 9 deferred UI/test/doc items.
2. **Approach 2 — Live 3-CLI Probe First, Then Approach 1 *(Selected)*:** Run a bounded sequential live `WORKTREE_WRITE` probe across `agy 1.6.0`, `codex 0.177.4`, and `claude 2.1.348` first to verify live adapter health and uncover any CLI regressions before locking the Wave 10 design, then fold findings into Approach 1.
   - *Why Selected:* The live probe confirmed all 3 CLIs execute `WORKTREE_WRITE` cleanly (`agy 1.6.0` `84.6s`, `codex 0.177.4` `41.4s`, `claude 2.1.348` `56.0s`) and uncovered two real telemetry bugs (`codex.py` `file_change` -> `"reading"` and `base.py` blank `delta=true` event spam) fixed alongside the `strkit` dogfood diagnostics.
3. **Approach 3 — Zero-DDL Minimal Polish:** Skip `swarm_task_attempts.error_detail` and derive errors only from `swarm_tasks.last_feedback` or ephemeral `.ndjson` stream logs.
   - *Why Rejected:* Retries still overwrite `last_feedback`, and `rika swarm clean` prunes stream logs, leaving the core diagnostic blind spot unresolved.

---

## 4. Detailed Architecture & Design

### Pillar 1 — Per-Attempt Forensic Diagnostics (SQLite, Swarm, Board, CLI, UI)

#### 4.1 SQLite Schema, Migration & Read/Write API (`src/rika/db.py`)
1. **DDL & Migration:**
   - Add `error_detail TEXT` to `swarm_task_attempts` in `_SWARM_SCHEMA_STATEMENTS` (`worktree_path TEXT` is already nullable in SQLite DDL).
   - Extend `_SWARM_TASK_ATTEMPTS_MIGRATIONS` to:
     ```python
     _SWARM_TASK_ATTEMPTS_MIGRATIONS: tuple[tuple[str, str], ...] = (
         ("tier1_failures_json", "TEXT"),
         ("error_detail", "TEXT"),
     )
     ```
     Uses the existing rollback-safe `_ensure_table_columns()` `ALTER TABLE` migration inside `_ensure_schema_migrations()`.
2. **Read-Only Backward Compatibility (`_decode_swarm_attempt_row`):**
   - Add `data.setdefault("error_detail", None)` so unmigrated `v0.5`–`v0.7` databases opened through `ReadOnlyDatabase` (`?mode=ro`) never raise `KeyError` and consistently expose `"error_detail": None`.
   - `read_swarm_state()` preserves its invariant **5-key** top-level contract (`run, tasks, controls, attempts, board_md`); each attempt dict in `attempts` gains `"error_detail": str | None`, redacted recursively via `_redact_swarm_value()` in `queries.py`.
3. **Shared Error Normalization & Write API (`finish_swarm_attempt`, `create_failed_swarm_attempt`, Crash Recovery):**
   - Add one self-contained Layer 0 helper `_normalize_error_detail(value: str | None, *, max_chars: int = 1500) -> str | None` in `db.py` (stripping whitespace, returning `None` if empty, applying `_redact_text()`, and slicing cleanly to `max_chars`—keeping `db.py` strictly decoupled from Layer 1 `worktrees.py`).
   - **Invariant on `outcome == "OK"`:** `Database.finish_swarm_attempt(..., error_detail: str | None = None)` forces `error_detail = NULL` whenever `outcome == "OK"` regardless of caller input; for all other outcomes, when `error_detail is not None`, it normalizes/redacts/bounds via `_normalize_error_detail(error_detail)` before storing. `Database.finalize_swarm_task_merge()` (`db.py:3296`) also explicitly sets `error_detail = NULL` on merge completion.
   - **Pre-Attempt Synthetic Rows (`Database.create_failed_swarm_attempt`):** Add `Database.create_failed_swarm_attempt(*, task_id: int, run_id: str, worker_agent: str, start_commit: str = "", error_detail: str, outcome: str = "ERROR", tier1_status: str = "SKIPPED", worktree_path: str | None = None, tier1_checks_configured: bool = False, attempt_no: int | None = None, lease_token: str, room_id: str = "default") -> int`. Inside `_write_tx(lease_token=lease_token, room_id=room_id)` (`BEGIN IMMEDIATE`), when `attempt_no is None` it computes `COALESCE(MAX(attempt_no), 0) + 1` atomically filtered by `WHERE run_id = ? AND task_id = ?`, normalizes/redacts/bounds `error_detail`, and inserts a completed (`finished_at = started_at`) row with `worktree_path=worktree_path` (`None` allowed).
   - **Unified Startup & Abort Attempt Interruption (`_sql_interrupt_running_attempts`):** Extract one shared SQL helper `_sql_interrupt_running_attempts(conn, *, run_id: str | None, room_id: str | None, reason: str, now_str: str) -> int` in `db.py` setting `outcome = 'INTERRUPTED', finished_at = COALESCE(finished_at, ?), error_detail = COALESCE(error_detail, ?)` with `_normalize_error_detail(reason)` on `RUNNING` rows. Call it from **both**:
     - `Database.reconcile_startup_recovery()` (`db.py:2742-2753`) with `reason="Interrupted by process exit / crash recovery"`, and
     - `Database.recover_aborted_swarm_run()` (`db.py:3664-3672`) with `reason=stop_reason`.

#### 4.2 Swarm Failure Capture (`src/rika/swarm.py`)
1. **Shared Bounding Call:** Reuse `worktrees.bound_summary(detail.strip(), max_chars=self.cfg.budgets.swarm_feedback_max_chars)` (when non-empty, else `None`) in `swarm.py` rather than reinventing a second truncation/redaction helper.
2. **Thread `error_detail` Through Every Non-`OK` Attempt Path:**
   - Extend `_finish_attempt_and_requeue_or_unfinished(..., error_detail: str | None = None)` to default `error_detail` to `feedback` when omitted, bound via `worktrees.bound_summary`, and pass into `self.db.finish_swarm_attempt(...)`.
   - Pass explicit bounded `error_detail` on every direct `finish_swarm_attempt()` call for non-`OK` outcomes:
     - Pre-turn cooldown detected inside `cli_semaphores` (`outcome="RATE_LIMITED"`, `error_detail=f"Worker '{worker_agent}' entered cooldown before turn start"`).
     - Worker turn `RATE_LIMITED` (`outcome="RATE_LIMITED"`, `error_detail=f"Worker '{worker_agent}' hit 429 RATE_LIMITED" + (f": {turn_res.stderr_snippet}" if turn_res.stderr_snippet else "")`).
     - Worker `ERROR` / `TIMEOUT` (`outcome=outcome`, `error_detail=f"Worker '{worker_agent}' {outcome}: {turn_err}"`).
     - Bootstrap failure (`outcome="ERROR"`, `error_detail=bs_summary`).
     - Diff validation failure (`outcome="REDO"` -> `raw_err`; `[SCOPE_ESCALATION]` `outcome="UNFINISHED"` -> `fb`).
     - Step B trial-rebase `CONFLICT` (`outcome="CONFLICT"`, `error_detail=conflict_msg`).
     - Tier 1 `FAILED` (`outcome="UNFINISHED"` escalation -> `fb`; `outcome="REDO"` -> `fb`).
     - Tier 2 verifier loop returned `None` (`outcome="INTERRUPTED"`, `error_detail=self.limit_interrupted_reason or "All eligible verifiers failed or interrupted"`).
     - Tier 2 `REDO` / `INVALID` / `UNFINISHED` (`error_detail=fb`).
     - Phase 1 post-rebase `CONFLICT` or `[POST_REBASE_RETEST]` `REDO`, and Phase 2 `merge --ff-only` `CONFLICT` (`error_detail=conflict_msg` / `fb`).
     - Budget cap (`_reserve_llm_turn` failure: `outcome="INTERRUPTED"`, `error_detail=budget_reason`).
     - Internal worker pipeline exception (`outcome="ERROR"`, `error_detail=f"Internal worker pipeline error: {exc}"`).
     - Coordinator abort/cancel paths (`_abort_and_finalize()` at `swarm.py:3508`, `_finalize_interrupted()` at `swarm.py:3573`, `_apply_cancel_to_db()` at `swarm.py:1846`, and `_recover_aborted_coordinator_state()` lease-held branch at `swarm.py:5856`): each passes bounded `error_detail` into `finish_swarm_attempt(..., outcome="INTERRUPTED", error_detail=...)` (`"Paused immediately by user"`, `reason`, `"Cancelled by user"`, or `reason`).
3. **Pre-Attempt Setup Failure Persistence (`_run_task_pipeline`):**
   - Store `self.run_base_commit = str(run.get("base_commit") or "")` in `_SwarmRuntime.__init__()` (`swarm.py:2997`).
   - Initialize `attempt_no: int | None = None`, `start_commit: str | None = None`, and `wt_add_started = False` before `try:` in `_run_task_pipeline()`.
   - In `except Exception as exc:`, when `attempt_id is None` and `self.abort_mode is None and not self._aborted_cleanup`:
     - Call `self.db.create_failed_swarm_attempt(task_id=task_id, run_id=self.run_id, worker_agent=worker_agent, start_commit=start_commit or self.run_base_commit, error_detail=f"Pre-attempt worker setup failed: {exc}", lease_token=self.lease_token)` (catching `sqlite3.Error` best-effort so `_requeue_or_unfinished_task()` still executes; re-raising `LeaseError`).
     - Leave `attempt_id` as `None` so `finally:` still deletes any partial `created_worker_branch` / `worker_wt`! Note: `retry_count` continues to increment solely via `_requeue_or_unfinished_task()`.

#### 4.3 Shared Trail Formatting, `.rika/SWARM_BOARD.md` & Orchestrator Prompt (`src/rika/swarm.py`)
1. **Shared Attempt Trail Formatter (`worktrees.py` or `swarm.py`):**
   - Extract one small pure helper (e.g., `worktrees.format_attempt_trail(task_attempts, *, max_attempts=4, max_error_chars=160, max_errors=3)`) returning `(has_non_ok: bool, trail_str: str, error_lines: list[tuple[int, str, str, str]])`:
     - Visibility predicate (unified across Board, CLI, and UI): `has_non_ok = any(str(att.get("outcome") or "").upper() not in ("OK", "RUNNING") for att in task_attempts)`.
     - Chronological `(attempt_no ASC, id ASC)` trail string, e.g. `#1 agy=ERROR -> #2 codex=OK` (if `len(task_attempts) > max_attempts`, prefix `... -> ` and keep the latest `max_attempts`).
     - Failed attempts (chronological, capped to the latest `max_errors`) with non-empty `error_detail`, normalized to single-line whitespace, secret-redacted via `redact_secrets()`, and truncated to `max_error_chars` (`160`, `...` suffix).
2. **`render_swarm_board_md()` & Both Callers (`_write_swarm_board` + `_run_orchestrator_cycle`):**
   - Update `render_swarm_board_md(repo_root, run, tasks, *, attempts: list[dict[str, Any]] | None = None, max_chars: int = 6000) -> str` (`attempts=None` keeps existing direct callers/tests backward-compatible).
   - Pass `attempts=db.list_swarm_task_attempts(run_id)` from **both** `_write_swarm_board()` (`swarm.py:1044`) **and** `_run_orchestrator_cycle()` (`swarm.py:3745`) so both `.rika/SWARM_BOARD.md` and Cycle `>= 1` Orchestrator prompts see exact per-attempt failures.
   - For each task with `has_non_ok`:
     - Append `  - attempts: <trail_str>`
     - Take the latest failed attempt's single-line error `(att_no, worker, outcome, err_line)`; compare full normalized `att["error_detail"]` against full normalized `task.get("last_feedback")` **before** truncation (`200` / `160` chars), and if different/not already represented, append `  - last_error: #<att_no> (<worker>): <err_line>`.
   - Existing per-task `max_chars` budget loop ensures total `.rika/SWARM_BOARD.md` output stays strictly `<= max_chars`.

#### 4.4 CLI `rika swarm status [--json]` (`src/rika/cli.py`)
- `--json` outputs `read_swarm_state()` directly, automatically exposing `"error_detail"` on every entry in `state["attempts"]`.
- In `_echo_swarm_status(state)`:
  - Group `state.get("attempts") or []` by `task_id` and call the shared formatter (`max_attempts=4, max_error_chars=160, max_errors=3`).
  - Whenever `has_non_ok` is true, print below that task line:
    - `    attempts: #1 agy=ERROR -> #2 codex=OK`
    - For each of the up to 3 latest failed attempts (in chronological order):
      `    error #<att_no> (<worker>, <outcome>): <err_line>`
  - Tasks whose attempts are exclusively `OK` or `RUNNING` keep their exact existing 1-line output.

#### 4.5 Web UI Task Cards & `#swarm-attempts-list` (`src/rika/static/app.js`, `src/rika/static/styles.css`)
1. **Task Cards (`buildSwarmTaskRow` / `updateSwarmTaskRow`, `app.js:5260-5445`):**
   - Add a `.swarm-attempt-trail.hidden` `div` after `fbEl` inside `.swarm-task-card`, stored at `li._swarmTaskRefs.attemptTrailEl`.
   - Filter `attempts` for `Number(att.task_id) === Number(task.id)` sorted chronologically (`attempt_no ASC, id ASC`).
   - Unified visibility predicate: show `.swarm-attempt-trail` iff `taskAttempts` contains at least one attempt with `outcome` not in `("OK", "RUNNING")`. Otherwise clear it and add `.hidden`.
   - Build children exclusively via `document.createElement` + `textContent` (zero `innerHTML`, zero `.style.`):
     - `.swarm-attempt-pills` row of compact badges: `#<attempt_no> <worker_agent>: <outcome>`, reusing existing **`statusBadgeVariant(outcome)`** (`app.js:253-297`) so task cards and `#swarm-attempts-list` match identically.
     - Up to the latest `3` failed attempts (in chronological order) with non-empty `error_detail` rendered as `.swarm-attempt-error` lines (`#<attempt_no> (<worker_agent>): <single-line text <= 220 chars>`). Deduplicate against `task.last_feedback` *before* truncation: skip only if `taskAttempts.length === 1` and normalized full `att.error_detail` equals normalized full `task.last_feedback`.
2. **Attempts List (`renderSwarmPanel`, `app.js:5539-5639`):**
   - Inside `#swarm-attempts-list` row rendering (`app.js:5608-5617`), if `att.error_detail` is a non-empty string, render it in a `.list-item-error` `div` (bounded `<= 220` chars single-line via `textContent`), so `outcome=ERROR`, `tier1_status=SKIPPED` attempts display their exact failure reason in the Attempts list too.
3. **Styling (`src/rika/static/styles.css`):**
   - Add `.swarm-attempt-trail`, `.swarm-attempt-pills`, and `.swarm-attempt-error` rules reusing `var(--mono)` / `var(--muted)` / `#fca5a5` tokens strictly **above** the final `.hidden { display: none; }` utility rule (`styles.css:2344`).

---

### Pillar 2 — Worktree Concurrency & Adapter Telemetry Hardening

#### 4.6 Dedicated Async `worktree_lock` & Teardown-Safe Cleanup (`src/rika/swarm.py`)
- Add `self.worktree_lock = asyncio.Lock()` in `_SwarmRuntime.__init__()`.
- **Lock Ordering Invariant (Deadlock-Free):** `self.merge_lock` and `self.worktree_lock` are **strictly disjoint and never nested**.
- **Async Setup & Worker Worktree Creation (`_run_task_pipeline`):**
  - Convert `git rev-parse --verify HEAD` (`swarm.py:4869`) to `await worktrees.run_git_async(self.integration_wt, ["rev-parse", "--verify", "HEAD"], timeout=5.0)`.
  - Track `wt_add_started = False`. Check `if self._is_teardown_active(): return` before `async with self.worktree_lock:`; inside `async with self.worktree_lock:`, guard with `if not self._is_teardown_active():`, set `wt_add_started = True` and `created_worker_branch = worker_branch`, and run `await worktrees.run_git_async(self.repo_root, ["worktree", "add", "-b", worker_branch, str(worker_wt), start_commit], timeout=30.0)` (lifting the tight `10.0s` timeout to `30.0s` and serializing `.git/worktrees` mutations across concurrent workers). Check returncode cleanly.
- **Cancellation-Safe Worker Worktree Cleanup (`_run_task_pipeline` `finally:`):**
  - Release `_release_cli_count()` and `_release_slot()` **synchronously at the very top of `finally:`** before any `await`.
  - **Never use `return` inside `finally:`** (so active `asyncio.CancelledError` and `LeaseError` propagate intact). Instead, guard cleanup with `if wt_add_started and worker_wt is not None and not self._is_teardown_active():` — when `_is_teardown_active()` is `True`, skip per-worker `finally:` git cleanup altogether (zero blocking of the `0.25s` worker drain and zero detached `to_thread` git threads racing `reconcile_swarm_git_recovery()`!).
  - Inside that non-teardown `if` block, acquire `async with self.worktree_lock:`, re-check `if not self._is_teardown_active():`, and inside `try ... except (worktrees.WorktreeOpError, SwarmError, OSError): pass` run **cancellable** `worktrees.run_git_async(..., timeout=15.0)` for `["worktree", "remove", "--force", str(worker_wt)]` (checking `is_link_or_junction(worker_wt)` to unlink safely *before* calling git remove, and again before `shutil.rmtree(..., ignore_errors=True)` fallback if the directory lingers), `["worktree", "prune"]`, and (when `attempt_id is None and created_worker_branch is not None`) `["branch", "-D", created_worker_branch]` (ignoring not-found errors). Because `run_git_async` reaps its subprocess via Job Object / PGID on `CancelledError`/timeout, the lock is never released while a child process is still mutating `.git/worktrees`.
- **Orphan Branch Cleanup in `reconcile_swarm_git_recovery()` (`src/rika/swarm.py:1187-1259`):**
  - After removing `t*_a*` worktree directories and pruning, list `rika/swarm/{run_id}/t*` branches (`git for-each-ref --format=%(refname:short) refs/heads/rika/swarm/{run_id}/`) and delete (`branch -D`, ignoring integration branch and not-found errors) any branch whose suffix matches `_TASK_WT_DIR_RE` (`t<id>_a<no>`) for a removed/missing/interrupted worktree so pre-attempt teardown/abort cannot leak a branch that blocks `resume_swarm`.

#### 4.7 Extract `_effective_worker_agents()` (`src/rika/swarm.py`)
- Add `_SwarmRuntime._effective_worker_agents(self) -> list[str]`:
  ```python
  def _effective_worker_agents(self) -> list[str]:
      enabled = [name for name, prof in self.cfg.agents.items() if prof.enabled]
      if not enabled:
          return []
      return [name for name in enabled if name not in self.run_excluded_workers] or enabled
  ```
- Replace the 3 duplicated inline blocks at `swarm.py:4056-4061`, `5524-5527`, and `5673-5676`.

#### 4.8 Adapter Telemetry Fixes (`src/rika/adapters/codex.py`, `src/rika/adapters/base.py`)
1. **`codex.py` `file_change` Classification:**
   - In `_CodexTurnParser.on_stdout_events()` (`codex.py:75-109`), handle `itype == "file_change"` explicitly alongside `"agent_message"` and `"command_execution"`:
     - When `mode == "WORKTREE_WRITE"`: `kind = "tool"`, `activity = "coding"`, `detail = "file_change"`, `sub_activity = "edit"`.
     - When `mode == "READ_ONLY"`: `kind = "tool"`, `activity = "reading"`, `detail = "file_change"`, `sub_activity = "read"`.
2. **`base.py` Blank `delta=true` Suppression:**
   - Inside `CliAdapterBase.run_turn()` (`base.py:581-621`), maintain `last_delta_sig: tuple[ActivityState | None, str | None, str | None] | None = None` alongside `delta_redactor`.
   - Inside the inner `_emit(...)` closure when `is_delta` is `True`:
     - Feed `delta_redactor` as before.
     - Compute `sig = (activity, detail, sub_activity)`.
     - If `redacted_delta == ""`: only write an event if `activity is not None and sig != last_delta_sig`; otherwise `return` from the inner `_emit(...)` closure without writing an empty-text line (`run_turn()` continues normally!).
     - Whenever an `is_delta` event is written, update `last_delta_sig = sig`.
     - Whenever `_flush_delta_redactor()` or a non-delta `_emit(...)` writes an event, reset `last_delta_sig = None` so subsequent delta phases still emit their initial activity transition cleanly.

---

### Pillar 3 — Wave 9 Deferred UI Polish, Tests & Doc/Drift Sweep

#### 4.9 Wave 9 Deferred UI Polish (`src/rika/static/app.js`)
1. **`isSwarmRunLive(run)` Helper & `applySwarmState()` Sync (`app.js`):**
   - Define `isSwarmRunLive(run)` returning `Boolean(run && (st === "RUNNING" || st === "PAUSING"))` (where `st = String(run.status || "").toUpperCase()`), reusing it in `renderRoomState()`, `syncHealthButtons()`, and `reprobeAgentHealth()`.
   - Call `syncHealthButtons()` inside `applySwarmState()` (`app.js:5641-5665`) so SSE `event: swarm` transitions immediately update health button lockouts.
2. **Terminal Failover-Orchestrator Fault Detail & Tie-Break (`app.js:4454-4470, 4751-4755`):**
   - Note: `applySwarmState()` clears `swarmActivity` whenever `run.id` changes (`app.js:5647-5654`), scoping telemetry to the active/latest run.
   - Extend `findActiveOrchestratorTelemetryAgent(preferredAgent)`:
     - Pass 1: find an active (`!rec.settled`) orchestrator record, preferring `preferredAgent` if present.
     - Pass 2: if `preferredAgent` has a non-fault settled record (`settledReason !== "fault"`), prefer `preferredAgent` over a stale fault from an earlier failover cycle (e.g., `INTERRUPTED` due to `max_cycles`); otherwise prefer `preferredAgent` among `settledReason === "fault"` records before falling back to any other orchestrator agent's fault record.
   - In `renderSwarmTopology()`:
     - When `isLiveRun` OR `runStatus === "FAILED" || runStatus === "INTERRUPTED"`, resolve `orchAgent = findActiveOrchestratorTelemetryAgent(baseOrchAgent) || baseOrchAgent` so a backup CLI's terminal fault detail is preserved on the `ORCHESTRATOR` card. For non-fault terminal states (`COMPLETED`, `PAUSED`, `CANCELLED`, `IDLE`), keep `orchAgent = baseOrchAgent`.
3. **Primary-Agent Fault Tie-Break in `findLiveVerifierEntry()` (`app.js:4472-4511`):**
   - In Pass 2 (`settledReason === "fault"`), prefer a record whose `vt.verifier_agent && rec.agentName === String(vt.verifier_agent)` before falling back to any other verifier fault record for `vt.id`.
4. **`syncHealthButtons()`, `renderAgents()` Rebuild, & `reprobeAgentHealth()` Guard (`app.js:1501-1545, 2072-2080, 6244-6260`):**
   - In `syncHealthButtons()`, compute `hasSaving = Object.keys(savingAgents).length > 0` and `swarmLive = isSwarmRunLive(lastSwarmState && lastSwarmState.run)`.
   - Disable `#check-health-btn` and `.agent-reprobe-btn` whenever `hasSaving` or `swarmLive` (in addition to `healthCheckInFlight`, `hasReprobing`/`isReprobing`, `isSaving`, `actionInFlight`, `swarmConfigInFlight`, `leaseActive`).
   - Call `syncHealthButtons()` at the end of `renderAgents()`'s rebuild branch (`app.js:2072-2080`).
   - Also reject early in `reprobeAgentHealth()` (`app.js:6244`) if `Object.keys(savingAgents).length > 0` or `isSwarmRunLive(lastSwarmState && lastSwarmState.run)`.
5. **`#swarm-config-btn` Empty-Input Validation (`app.js:6995-7031`):**
   - Drop the unnecessary `&& lastSwarmConfig` check inside `status === "empty" && swarmConfigDirty` so clearing `#swarm-max-workers` or `#swarm-per-cli-cap` always validates cleanly even before `fetchSwarmConfig` finishes.
6. **Non-Live (`PAUSED`) Empty-Detail Fallback (`app.js:4513-4605, 4890-4896`):**
   - Extract `const runStatus = String((emptyCtx && emptyCtx.runStatus) || "IDLE").toUpperCase()` at the top of `updateSwarmWorkerCard()`.
   - When `!isLiveRun` and `runStatus === "PAUSED"`, pass `"Paused on #" + tidStr` as the fallback detail to `resolveSwarmRoleActivity(...)`, and use `"Paused verifying #..."` in `renderSwarmTopology()` when `runStatus === "PAUSED"` and no live verifier telemetry detail exists.

#### 4.10 Deferred, Stabilized & New Tests
- **`tests/test_db.py`:**
  - `swarm_task_attempts.error_detail` DDL, legacy pre-Wave-10 rollback-safe `ALTER TABLE` migration, `ReadOnlyDatabase` unmigrated fallback (`error_detail=None`), `create_failed_swarm_attempt` atomic `attempt_no` + redaction + `worktree_path=None`, `finish_swarm_attempt` `OK` clearing `error_detail = NULL` & empty-string normalization, `finalize_swarm_task_merge` clearing `error_detail = NULL`, and shared `_sql_interrupt_running_attempts` across `reconcile_startup_recovery()` and `recover_aborted_swarm_run()`.
  - Wave 9 deferred `list_dirty_agent_names` assertions: expired `cooldown_until` included, `last_error`-only dirty row included even with `status='READY'`, and missing `agent_health` table returning `[]`.
- **`tests/test_adapters.py`:**
  - `codex` `file_change` emitting `activity="coding", sub_activity="edit"` in `WORKTREE_WRITE` and `activity="reading", sub_activity="read"` in `READ_ONLY`.
  - `base.py` suppressing duplicate `text=""` `delta=true` events while preserving initial activity-transition emission, post-non-delta `last_delta_sig` reset, and normal turn completion.
- **`tests/test_swarm.py`:**
  - `error_detail` persistence across retry (`Attempt #1 ERROR` + `Attempt #2 OK` preserves `#1`'s `error_detail`), `bootstrap_cmd`, diff validation, trial-rebase `CONFLICT`, Tier 1, Tier 2 `REDO`/`INVALID`, abort/cancel paths, and pre-attempt `git worktree add` failure creating a synthetic attempt row.
  - Concurrent `worktree_lock` serialization test verifying parallel workers never call `git worktree add`/`remove` concurrently, normal-mode `finally:` cleanup uses cancellable `run_git_async` without blocking teardown when `_is_teardown_active()`, `reconcile_swarm_git_recovery` deletes orphaned `t*_a*` branches, and `_effective_worker_agents()` works cleanly.
  - `render_swarm_board_md()` attempt trail and `last_error` bounded rendering (respecting `max_chars`, pre-truncation deduplication, secret redaction, and `attempts=None` backward compatibility), plus `_run_orchestrator_cycle()` passing `attempts`.
  - **Wave 8 Timing Flake Stabilization Check:** Stabilize `tests/test_swarm.py:1243` (`test_swarm_crash_cancel_start_rollback_and_pausing_resume_race`) and `tests/test_orchestrator.py:1292` (`test_deadline_kill_attribution_and_mid_round_disabled_agent_completion`):
    - In `test_orchestrator.py:1292`, raise `round_timeout_sec` from `1` to `3` (still well below `straggler_grace_sec = 30` and `fake_claude`'s `time.sleep(30)`), eliminating false timeouts when spawning 3 Python processes concurrently under full-suite Windows CPU load without weakening deadline attribution.
    - In `test_swarm.py:1243`, verify/harden subprocess readiness and git teardown timing headroom cleanly without relaxing any assertion.
- **`tests/test_ui_server.py`:**
  - Wave 9 deferred `POST /api/agents/{name}/health-check` forwarded `agent_name`, `404` unknown agent, `409` active lease checks, and `GET /api/swarm` exposing redacted `error_detail`.
- **`tests/test_cli.py`:**
  - Wave 9 deferred read-only `rika swarm config` & `--no-test-parallel` tests, plus `rika swarm status` printing compact `attempts:` / `error #N (...)` lines (redacted, bounded to latest 3 failed attempts) and `--json` exposing `error_detail`.
- **`tests/test_ui_static.py`:**
  - Wave 9 deferred assertions: bulk partial-failure health toast, `fetchState`-before-`fetchSwarmConfig` startup ordering, primary-agent fault tie-breaks, `PAUSED` fallback captions, `syncHealthButtons` `savingAgents` + `isSwarmRunLive` + `applySwarmState()` + `renderAgents()` rebuild lockout, and `#swarm-config-btn` dirty empty validation without `lastSwarmConfig`.
  - Wave 10 assertions: terminal failover-orchestrator fault detail preserved when `!isLiveRun` (without leaking on non-fault `INTERRUPTED`), `.swarm-attempt-trail` + `#swarm-attempts-list` `error_detail` rendering (reusing `statusBadgeVariant`), pre-truncation deduplication, and literal XSS escaping (`<img ...>`, `<script>`).

#### 4.11 Documentation, Spec Rev 1.8 & `v0.8.0` Packaging Sweep
Resolve **all 10** minor nits logged in `2026-12-18_WAVE9_DRIFT_REPORT.md` plus Wave 10 updates:
1. `docs/designs/ADAPTER_NOTES.md`: update `Scope:` header to `Wave 0..Wave 10 (2026-12-18)` and record Wave 10 live `WORKTREE_WRITE` verification (`agy 1.6.0`, `codex-cli 0.177.4` `file_change`, `claude 2.1.348`) and `base.py` delta-spam fix.
2. `src/rika/skills/rika/SKILL.md`: include `config` in Rule 2 (`rika swarm <subcommand>`), document `[--edit]` on `rika lock`, `[--description TEXT]` / `[--task-key KEY]` on `rika swarm inject`, active-swarm `swarm_*` log guard on `rika clean [--all]`, and `error_detail` attempt diagnostics on `rika swarm status [--json]` (keeping `< 500` lines).
3. `README.md`: update `4 purely additive tables` -> `5 purely additive tables` (`swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`, `domain_memories`), and `POST`/`PATCH` -> `POST`/`PUT`/`PATCH`/`DELETE` CSRF + `GET /api/stream` CSWSH checks.
4. `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.8):
   - Document `swarm_task_attempts.error_detail` (DDL + migration + read-only default + `OK` invariant + crash recovery), `worktree_lock` (disjoint from `merge_lock` + orphan branch cleanup), `codex.py` `file_change` + `base.py` delta suppression, and UI `.swarm-attempt-trail` / `#swarm-attempts-list`.
   - Clear all 4 carried-forward spec shorthand nits: explicit backtick rejection in `allowed_paths`, `RIKA:BRIEF` accepting any non-empty brief field, `.worktrees/` `.gitignore` defense-in-depth note alongside `worktree_root` containment, and `NOT NULL` on the 5 `CHECK`-constrained `swarm_*` columns + `idx_domain_memories_room_confirmed`.
5. `docs/ROADMAP.md`, `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`: add Wave 10 (`v0.8.0`) section and bump package version `0.7.0 -> 0.8.0`.

---

## 5. What Is Left to the Builder (Implementation Plan Phase)

- Exact CSS spacing/padding values for `.swarm-attempt-trail`, `.swarm-attempt-pills`, and `.swarm-attempt-error` in `src/rika/static/styles.css` (using existing design tokens above `.hidden`).
- Exact function decomposition of Wave 10 test fixtures in `tests/test_*.py` and task splitting in the TDD plan (`superpowers:writing-plans`).
- Running the full Wave 10 verification gates (`pytest -W error`, CI-env `tests/test_cli.py`, `uv lock --check --offline`, `uv build --wheel --offline`, whole-branch `pro` review, `/egm:egm-drift-report`, SonarQube MCP check, live Chrome DevTools E2E on `rika ui`, and live 3-CLI `rika swarm start` dogfood verifying `error_detail` + parallel `worktree_lock`).

---

## 6. Design Calls Settled During Spec Review

- **Empty `error_detail` normalization:** Treat `""`/whitespace-only `error_detail` as `None` (`NULL`), and clear `error_detail = NULL` whenever `outcome == "OK"`.
- **Top-of-`finally:` resource release:** Always release `_release_cli_count()` and `_release_slot()` synchronously before any `await` in `_run_task_pipeline()` `finally:`.
- **Unified attempt-trail threshold:** Show attempt trails in Board, CLI, and UI uniformly whenever a task has `>= 1` attempts with `outcome not in ("OK", "RUNNING")`.
