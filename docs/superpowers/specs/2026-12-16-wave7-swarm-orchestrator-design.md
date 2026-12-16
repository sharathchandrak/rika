# Design Document — Wave 7 (Track B / `v0.5.0`): Autonomous Swarm Orchestrator, Two-Tier Cross-CLI Verification & Hybrid Split Cockpit

**Date:** 2026-12-16  
**Status:** Approved — Ready for Implementation Planning (`0` Unresolved Blockers / `0` Unresolved Majors — Builder Check & 4-Persona EGM Verified)  
**Target Release:** `v0.5.0` (Track B)  
**Target Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Track B Expansion per [ROADMAP.md](../../ROADMAP.md) §4)  
**Predecessor Spec:** [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md)

---

## 1. Intent, Why, Goals & Boundaries

### Intent & Target Workloads
Rika v1.x excels at fixed-round design consensus (`council` → `critique` → `lock`) and single-shot head-to-head comparisons (`bakeoff`). End-to-end multi-file projects (full-stack apps like `asset-cmmns`, web apps, games, automation suites) require a **dynamic, feedback-driven execution loop**:
- A **Main Orchestrator** breaks a goal into dependent and independent tasks inside a live **Task Queue**.
- Multiple **Sub-Agent Workers** pick up ready tasks in parallel or sequentially as dependencies and file scopes allow.
- A **Shared Space (SQLite WAL + `.rika/SWARM_BOARD.md`)** tracks *queued*, *running*, *verifying*, *re-do*, *interrupted*, and *finished* work across cycles.
- A **Two-Tier Verification Layer** gates every worker diff (deterministic checks first at 0 tokens, then an independent cross-CLI Verifier Agent) before landing code onto an isolated **swarm integration branch**, feeding rework and Orchestrator-planned follow-ups back onto the queue until the goal converges or explicit safety bounds trigger.
- Execution runs **fully autonomous by default**, paired with **instant hands-on human controls** (`Pause`, `Pause Now`, `Resume`, `+ Inject Task`, `Edit`, `Cancel`, `Override Verdict`, `Promote Branch`) without mutating or checking out branches inside the user's `repo_root` checkout.

### Scope Alignment & Track B Governance Deviation Notice
Per [ROADMAP.md](../../ROADMAP.md) §4, Wave 7 introduces bounded dynamic orchestration alongside Blind Council and Parallel Bake-Off, with two explicit evolutions settled during design:
1. **Autonomous-First Execution with Optional Pre-Fan-Out Checkpoint:** Unlike `ROADMAP.md` §4's mandatory pre-fan-out stop, Swarm dispatches workers autonomously by default (per user requirement), while preserving an explicit opt-in `--review-plan` flag / UI toggle (`Review DAG before dispatch`) that stops Cycle 0 in `PAUSED` so the user can edit tasks before any worker launches.
2. **Flat Single-Level Sub-Agents (`max_depth = 1`) + Hybrid Split Cockpit (`Option C`):** Workers never recursively spawn sub-swarms (`RIKA_NESTED=1` stays enforced). The UI upgrades Wave 6.1's Cyber-Dojo Canvas into the user-selected **Option C Hybrid Split Cockpit** (animated Orchestrator ↔ Worker Pool ↔ Cross-CLI Verifier topology with `RE-DO` loop arc on top, interactive Task Queue Rail below).

### Goals
1. **Additive, Non-Disruptive Swarm Mode (`swarm_runs` + `rooms` Unchanged):** Run Swarm from `INIT` or `LOCKED` (carrying `DECISIONS.md` forward automatically) without modifying `rooms.phase` constraints or breaking existing `council`/`critique`/`lock`/`bakeoff`/`mcp` contracts.
2. **Option 1 Multi-CLI Worker Pool + Rate-Limit Failover:** Pin `orchestrator_agent` and `verifier_agent` roles via `[swarm]` config / UI Agent Roster settings, dispatch across all enabled healthy CLIs (`agy`, `codex`, `claude`) sharing a global per-CLI concurrency cap (`max_concurrent_per_cli = 1` default across all roles), auto-swap Tier 2 Verifier to a different healthy CLI than the worker, and fail over seamlessly on `429 RATE_LIMITED`.
3. **Two-Tier Verification & Pre-Test Commit Isolation:** Isolate worker runs on out-of-tree worktrees off `rika/swarm/<run_id>/integration`, enforce repo-relative directory-prefix `allowed_paths` locks, reject `.rika/`/`.git/`/symlinks/gitlinks, freeze & commit clean worker edits *before* running `lint_cmd`/`test_cmd`, trial-rebase + re-test on integration drift *before* Tier 2 LLM review, and require explicit human `rika swarm promote` to bring work into a target branch.
4. **Hard Autonomy Bounds & Crash-Safe Resume:** Enforce Kahn DAG cycle checks, `max_total_llm_turns`, `max_cycles`, `max_total_tasks`, `max_retries_per_task`, `max_rate_limit_retries_per_task`, `max_wall_time_sec`, and strict `no_progress_cycle_limit`, plus clean startup recovery (`RUNNING`/`VERIFYING` → `INTERRUPTED`).
5. **Non-Blocking Asynchronous Runner & Atomic Control Routing:** Launch Swarm non-blocking (`202 Accepted` in UI), keep live UI/CLI controls responsive (`<50ms`, exempt from `data-action` lease lockout), and handle graceful/immediate `Pause` (`PAUSED` exits and releases the room lease cleanly so `Resume` and manual edits never hit zombie leases).

### Non-Goals & Anti-Goals
- **Out of Scope:** Recursive swarm-of-swarms (`depth > 1`), BYOK raw API/OAuth proxies, auto-mutating `repo_root` without `promote`, mutating `rika mcp` tools, JS build tools/CDNs, or relaxing CSP.
- **Anti-Goals:** Infinite rework/churn loops, silent acceptance of malformed JSON verdicts, dirty integration worktrees, test artifacts committed onto `rika/swarm/<run_id>/integration`, or `rika clean` accidentally deleting `rika/swarm/*` branches.

---

## 2. Approaches Considered & Decision

| Approach | Summary | Tradeoffs | Verdict |
| :--- | :--- | :--- | :--- |
| **Approach 1: Clean `v0.4.0` Polish First, Then Full Parallel Wave 7 Swarm (`v0.5.0`)** | Release Wave 6.1 fixes cleanly as `v0.4.0`; extract shared git/worktree/check primitives from `bakeoff.py` (`src/rika/worktrees.py`) and build the parallel Swarm Engine + Option C Hybrid Split Cockpit in Wave 7. | Clean diff boundaries, full parallel multi-CLI throughput, zero `v0.4.0` regression risk. | **Selected** |
| **Approach 2: Monolithic Combined Release** | Bundle Wave 6.1 and Wave 7 into one change set. | High review surface; delays tested `v0.4.0` bugfixes. | Rejected |
| **Approach 3: Sequential-First Swarm (`Wave 7a`)** | Run one worker sequentially first; add parallel worktrees later. | Avoids merge logic initially, but drops simultaneous worker execution requested in Wave 7. | Rejected |

---

## 3. Decided Architecture & Subsystem Contracts

### 3.1 Shared Primitives & Modular Extraction (`src/rika/worktrees.py` + `src/rika/bakeoff.py`)
Wave 7 MUST NOT duplicate `bakeoff.py` plumbing. Extract shared git, worktree, check-execution, cleanliness, heartbeat, and process-tracking primitives into an internal module (e.g. `src/rika/worktrees.py`) shared by both `bakeoff.py` and `swarm.py`:
- Git repository/HEAD/cleanliness verification, out-of-tree worktree creation/Windows `EBUSY`-retried removal, `git diff` + `.rika/artifacts/` redacted diff publishing, `bootstrap_cmd` / `lint_cmd` / `test_cmd` runner with `check_lock` (`cfg.bakeoff.test_parallel`) and `RIKA_AGENT_SLOT` / `RIKA_PORT_OFFSET`, `_heartbeat_loop`, and `_ProcessTracker`.
- **`bakeoff.run_clean()` Safety Fix (`src/rika/bakeoff.py`):**
  - `_cleanup_rika_branches()` MUST exclude `rika/swarm/*` branches (deleting only `rika/<bakeoff_run_id>/<agent>` branches).
  - `_prune_staging_logs()` MUST exclude `swarm_*.ndjson` logs and `swarm_*` directories while a swarm run is `RUNNING` / `PAUSED` / `PAUSING` / `INTERRUPTED` (reserving swarm branch/worktree/staging cleanup strictly for `rika swarm clean` / `POST /api/swarm/clean`).
  - `run_clean()` MUST fail with `BakeoffError` if an active swarm lease/run (`status in ('RUNNING', 'PAUSING')`) is currently running.

### 3.2 Role Staffing, Shared Per-CLI Concurrency & Failover (Option 1)

1. **Global Per-CLI Concurrency Semaphore (`Orchestrator + Worker + Verifier`):**
   - `max_concurrent_per_cli` (default `1`) applies **across all roles combined** (Orchestrator, Workers, Verifier) per configured agent profile so Rika never spawns simultaneous `agy` turns across Worker and Verifier when capped at `1`.
   - Default config (`orchestrator_agent = "agy"`, `verifier_agent = "codex"`) naturally schedules parallel workers cleanly: e.g., when Orchestrator finishes planning (`agy` freed), `agy` + `codex` + `claude` execute up to `max_total_workers = 3` leaf tasks concurrently; as each finishes, any *other* free healthy peer CLI verifies it without breaching `max_concurrent_per_cli`.
   - Check agent availability using `db.get_agent_health(name, now_utc=now).get("cooldown_until") is None` alongside `profile.enabled` and binary resolution cleanly.

2. **`Main Orchestrator` (`READ_ONLY`, `cwd = integration_worktree`):**
   - **Never runs concurrently with an active integration merge** (`merge_lock` is not held and coordinator pauses new dispatches or runs Orchestrator between merge steps, plus wraps turns with `cleanliness.capture_cleanliness_snapshot` / `verify_cleanliness_unchanged` so unauthorized mutations inside `integration_worktree` abort and restore cleanliness!).
   - **Deterministic Wakeup Policy (No Redundant Turns):** Dispatch all dependency- & scope-ready `QUEUED` tasks directly in Python. Invoke the Orchestrator **only** when:
     - Cycle `0` (initial goal decomposition), OR
     - All workers are idle and `0` `QUEUED` tasks remain (frontier drained -> either finish or plan next wave), OR
     - Any task entered `UNFINISHED` / `INVALID` needing DAG adaptation, OR
     - Human injected/edited tasks (`swarm_controls`) triggering re-plan.
   - **Prompt Inlining (Out-of-Tree Sandbox Safe):** Because CLI sandboxes (`agy --sandbox`, `codex -s read-only`) restrict tool reads to `cwd` (`integration_worktree`), `.rika/` files in `repo_root` are unreachable from disk. Orchestrator prompts inline bounded `BRIEF` (`goal_md`), `DECISIONS.md`, and bounded `SWARM_BOARD.md` directly via `stdin`!
   - **Orchestrator Session Isolation & `429` Handling:** Keep Orchestrator resume separate from Council `agent_sessions` by storing `orchestrator_session_id` on `swarm_runs` (invalidated automatically on `decisions_rev` change, human `INJECT`/`EDIT`/`OVERRIDE`, or non-`OK` turn). If `orchestrator_agent` hits `429 RATE_LIMITED`:
     - If `[swarm].orchestrator_failover = true` (default `True`), transparently select the next healthy enabled CLI for that cycle (invalidating `orchestrator_session_id` on CLI switch) without wasting cooldown time; otherwise respect `max_cooldown_wait_sec`.

3. **`Worker Pool` (`WORKTREE_WRITE`, `cwd = worker_worktree`):**
   - Picks from all enabled healthy CLIs (`cooldown_until is None`), sorted by: least currently busy slots → matching `task.preferred_agent` soft hint (ignored if busy or cooled down!) → config order.
   - **Strict Statelessness & `agy` Compatibility:** Always invoke worker turns with `session_id=None` (`agent_sessions` untouched!). Prompts inline bounded `DECISIONS.md` + task spec + `allowed_paths` + `last_feedback` + `last_diff_path` context on `REDO`, and **explicitly forbid running shell/test/git commands** (mirroring `build_bakeoff_prompt`, because `agy --mode accept-edits --sandbox` auto-denies `command` calls per `ADAPTER_NOTES.md:65-67`).
   - **`429 RATE_LIMITED` Failover:** Update `agent_health` cooldown, mark *attempt* `RATE_LIMITED`, increment `task.rate_limit_count` (do **NOT** increment `retry_count`!), release `allowed_paths` lock, return task to `QUEUED` so another healthy CLI picks it up immediately. Bounded by `max_rate_limit_retries_per_task = 6` (if exceeded, mark `UNFINISHED`).
   - If **all** enabled CLIs are simultaneously in cooldown (`min(cooldown_until) - now`), wait interruptibly up to `max_cooldown_wait_sec` (`120s`, respecting `max_wall_time_sec`); if cooldown exceeds budget, pause cleanly (`swarm_runs.status = 'PAUSED'`).

4. **`Two-Tier Verifier Gate` (Pre-Test Commit + Trial-Rebase + Cross-CLI Peer Review):**
   - **Step A — Pre-Test Diff Validation & Branch Commit (`merge_lock`-free, inside `worker_worktree`):**
     1. Parse `git status --porcelain=v1 -z -uall` (handling NUL-separated paths, checking both source and destination on `R`/`C` entries): fail if empty working diff, reject any `.rika/` or `.git` tampering, reject symlinks (`120000`) and gitlinks/submodules (`160000`).
     2. Validate every changed path against `task.allowed_paths` normalized prefixes (`REDO` immediately on violation with exact offending file list).
     3. Stage & commit validated changes onto temp branch `rika/swarm/<run_id>/t<id>_a<att>` (`git commit -c user.name=Rika -c user.email=rika@local`) **before** running any linter/test command (so test debris like `.pytest_cache` or `node_modules` scratch files cannot pollute the integration commit!), and atomically persist redacted diff to `.rika/artifacts/swarm_<run_id>_t<id>_a<att>.diff`.
   - **Step B — Drift Trial-Rebase & Tier 1 Deterministic Checks (`0` tokens, serialized via `cfg.bakeoff.test_parallel` `check_lock` with `RIKA_AGENT_SLOT` / `RIKA_PORT_OFFSET`):**
     1. Compare current `rika/swarm/<run_id>/integration` `head_commit` vs `attempt.start_commit`. If another worker merged meanwhile (`head_commit != start_commit`), acquire `merge_lock`, check `git rebase <head_commit>` inside `worker_worktree` (on conflict -> `git rebase --abort`, save conflict summary, bounce directly to `REDO` spending `0` Tier 2 LLM tokens!).
     2. Run configured `[bakeoff].lint_cmd` and `[bakeoff].test_cmd` inside `worker_worktree` (**never** run LLM-invented `verify_cmd` shell strings!). If both `lint_cmd` and `test_cmd` are empty, record explicit `tier1_checks_configured = false` (`NONE_CONFIGURED` in `SWARM_BOARD.md` and UI) without claiming tests ran. Fast-fail on non-zero lint/test -> `REDO` with redacted failure tail capped at `swarm_tier1_max_chars`.
   - **Step C — Tier 2 Cross-CLI Verifier (`READ_ONLY`, `cwd = worker_worktree`, `session_id=None`, `cleanliness.py` active):**
     1. **Selection:** Pick `cfg.swarm.verifier_agent` if healthy and `!= worker_agent`; else first healthy enabled agent `!= worker_agent`; if strictly one healthy CLI exists globally, run with `worker_agent` and record `cross_cli_verified = false` (`SELF_VERIFIED` badge in UI & `SWARM_BOARD.md`, auto-merging normally with visible badge); if `0` CLIs are healthy, keep task in `VERIFYING` / trigger cooldown wait (`PAUSED` if exceeded) rather than blaming worker.
     2. **In-Place Failover:** If Tier 2 Verifier returns `RATE_LIMITED`, `TIMEOUT`, or CLI `ERROR` (or fails clean XML/JSON parsing beyond `max_verifier_parse_retries = 1`), fail over Tier 2 in-place inside `VERIFYING` to another healthy peer CLI (`!= worker_agent`) **preserving `worker_worktree` and never burning worker `retry_count`**. Only if all peer verifiers fail/timeout does the run cleanly mark `INTERRUPTED` / `PAUSED` or return `REDO` without false `FINISHED`.
     3. **Verdict Output:** Emits strict ` ```rika-verdict ``` ` (`verdict: "FINISHED | REDO | INVALID | UNFINISHED"`, `summary`, `fix_instructions`). *(Simplicity / YAGNI: Tier 2 Verifier grades the task ONLY — gap discovery and new task creation belong solely to the Main Orchestrator.)*
     4. **Final Integration Merge (`merge_lock`):** When Tier 2 returns `FINISHED`, re-acquire `merge_lock`. If `rika/swarm/<run_id>/integration` moved *again* while Tier 2 ran, quickly re-rebase + re-run Tier 1 inside `worker_worktree` (if conflict/fail -> `REDO`); then advance `integration_worktree` via `git merge --ff-only <worker_branch>` and record `merged_commit`. Clean up `worker_worktree` (`git worktree remove --force` with bounded Windows `PermissionError` retry) once merged or failed (retaining only the redacted `.diff` in `.rika/artifacts/`).

---

### 3.3 Prompt Injection Defenses & Deterministic Bounds (`src/rika/prompts.py`, `src/rika/swarm_schemas.py`)

1. **Nonced Untrusted Data Isolation:**
   Wrap **all** repository files, diffs, worker stdout, Tier 1 test logs, and Tier 2 Verifier prose/notes entering Orchestrator or Verifier prompts inside per-turn cryptographic nonce XML tags via shared `compiler._sanitize_payload` (escaping `<rika_`, `</rika_`, `<!--`, `-->`, and applying `redact_secrets()`):
   `<rika_untrusted_data role="worker_diff|tier1_log|verifier_feedback" nonce="<16-hex>">...</rika_untrusted_data>`.
2. **`allowed_paths` Prefix & Windows Safety Validation:**
   - Reject empty `allowed_paths = []`.
   - Either allow exact singleton `["*"]` (exclusive global lock — no concurrent workers), OR require non-empty list of normalized repo-relative POSIX directory/file prefixes containing **no** glob wildcards (`*`, `?`, `[`, `]`), no `..`, no leading `/`, no `\`, no NUL, no Windows drive letters (`C:`), no Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1..9`, `LPT1..9`), and no `.git` / `.rika` path segments.
   - Disjointness uses `casefold()` directory-boundary comparison (`path == pfx` or `path` inside directory `pfx`) on all OSes so `"src/api"` never collides with `"src/api_v2/"`, while NTFS `"src/API/"` and `"src/api/"` safely lock cleanly.
3. **Orchestrator Plan Schema (` ```rika-swarm-plan ``` `):**
   - `action`: `"PLAN" | "CONTINUE" | "FINISH"` (`PLAN` only allowed on Cycle `0` or when queue has 0 active tasks; `FINISH` deterministically rejected if any task remains `QUEUED | RUNNING | VERIFYING | REDO`, with `COMPLETED` allowed only when all non-`FINISHED` tasks are terminal `INVALID | CANCELLED`).
   - `tasks`: list of `{ key, title, description, acceptance_criteria, allowed_paths, depends_on (list of existing or new task_keys), preferred_agent }`. Validate full-run DAG (existing active + new tasks) with Kahn topological sort (`0` cycles, no dangling keys; tasks whose `depends_on` includes an `INVALID` or `CANCELLED` prerequisite are blocked/surfaced to Orchestrator or rejected unless updated).
   - `task_updates`: list of `{ task_key, status ("QUEUED"|"INVALID"|"CANCELLED"), title?, description?, acceptance_criteria?, allowed_paths?, depends_on?, notes? }` — permitted ONLY on tasks currently in `QUEUED | REDO` (forbids rewriting active `RUNNING`/`VERIFYING` or already merged `FINISHED` tasks!).
   - Malformed plan JSON triggers at most `1` schema-error repair retry; a second failure marks the run `FAILED` cleanly.
4. **Hard Caps & Prompt Budgets (`SwarmConfig` + `BudgetConfig` extensions):**
   - `[swarm]` TOML fields:
     - `orchestrator_agent = "agy"`, `verifier_agent = "codex"`, `orchestrator_failover = true`
     - `max_concurrent_per_cli = 1`, `max_total_workers = 3`, `max_total_tasks = 24`
     - `max_retries_per_task = 2` (`REDO` allowed while `retry_count < max_retries_per_task`; increments on entering `REDO`!)
     - `max_rate_limit_retries_per_task = 6`, `max_cooldown_wait_sec = 120`
     - `max_cycles = 12`, `max_total_llm_turns = 60`, `max_wall_time_sec = 3600`, `no_progress_cycle_limit = 2`
     - `task_timeout_sec = 300`, `verify_timeout_sec = 180`
   - **No-Progress Rule:** `no_progress_count` resets **only** when a cycle (`cycle > 0`) merges at least one task to `FINISHED` (never reset by merely editing/splitting tasks — eliminating infinite churn loops!). Exceeding `max_cycles`, `max_total_llm_turns`, `max_wall_time_sec`, or `no_progress_cycle_limit` pauses cleanly as `INTERRUPTED` (resumable after inspecting/raising bounds or injecting/cancelling tasks, or user-cancelled).
   - **Prompt Char Budgets (`[budgets]` defaults):** `swarm_board_max_chars = 6000`, `swarm_diff_max_chars = 16000`, `swarm_tier1_max_chars = 2000`, `swarm_feedback_max_chars = 1500`.

---

### 3.4 Task Lifecycle, Additive SQLite WAL Schema & Non-Blocking Control Routing

#### Task Lifecycle State Machine
Valid states: `QUEUED`, `RUNNING`, `VERIFYING`, `FINISHED`, `REDO`, `INVALID`, `UNFINISHED`, `INTERRUPTED`, `CANCELLED`.
- `REDO` triggers only on `retry_count < max_retries_per_task`: Rika increments `retry_count`, stores bounded `last_feedback`, and **auto-requeues `REDO -> QUEUED` deterministically** without burning an Orchestrator turn unless `retry_count >= max_retries_per_task` (`-> UNFINISHED` -> Orchestrator triage).
- `[RUNNING] -> [INTERRUPTED]` and `[VERIFYING] -> [INTERRUPTED]` both recover cleanly to `QUEUED` on `rika swarm resume` (discarding partial uncommitted worktree dirt cleanly and resetting worktree cleanly to current `rika/swarm/<run_id>/integration` HEAD).
- **Manual `OVERRIDE` Semantics (`PAUSE` / `IDLE` only; disallow on live `RUNNING`/`VERIFYING` until cancelled or `--immediate` paused):**
  - `REDO | UNFINISHED | INTERRUPTED -> QUEUED`: resets `retry_count = 0`, optionally attaches user reason.
  - `Any non-FINISHED -> INVALID | CANCELLED | UNFINISHED`: updates SQLite cleanly.
  - `OVERRIDE -> FINISHED`: **Never** blindly marks unmerged diffs done if worktree wasn't merged — explicit UI/CLI action `mark-done` (`approve_external`) requires passing zero pending diff or confirms explicit manual completion without integration commit (clearly labeled `MANUAL`), while `retry`/`rework` against an already-merged `FINISHED` task creates a new follow-up/rework task on `QUEUED` (never rewriting git history beneath downstream tasks).

#### Additive SQLite WAL Schema (Zero `rooms` Table Swap!)
Keep `rooms` (`CHECK (phase IN ('INIT', 'COUNCIL', 'CRITIQUE', 'LOCKED', 'BAKEOFF'))`) and `events` completely untouched! Create 4 purely additive tables via `CREATE TABLE IF NOT EXISTS` in `db.init_schema()` / `_ensure_schema_migrations()` (checked lazily inside `ReadOnlyDatabase` via `sqlite_master` so unmigrated `v0.4` DBs return `swarm: None` safely inside `?mode=ro`):
- **`swarm_runs`:** `id TEXT PRIMARY KEY`, `room_id TEXT REFERENCES rooms(id)`, `goal_md TEXT`, `base_branch TEXT`, `base_commit TEXT`, `integration_branch TEXT`, `integration_worktree TEXT`, `orchestrator_agent TEXT`, `verifier_agent TEXT`, `orchestrator_session_id TEXT`, `max_total_workers INTEGER`, `review_plan INTEGER DEFAULT 0`, `status TEXT CHECK (status IN ('RUNNING','PAUSING','PAUSED','COMPLETED','FAILED','CANCELLED','INTERRUPTED'))`, `cycle_count INTEGER DEFAULT 0`, `no_progress_count INTEGER DEFAULT 0`, `total_tasks INTEGER DEFAULT 0`, `total_llm_turns INTEGER DEFAULT 0`, `started_at TEXT`, `updated_at TEXT`, `finished_at TEXT`, `stop_reason TEXT`.
- **`swarm_tasks`:** `id INTEGER PRIMARY KEY AUTOINCREMENT`, `run_id TEXT REFERENCES swarm_runs(id)`, `task_key TEXT`, `priority INTEGER DEFAULT 100`, `title TEXT`, `description TEXT`, `acceptance_criteria_json TEXT`, `allowed_paths_json TEXT`, `depends_on_json TEXT`, `preferred_agent TEXT`, `assigned_agent TEXT`, `verifier_agent TEXT`, `cross_cli_verified INTEGER`, `status TEXT`, `retry_count INTEGER DEFAULT 0`, `rate_limit_count INTEGER DEFAULT 0`, `last_feedback TEXT`, `last_diff_path TEXT`, `merged_commit TEXT`, `created_at TEXT`, `updated_at TEXT`, `UNIQUE (run_id, task_key)`.
- **`swarm_task_attempts`:** `id INTEGER PRIMARY KEY AUTOINCREMENT`, `task_id INTEGER REFERENCES swarm_tasks(id)`, `run_id TEXT`, `attempt_no INTEGER`, `worker_agent TEXT`, `verifier_agent TEXT`, `worktree_path TEXT`, `start_commit TEXT`, `tier1_checks_configured INTEGER`, `tier1_status TEXT`, `tier1_summary TEXT`, `tier2_verdict TEXT`, `tier2_summary TEXT`, `verdict_json TEXT`, `diff_path TEXT`, `outcome TEXT`, `started_at TEXT`, `finished_at TEXT`.
- **`swarm_controls`:** `id INTEGER PRIMARY KEY AUTOINCREMENT`, `room_id TEXT REFERENCES rooms(id)`, `run_id TEXT REFERENCES swarm_runs(id)`, `task_id INTEGER`, `command TEXT CHECK (command IN ('PAUSE','PAUSE_IMMEDIATE','CANCEL','INJECT','EDIT','OVERRIDE'))`, `payload_json TEXT`, `status TEXT CHECK (status IN ('PENDING','APPLIED','REJECTED'))`, `error_detail TEXT`, `created_at TEXT`, `applied_at TEXT`.
- Also add optional `task_id INTEGER` and `role TEXT` columns on `active_processes` (via additive `_ensure_schema_migrations()` `ALTER TABLE`!).

#### Atomic Control Routing & Graceful `PAUSE` Exit Semantics
1. **`PAUSE` Exits Coordinator Cleanly:**
   - **Graceful Pause (`POST /api/swarm/pause` `{}` / `rika swarm pause`):** Sets `swarm_runs.status = 'PAUSING'` atomically, stops dispatching new tasks, completes active turns cleanly (merging `FINISHED` work or marking `REDO` safely), transitions `swarm_runs.status = 'PAUSED'`, and releases the room lease! Clicking **Resume** while still `'PAUSING'` atomically clears `PAUSING -> RUNNING` inside SQLite and wakes the coordinator seamlessly.
   - **Immediate Pause (`POST /api/swarm/pause` `{"immediate": true}` / `rika swarm pause --immediate`):** Coordinator shields only any active critical section inside `merge_lock` (at most a couple seconds), cancels worker/verifier/orchestrator tasks, reaps child process trees via `reap_process_tree`, moves interrupted tasks to `INTERRUPTED`, resets dirty worktrees cleanly, marks `swarm_runs.status = 'PAUSED'`, and releases the lease in `< 2s`.
   - **Resume (`POST /api/swarm/resume` / `rika swarm resume`):** Acquires room lease, requeues `INTERRUPTED` tasks cleanly to `QUEUED`, and launches a fresh coordinator!
2. **Exit-Window Fence (Zero Dropped Controls):**
   - Every control endpoint runs one atomic `BEGIN IMMEDIATE`: check `_is_lease_live(conn)` (`leases.command == 'swarm'`) AND `run.status in ('RUNNING', 'PAUSING')`:
     - If live: insert `PENDING` row in `swarm_controls` + pulse in-process `asyncio.Event` (for `<1ms` UI wakeup; CLI still hits `<= 500ms` DB poll).
     - If paused/interrupted (`lease_live == False`): acquire short-lived lease cleanly in-request and execute `INJECT`/`EDIT`/`CANCEL`/`OVERRIDE` directly, logging `APPLIED`.
   - Before the coordinator commits terminal `COMPLETED` and releases its lease, inside that same final `BEGIN IMMEDIATE` transaction it re-checks `swarm_controls` for any `PENDING` row (`INJECT`/`RESUME`/`OVERRIDE`) and re-enters dispatch if present (`0` orphaned `PENDING` controls ever!).
3. **Crash Recovery (`reconcile_startup_recovery`):** If `swarm_runs` table exists and no live coordinator lease is held, transition any lingering `swarm_runs` with `status IN ('RUNNING', 'PAUSING')` to `'INTERRUPTED'`, reset any `RUNNING` / `VERIFYING` tasks to `'INTERRUPTED'`, run `git merge --abort && git reset --hard HEAD && git clean -fd` safely inside `integration_worktree` if dirty, and reap orphan PIDs from `active_processes`.
4. **Shared `SWARM_BOARD.md` Projection:** Atomically render bounded `.rika/SWARM_BOARD.md` (with explicit `tier1_checks_configured` indicator and redacted statuses) from SQLite inside `swarm.py`.
5. **Phase Compatibility Matrix:** Keep `rooms.phase` (`INIT | COUNCIL | CRITIQUE | LOCKED | BAKEOFF`) intact; block `council`/`critique`/`retry`/`bakeoff`/`clean` while `swarm_runs.status IN ('RUNNING', 'PAUSING')` (and block `council`/`critique` if an uncleaned/unpromoted `PAUSED | INTERRUPTED` swarm holds incomplete integration work, prompting user to resume/promote/clean cleanly). Lock decisions remain allowed once `IDLE`/`PAUSED`/`COMPLETED` (`DECISIONS.md` updates bump `decisions_rev` cleanly for resumed swarms).

---

### 3.5 Human Promotion, HTTP API, SSE Telemetry & Hybrid Split Cockpit UI

1. **Git Promotion (`rika swarm promote` & `POST /api/swarm/promote`):**
   - Validates `swarm_runs.status` (`COMPLETED` or explicit `--allow-partial` on `PAUSED`/`INTERRUPTED`), validates clean non-detached working tree in `repo_root` (**never** `--allow-dirty`!), ensures `integration_worktree` passes optional `bootstrap_cmd` + Tier 1 checks (`lint_cmd` + `test_cmd`), then merges `rika/swarm/<run_id>/integration` into `--branch <target>` (default: recorded `swarm_runs.base_branch` at `start`) using strict `--ff-only` by default (returning actionable message suggesting explicit `--merge` flag if target branch moved ahead; aborts cleanly on merge conflict without leaving uncommitted mess in `repo_root`).
   - `rika swarm clean` / `POST /api/swarm/clean` cleans all out-of-tree swarm worktrees, temporary branches, and staging dirs cleanly once run is not `RUNNING`/`PAUSING`.

2. **CLI & Lazy Loading (`src/rika/cli.py`):**
   - Subcommands (`rika.swarm` registered in `_LAZY_EXPORTS` + lazy test set in `tests/test_cli.py`!):
     `rika swarm start [GOAL] [--orchestrator] [--verifier] [--max-workers N] [--review-plan] [--allow-dirty]`, `status [--json]`, `pause [--immediate]`, `resume`, `cancel`, `inject`, `override`, `promote [--branch] [--merge] [--allow-partial]`, `clean`.
   - Note: `[GOAL]` does **not** overwrite `.rika/BRIEF.md` if `phase == 'LOCKED'` (stores directly in `swarm_runs.goal_md`, allowing >2,000-char specs & independent goals cleanly; in `INIT` without `BRIEF.md`, uses `BRIEF.md` when `--from-brief` or when `GOAL` is omitted after `is_placeholder_brief()` check!).

3. **HTTP Endpoints, SSE Streams & `ReadOnlyDatabase` Compatibility (`src/rika/ui_server.py`, `src/rika/queries.py`):**
   - **Preserve `collect_room_state()` 12-key contract** (`tests/test_queries.py:627-640` untouched!). Expose swarm state via **`GET /api/swarm`** backed by `queries.read_swarm_state(repo_root)` (checks `sqlite_master` for `swarm_runs` inside a single `ReadOnlyDatabase.snapshot()` so unmigrated v0.4 DBs return `{"run": null, "tasks": [], "controls": []}` cleanly).
   - Emit dedicated SSE **`event: swarm`** alongside `event: snapshot` whenever `read_swarm_state()` changes (only non-null diffs, preventing 1 Hz SSE bloat when idle).
   - Non-blocking background Swarm runner inside `create_ui_app()`: `POST /api/swarm/start` and `POST /api/swarm/resume` validate preconditions and launch an in-process background task returning **`202 Accepted`** (`{"run_id": ..., "status": "RUNNING"}`). Wire `UiServerHandle.stop()` / ASGI shutdown to trigger `--immediate` clean coordinator interruption + process-tree reap before server exit (raising shutdown wait gracefully to `<= 5s`).
   - Full route set (all cookie-authenticated routes behind `_SecurityMiddleware` CSRF `Host`/`Origin`/`Sec-Fetch-Site` validation, including `PATCH`):
     - `GET /api/swarm`, `POST /api/swarm/start`, `POST /api/swarm/pause`, `POST /api/swarm/resume`, `POST /api/swarm/cancel`
     - `POST /api/swarm/tasks` (inject), `PATCH /api/swarm/tasks/{task_id}` (edit/priority), `POST /api/swarm/tasks/{task_id}/override`, `GET /api/swarm/tasks/{task_id}/diff` (`text/plain; charset=utf-8` + containment check)
     - `POST /api/swarm/promote`, `POST /api/swarm/clean`
     - Optional UI role selector update via existing `POST /api/swarm/config` (updating `[swarm].orchestrator_agent` / `verifier_agent` / `max_concurrent_per_cli` cleanly under lease!).
   - Unique stream filenames: `<staging_root>/streams/swarm_<run_id>_c<cycle>_orch_<agent>.ndjson` and `swarm_<run_id>_t<task_id>_a<attempt>_<role>_<agent>.ndjson`; add optional `task_id: int | None = None` and `role: Literal["orchestrator","worker","verifier"] | None = None` to `StreamEvent` + `_redact_stream_line()`, and bound initial SSE stream replay (e.g., last 200 lines) so large multi-cycle runs connect instantaneously.

4. **Option C Hybrid Split Cockpit UI (`src/rika/static/{index.html,styles.css,app.js}`):**
   - **Zero `data-action` Self-Lockout:** All Swarm controls use `data-swarm-action` so active room leases never disable `Pause`, `Pause Now`, `+ Inject Task`, `Cancel`, or `Override`.
   - **Swarm Role Keying & Draft Preservation:** Key live activity in `app.js` by `${role}:${task_id || 0}:${agent_name}` (preventing cross-role collisions when `agy` both orchestrates and codes or verifies). Keep `+ Inject` / `Edit` / `Override` forms outside `#cyber-dojo-stage`'s dynamic diff target (inside persistent draft-preserving popovers/dialogs anchored safely, styled above `.hidden { display: none; }` with zero `element.style.*` or `innerHTML`).
   - **Workspace Tab Contract:** Update `index.html` + `tests/test_ui_static.py:127-128` explicitly from `5` tabs to `6` tabs (`Artifacts | Bake-Off | Swarm | Decisions | History | Brief`) displaying attempt tables, `SELF_VERIFIED` / `tier1_checks_configured` badges, and `SWARM_BOARD.md` beside the pinned Shared Inspector (plus clear Stage toggle between Swarm Cockpit & Council/Bake-Off view when a run completes).
   - **UI Orchestration Cockpit:** Top Swarm Composer / Control bar (`Run Swarm`, `Review DAG first` checkbox, Orchestrator/Verifier dropdowns) + animated Topology Flow (`Orchestrator` ↔ `Multi-CLI Worker Pool` ↔ `2-Tier Verifier & Swarm Branch` + amber `RE-DO / +TASK` return arc, reusing atmospheric fumes/smoke/sparks cleanly within `Pause Motion`) + bottom filterable **Live Task Queue Rail** (`key`d by `task.id` with status filter chips `All | Active | Re-Do | Queued | Done`, per-task `Diff` / `Edit` / `Override` / `Cancel` buttons).

---

## 4. What's Left to the Builder & Review Resolutions

### Builder Discretion
- Internal SQL helper decomposition inside `_ReadQueryMixin` and `Database`, exact prompt wording inside `src/rika/prompts.py`, and queue tie-breaking timestamps.

### Key Architectural Resolutions Incorporated From Review
- **Zero `rooms` FK Table-Swap:** Dropped invasive `rooms` DDL migration by tracking Swarm state cleanly inside additive `swarm_*` tables + `leases` (`command = 'swarm'`), preserving existing `rooms.phase` guards and `?mode=ro` `ReadOnlyDatabase` compatibility (`collect_room_state()` retains its 12-key contract while `GET /api/swarm` + `event: swarm` serve Swarm telemetry).
- **Safe Parallel Git Flow:** Switched to pre-test commit inside worker worktree, directory-boundary `casefold()` `allowed_paths` prefixes (no substring globs), trial-rebase in `worker_worktree` *before* Tier 2 LLM calls, and excluding `rika/swarm/*` + active swarm streams from `bakeoff.run_clean()`.
- **Race-Free Live Control & Bounded Loops:** Added atomic lease/exit-window fence on `swarm_controls`, non-blocking `202 Accepted` Swarm HTTP launch, `PAUSING` drain vs `--immediate` `PAUSED` lease release, deterministic `REDO` auto-requeue (`retry_count < max_retries_per_task`), Verifier in-place peer failover (no worker retry penalty), `no_progress_cycle_limit` gated strictly on `FINISHED` tasks, `max_total_llm_turns = 60`, nonced XML `<rika_untrusted_data>` wrapping on Orchestrator & Verifier prompts, and shared `worktrees.py` extraction.

### Verification Strategy (TDD + E2E)
1. **Unit & Engine (`tests/test_db.py`, `tests/test_swarm.py`, `tests/test_queries.py`):** Additive WAL upgrade from `v0.4` DB, `?mode=ro` compatibility, Kahn DAG + `allowed_paths` prefix/Windows segment rejection, `max_concurrent_per_cli` global semaphore across roles, `429` worker + verifier failover, `REDO` off-by-one + `no_progress` + `max_total_llm_turns`, `swarm_controls` atomic exit-fence races, crash recovery (`SWARM` run + tasks -> `INTERRUPTED`).
2. **Real Git Integration Worktrees (`tests/test_swarm_git.py`):** Clean `repo_root` isolation, pre-test commit excluding `.pytest_cache` debris, parallel drift trial-rebase + conflict `REDO` bounce, symlink/gitlink `120000`/`160000` rejection, `rika clean` leaving `rika/swarm/*` untouched, explicit `rika swarm promote` (`--ff-only`, `--merge`, dirty-tree rejection).
3. **API, CLI & UI (`tests/test_cli.py`, `tests/test_ui_server.py`, `tests/test_ui_static.py`):** `_LAZY_EXPORTS` `rika.swarm`, `202 Accepted` start/resume + graceful server shutdown cleanup, CSRF `Origin`/`Sec-Fetch-Site` on `POST`/`PATCH`, `data-swarm-action` responsiveness during active lease, `role="tab" == 6`, Option C cockpit rendering & `Pause Motion`.
4. **Live End-to-End 3-CLI Dogfood & Chrome DevTools Verification:** Live multi-file project built cleanly via `agy` + `codex` + `claude` Swarm with interactive `Pause` / `+ Inject` / `Override` / `Promote` verified in Chrome (`0` console/CSP errors).
