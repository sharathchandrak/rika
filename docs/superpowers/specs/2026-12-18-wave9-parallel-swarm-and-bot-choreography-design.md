# Design Document — Wave 9 (`v0.7.0`): Parallel Multi-Agent Swarm Execution, Fair Scheduling & Expressive Bot Choreography

**Date:** 2026-12-18  
**Status:** Audited — Ready for User Approval (0 Blockers, 0 Majors, Builder Check Pass)  
**Target Release:** `v0.7.0`  
**Target Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.7 expansion)  
**Predecessor Spec:** [2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md](2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md)

---

## 1. Intent, Live-Test Evidence, Approaches & Scope

### Why Wave 9 Exists (`v0.6.0` Live Dogfooding Evidence & Locked User Choices)
Live 2-run `taskflow` dogfooding of `v0.6.0` (`73` -> `220` passing tests) exposed five concrete UX and parallel-scheduling gaps recorded in [ROADMAP.md §6](../../ROADMAP.md#6-wave-9-candidate-backlog-surfaced-from-v060-live-testing):
1. **Duplicate Verifier Bot Side-by-Side (`app.js`):** When a task enters `VERIFYING`, `updateSwarmWorkerCard()` flips the center Worker Pool card to `role="verifier"` (`codex` + green shield) while the right-hand `VERIFIER & BRANCH` card simultaneously renders the same verifier bot and ticker (`mcp_tool_call`).
2. **Stale `"Turn completed"` & `^ ^` Eyes While Live Swarm Runs (`app.js`):** `VERIFYING` task cards briefly/persistently show settled worker `Turn completed` / `^ ^` eyes, and the `ORCHESTRATOR` card remains frozen on `Turn completed` (`^ ^`) across the entire execution phase instead of showing live cycle monitoring.
3. **Topbar `DOMAIN STATE` Says `Status IDLE` During Live Swarm (`app.js`):** While a Swarm run is `RUNNING` or `PAUSING` and locking Composer actions via the `"swarm"` lease, `renderRoomState()` reads only `rooms.status`, displaying `Phase LOCKED  Status IDLE` above locked buttons.
4. **Parallel Multi-Agent Concurrency, Fair Scheduling & Agent Health Recovery (`swarm.py`, `prompts.py`, `ui_server.py`, `cli.py`, `static/*`):**
   - `max_concurrent_per_cli` (`1`), `max_total_workers` (`3`), and `test_parallel` (`false`) are missing from Swarm UI/CLI configuration controls.
   - `_select_worker_agent()` sorts free CLIs by `(busy, pref_rank, idx, name)` (`0=agy, 1=codex, 2=claude`), starving `claude` whenever `<= 2` tasks run concurrently, while `select_verifier_agent()` ignores active CLI load and binds early before semaphore availability.
   - Agents that hit `ERROR (TIMEOUT)` (e.g., during Round 2 Critique) remain `ERROR` in the Agent Roster with no quick UI zero-token re-probe/reset button before Swarm starts.
   - Widening `allowed_paths` to one monolithic `tests/test_taskflow.py` across unrelated tasks serializes parallel execution; Orchestrator planning needs explicit guidance to favor disjoint per-module test files (`tests/test_<module>.py`) unless breaking shared suites.
5. **Expressive Role-Locked Bot Choreography & Human-Readable Tickers (`styles.css`, `app.js`):**
   - `agy` verifiers emit `validating: 1` followed by `thinking: 40+` deltas and `codex` workers emit `reading: 8-12` (mapped to `thinking`), flattening all roles into `thinking` ~80-98% of wall time.
   - All bots share one silhouette with tiny motion amplitudes (`3px` bob, `-5deg..+7deg` arms), making roles and states hard to distinguish.
   - Raw internal tool identifiers (`mcp_tool_call`, `read_file`, `command_execution`) appear verbatim instead of concise human-readable captions (`Inspecting diff`, `Reading files`, `Running checks`).

### Approaches Considered & Locked Selection
- **Approach A — Contract-Preserving Additive Layer + Pure-DOM Choreography *(Selected & Locked)*:**
  - Keep `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), existing SQLite schemas (`0` new DDL migrations), adapter `StreamEvent.detail` parser contracts, exact `6` UI `role="tab"` tabs, `5`-tool `rika mcp`, and exact `7` Python runtime dependencies untouched.
  - Expose Swarm concurrency/test-parallel config via `GET/POST /api/swarm/config` + `rika swarm config`, add zero-token health re-probe/reset via `POST /api/agents/health-check` + `POST /api/agents/{agent_name}/health-check` + `rika doctor --reset-health`, add fair least-used + load-aware scheduling across workers and verifiers, and upgrade Orchestrator prompts for disjoint per-module test files.
  - Deliver pure-DOM UI choreography (**Option A — Fixed Slot Bay** + **Option 1 — Distinct Role Chassis, Role-Locked Primary Pose & Human-Readable Captions**) reconciled in-place via `app.js` and `styles.css`.
- **Approach B — Expand `/api/state` & `/api/swarm` Payloads + SQLite `worker_slot` Column *(Rejected)*:**
  - Adds a 6th key to `read_swarm_state()`, a 13th key to `collect_room_state()`, and migrates `swarm_tasks` to store `worker_slot`. Rejected because it breaks preserved contracts and adds DB migration surface for presentation state that Approach A resolves cleanly without schema changes.

### User-Locked Sub-Decisions
- **Worker Pool Layout:** **Option A — Fixed Slot Bay** (`max_total_workers` persistent numbered slots; `VERIFYING` tasks stay in their slot on the original worker bot in a dimmed `"Handed off -> Verifier"` pose while `VERIFIER & BRANCH` is the sole owner of active verification visuals).
- **Bot Choreography:** **Option 1 — Distinct Role Chassis + Role-Locked Primary Pose + Sub-Activity Accents + Human-Readable Captions** (Commander Orchestrator, Forge-Mech Worker, Aegis-Inspector Verifier, Scholar Council bot).
- **Concurrency Defaults & Guardrails:** Keep conservative `.rika/config.toml` defaults (`max_concurrent_per_cli = 1`, `max_total_workers = 3`, `test_parallel = False`), bounded at write/start/runtime execution boundaries to `max_concurrent_per_cli` in `1..4` and `max_total_workers` in `1..6`.
- **Agent Health Recovery:** **Option A — Zero-Token Re-Probe + Reset** (`check_health(smoke=False)`, resetting `agent_health` to `READY` under lease strictly when `found is True and authenticated is True`, never clearing active unexpired `429 RATE_LIMITED` cooldowns).
- **Git Baseline:** Hold local commit `c4d8070` and push together with Wave 9 (`v0.7.0`).

### Preserved Contracts, Non-Goals & Anti-Goals
- **Preserved Contracts:** `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), all SQLite table definitions (`0` DDL changes), `?mode=ro` reader compatibility, adapter `StreamEvent.detail` formats, exact `6` UI `role="tab"` tabs, `5`-tool read-only `rika mcp`, exact `7` runtime deps in `pyproject.toml`, strict CSP (`default-src 'self'`, `0` `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval(`/`.style.`/`style=`/`on*=`, `0` SVG `<defs>` IDs, all CSS `display:` rules strictly before `.hidden { display: none; }`, compositor-only `@keyframes` `transform`/`opacity` `>= 0.5s`, `--rika-delay`, `body.motion-paused .rika-anim`), and no `.ai-context/` (`ai-wrap`).
- **Non-Goals:** Local LLMs, extra LLM calls, Node/Vite build pipelines, Electron/Tauri wrappers, bypassing auth checks on unauthenticated CLIs, or multi-room workspaces.
- **Anti-Goals:** Clearing `ERROR` status when a CLI binary is missing or unauthenticated; clearing active unexpired `429` cooldowns during zero-token health checks; mutating scheduler counters on read-only previews; tearing down `<svg>` nodes on task transitions; or rejecting legacy `.rika/config.toml` files on read.

---

## 2. Deliverable 1 — Parallel Concurrency Controls, Fair Scheduling & Disjoint Test Planning

### 2.1 Bounded Config Validation & Legacy Compatibility (`src/rika/config.py`, `src/rika/swarm.py`, `src/rika/ui_server.py`)
Define explicit module-level upper-bound constants in `src/rika/config.py`:
- `MAX_CONCURRENT_PER_CLI_CAP = 4`
- `MAX_TOTAL_WORKERS_CAP = 6`
- **Backward-Compatible Reads (`config.py`):** Keep `SwarmConfig.max_concurrent_per_cli: int = Field(default=1, ge=1)`, `SwarmConfig.max_total_workers: int = Field(default=3, ge=1)`, and `_validate_agent_identifier()` unchanged on read so any pre-existing `.rika/config.toml` (including legacy values `> 4` / `> 6` or custom agent keys) still loads cleanly across `status`, `doctor`, `council`, and `ui`.
- **Write/Endpoint Reserved Name Guard:** Reject `"health-check"` (case-insensitive) alongside `"rika"` at write/endpoint boundaries (`settings._validate_agent_update_args`, `settings.reprobe_agent_health`, `ui_server.update_agent_endpoint`, `swarm.update_swarm_config`), returning `400` (`ValueError` / `SwarmError`) so `POST /api/agents/HEALTH-CHECK` fails deterministically and never collides with `/api/agents/health-check`.
- **Symmetric Write, Start & Runtime Caps:**
  - Reject explicit inputs outside `1 <= max_concurrent_per_cli <= MAX_CONCURRENT_PER_CLI_CAP` and `1 <= max_total_workers <= MAX_TOTAL_WORKERS_CAP` with `400` across `swarm.update_swarm_config()`, `swarm._resolve_swarm_roles_and_workers()` (when `max_workers is not None`), `ui_server._SwarmConfigPayload`, `ui_server._SwarmStartPayload`, `cli.py:swarm config`, and `cli.py:swarm start --max-workers`.
  - Clamp legacy `.rika/config.toml` and pre-Wave-9 resumed run values symmetrically at runtime:
    - `_resolve_swarm_roles_and_workers()`: when `max_workers is None`, clamp `min(int(cfg.swarm.max_total_workers), MAX_TOTAL_WORKERS_CAP)`.
    - `_SwarmRuntime.__init__()`: clamp `max_workers = max(1, min(int(run["max_total_workers"]), MAX_TOTAL_WORKERS_CAP))` for `self.slot_queue`, and compute `self.effective_per_cli_cap = max(1, min(int(cfg.swarm.max_concurrent_per_cli), MAX_CONCURRENT_PER_CLI_CAP))` for `self.cli_semaphores`, `_select_worker_agent()`, and `select_verifier_agent()`.
- `BakeoffConfig.test_parallel: bool = False` (default unchanged).

### 2.2 Read & Update Swarm Configuration (`src/rika/queries.py`, `src/rika/swarm.py`, `src/rika/ui_server.py`, `src/rika/cli.py`)
- **`queries.read_swarm_config(repo_root: Path) -> dict[str, Any]`** (exported in `queries.__all__`):
  - Uses `prepare_domain_config(repo_root)` (read-only containment check, zero DB writes).
  - Returns `{**cfg.swarm.model_dump(), "test_parallel": bool(cfg.bakeoff.test_parallel)}`.
- **`swarm.update_swarm_config(...) -> dict[str, Any]`** signature extended cleanly:
  ```python
  def update_swarm_config(
      repo_root: Path,
      *,
      orchestrator_agent: str | None = None,
      verifier_agent: str | None = None,
      max_concurrent_per_cli: int | None = None,
      max_total_workers: int | None = None,
      test_parallel: bool | None = None,
  ) -> dict[str, Any]:
  ```
  - Rejects (`SwarmError`, `400`) when all five parameters are `None`.
  - Rejects (`400`) `isinstance(val, bool)` or `< 1` or `> cap` for `max_concurrent_per_cli` (`1..4`) and `max_total_workers` (`1..6`), and rejects non-`bool` values for `test_parallel`.
  - Preserves existing `RUNNING`/`PAUSING` `409 Conflict` guard both pre-lease and inside `db.lease_session("swarm_ctrl", ...)`.
  - Updates `cfg.swarm` (`orchestrator_agent`, `verifier_agent`, `max_concurrent_per_cli`, `max_total_workers`) and `cfg.bakeoff` (`test_parallel`), persists atomically via `save_config(rika_dir, updated_cfg)`, and returns `{**updated_swarm.model_dump(), "test_parallel": bool(updated_bakeoff.test_parallel)}`.
- **HTTP Route (`src/rika/ui_server.py`):**
  - Consolidate `/api/swarm/config` into a single `Route("/api/swarm/config", swarm_config_endpoint, methods=["GET", "POST"])` dispatcher:
    - On `GET`: calls `await anyio.to_thread.run_sync(queries.read_swarm_config, resolved_repo)` under `_error_response_for_exception` mapping (`200` JSON with `Cache-Control: no-store`, inheriting `_SecurityMiddleware` auth/Host checks).
    - On `POST`: validates `_SwarmConfigPayload` (`extra="forbid", strict=True`; updated `_validate_fields` error message listing all 5 fields) and calls `_run_swarm_control(..., update_swarm_config(...), wake=False)`.
- **CLI Parity (`src/rika/cli.py`):**
  - Add `rika swarm config` subcommand on `swarm_app`:
    - Options: `--orchestrator` (`str | None = None`), `--verifier` (`str | None = None`), `--max-workers` (`int | None = None`, `min=1, max=6`), `--max-concurrent-per-cli` (`int | None = None`, `min=1, max=4`), `--test-parallel / --no-test-parallel` (`bool | None = None`), `--json` (`bool = False`).
    - Enforce `_reject_if_nested("swarm config")`.
    - When all mutation options are `None`, read via `queries.read_swarm_config(Path.cwd())` (read-only); when any mutation option is provided, call `swarm.update_swarm_config(...)`.
    - Emit compact key=value text summary or `json.dumps(cfg_dict, indent=2)` when `--json` is passed.

### 2.3 Fair Least-Used & Load-Aware Cross-Role Scheduling (`src/rika/swarm.py`)
Eliminate fixed config-index starvation (`0=agy, 1=codex, 2=claude`), prevent stale/broken `ERROR` CLIs from burning retries or deadlocking the event loop, and prevent cross-role verifier head-of-line blocking:
- **Seeded Fairness Counters (`_SwarmRuntime.__init__()`):**
  - Initialize `self.cli_dispatch_counts: dict[str, int] = {name: 0 for name in cfg.agents}`. Seed from existing `db.list_swarm_task_attempts(self.run_id)` rows (`w = att.get("worker_agent")`, skipping empty/`None` values and `outcome == "RATE_LIMITED"` attempts, updating `counts[w] = counts.get(w, 0) + 1` safely even if an old agent was removed from `config.toml`).
  - Add `_record_worker_dispatch(self, worker_agent: str) -> None`, called strictly inside `_run_task_pipeline()` right as the worker turn reserves/starts (post-`bootstrap_cmd` and post-`_reserve_llm_turn()`), so pre-semaphore/bootstrap aborts and read-only `_select_worker_agent()` calls never skew fairness counts.
  - Initialize per-role fault tracking:
    - `self.cli_consecutive_worker_errors: dict[str, int] = {name: 0 for name in cfg.agents}` and `self.run_excluded_workers: set[str] = set()`
    - `self.cli_consecutive_verifier_errors: dict[str, int] = {name: 0 for name in cfg.agents}` and `self.run_excluded_verifiers: set[str] = set()`
    - `self.cli_avail_event: asyncio.Event = asyncio.Event()` (set synchronously via `cli_avail_event.set()` whenever any role decrements `active_cli_counts` / exits `cli_semaphores` or when abort/teardown latches).
- **Startup Stale-`ERROR` Auto-Heal (`async def _SwarmRuntime.run()`):**
  - Execute concurrently (`asyncio.gather`) at the start of `async def run()` **strictly after** `self.heartbeat_task` has started (preventing `_LEASE_TTL_SEC` expiry), before Cycle 0 / resume dispatch.
  - Probe only enabled agents whose `db.get_agent_health(name)` shows `status == "ERROR"` and `cooldown_until is None` via `await adapter.check_health(smoke=False)` (`0` LLM tokens), wrapping each probe in `try/except (ValueError, OSError)` so a broken binary leaves that CLI `ERROR` without aborting Swarm startup.
  - When `found is True and authenticated is True`, clear its stale error via `db.clear_cooldown(name, lease_token=self.lease_token)` (preserving `reported_model`; never clearing unexpired `cooldown_until`).
- **Role-Scoped Circuit Breakers:**
  - Whenever a worker turn fails (`turn_err is not None` and not `RATE_LIMITED`), increment `cli_consecutive_worker_errors[agent]`; reset to `0` on worker turn success (`turn_err is None`). When `>= 2` and at least one other enabled CLI is not in `run_excluded_workers`, add `agent` to `self.run_excluded_workers`.
  - Whenever a verifier turn fails (non-`RATE_LIMITED` `turn_err` or drift violation), increment `cli_consecutive_verifier_errors[agent]`; reset to `0` on verifier turn success. When `>= 2` and at least one other enabled CLI is not in `run_excluded_verifiers`, add `agent` to `self.run_excluded_verifiers`.
  - Keeping `run_excluded_workers` and `run_excluded_verifiers` role-scoped prevents a `WORKTREE_WRITE` failure on `agy` from bricking `READ_ONLY` cross-CLI verification in a 2-CLI room (`agy`, `codex`)!
- **Fair Worker Selection & Event-Loop Deadlock Guard (`_select_worker_agent()`, `_dispatch_ready_tasks()`, `run()`):**
  - Let `effective_workers = [n for n in enabled if n not in self.run_excluded_workers] or enabled`.
  - In `_select_worker_agent(self, task: dict[str, Any]) -> str | None`: filter `effective_workers` by `active_cli_counts[name] < self.effective_per_cli_cap` and `health.get("cooldown_until") is None`, and sort by:
    `(health_rank, busy, pref_rank, dispatches, idx, name)`
    where:
    1. `health_rank = 1 if str(health.get("status") or "").upper() == "ERROR" else 0` (`READY` strictly ahead of `ERROR`)
    2. `busy = self.active_cli_counts.get(name, 0)` (spreads across idle CLIs before stacking when `cap > 1`)
    3. `pref_rank = 0 if preferred and name == preferred else 1`
    4. `dispatches = self.cli_dispatch_counts.get(name, 0)` (least-used fairness)
    5. `idx`, `name` (deterministic tie-break)
  - In `_dispatch_ready_tasks()` and `_SwarmRuntime.run()`: compute `all_cooled` and `_compute_cooldown_wait(...)` strictly over `effective_workers` (never counting `run_excluded_workers` `ERROR` CLIs as uncooled idle capacity!). Additionally, in `run()`, if `dispatched == 0 and saw_ready_task and not self.active_worker_tasks and not all_cooled`, `await self._sleep_interruptibly(0.5)` (never busy-spin `continue` without an `await`).
- **Load-Aware Late-Binding Verifier Selection (`select_verifier_agent()`, `_run_tier2_verifier_loop()`):**
  - Extend `select_verifier_agent()` with optional keyword-only `active_cli_counts: dict[str, int] | None = None, max_concurrent_per_cli: int = 1` (preserving default `None` for existing unit tests).
  - Rank healthy non-excluded cross-CLI peers by `(health_rank, tier_busy, active_count, pref_rank, idx, peer)` where `health_rank = 1 if status == "ERROR" else 0`, `tier_busy = 0 if active_count < max_concurrent_per_cli else 1`, `active_count = active_cli_counts.get(peer, 0)`, `pref_rank = 0 if peer == preferred else 1`.
  - Inside `_run_tier2_verifier_loop()`:
    - Compute `verifier_exclude = excluded | self.run_excluded_verifiers` only when at least one non-excluded cross-CLI peer exists in `peer_pool` (`[p for p in peer_pool if p not in verifier_exclude]`); otherwise fall back to `excluded` (so `run_excluded_verifiers` never falsely blocks the last cross-CLI peer, while temporary `429` cooldowns wait cleanly via `_compute_cooldown_wait()`).
    - **Late-binding semaphore availability (`cli_avail_event`):** Before writing `task.verifier_agent` or incrementing `active_cli_counts`, check if the selected cross-CLI peer has `active_cli_counts[peer] < self.effective_per_cli_cap`. If all healthy cross-CLI peers are currently saturated (`active >= cap`), clear `self.cli_avail_event.clear()`, re-check saturation, and wait via `asyncio.wait_for(self.cli_avail_event.wait(), timeout=_MAX_COOLDOWN_POLL_SLICE_SEC)` (checking `_is_teardown_active()` / `abort_mode` on each wakeup) before re-running `select_verifier_agent()`, so whichever cross-CLI peer frees first claims the task immediately without head-of-line blocking!
    - Preserve existing `SELF_VERIFIED` fallback rules (`allow_self_on_single_healthy=(is_single_cli_room or not excluded)`) when no cross-CLI peer exists or all cross-CLI peers failed/cooled during the task's failover loop.

### 2.4 Disjoint Per-Module Test-File Planning Guidance (`src/rika/prompts.py`)
Update `_SWARM_ORCHESTRATOR_PROTOCOL` (`## Planning Rules`):
- Instruct the Orchestrator to **prefer disjoint per-module test files** (e.g., `tests/test_<module>.py`) for independent/new feature tasks so unrelated modules never collide on `allowed_paths` locks and execute concurrently.
- Explicitly constrain coupled-test widening: widen `allowed_paths` to include an existing shared test file **only** when a breaking change genuinely invalidates existing tests in that file — never attach a single monolithic test file across unrelated parallel tasks.

---

## 3. Deliverable 2 — Zero-Token Agent Health Re-Probe & Recovery

### 3.1 Shared Layer 1 Helper & `reprobe_agent_health` (`src/rika/settings.py`, `src/rika/db.py`)
- **Raw Dirty-Row Inspection (`src/rika/db.py`):**
  - Because `ReadOnlyDatabase.list_agent_health()` projects expired `RATE_LIMITED` rows in memory (`_project_health_row`), add `ReadOnlyDatabase.list_dirty_agent_names(agent_names: list[str] | None = None, *, include_active_cooldown: bool = False, now_utc: datetime | None = None, room_id: str = "default") -> set[str]`.
  - Inspects raw SQLite columns on `agent_health`: returns agent names where `(status != 'READY' OR cooldown_until IS NOT NULL OR last_error IS NOT NULL)` — and when `include_active_cooldown=False` (default), **excludes** rows whose `cooldown_until` is strictly `> now_utc` (active unexpired 429 cooldowns must NOT be silently wiped by zero-token health checks!). Returns `set()` safely on missing tables/0-byte DBs.
- **Shared Layer 1 Reset Helper (`src/rika/settings.py`):**
  - Extract `clear_agent_health_rows(repo_root: Path, targets: list[str] | str, *, lease_command: str = "health_check", reconcile_recovery: bool = False, preserve_active_cooldown: bool = True) -> dict[str, Any]`:
    - Validates containment via `queries.prepare_domain_config(repo_root)`.
    - **Zero-write fast path (strictly when `reconcile_recovery=False`):** Inspect `ReadOnlyDatabase(db_path).list_dirty_agent_names(..., include_active_cooldown=not preserve_active_cooldown)`. If no targeted rows are dirty on disk, return `{"cleared_count": 0, "cleared_agents": []}` without acquiring a lease or opening a write transaction.
    - **Recovery-first path (when `reconcile_recovery=True`, used by CLI `doctor --reset-health` & `status --clear-cooldown`):** Always run `db.reconcile_startup_recovery(reap_process_tree)` and acquire `db.lease_session(lease_command, ...)` unconditionally so crashed-room/round/worktree recovery and active-lease semantics remain 100% preserved even when `agent_health` rows happen to be clean.
    - Inside the lease: re-evaluate live DB state for each target (`preserve_active_cooldown=True` skips any agent that acquired an active unexpired `cooldown_until > now_utc` during async probing), call `db.clear_cooldown(target, lease_token=token)` (preserving `reported_model`), and resolve `cleared_agents` deterministically from the pre-clear dirty set for `"all"` or the updated targets.
- **Zero-Token Re-Probe (`src/rika/settings.py`):**
  ```python
  async def reprobe_agent_health(
      repo_root: Path,
      agent_name: str | None = None,
  ) -> dict[str, Any]:
  ```
  - Calls `_, _, _, db_path, cfg = await asyncio.to_thread(queries.prepare_domain_config, repo_root)`.
  - If `agent_name is not None`: validate `AGENT_NAME_RE.fullmatch(agent_name)` and `agent_name.lower() != "health-check"` (`ValueError` -> `400`), raise `KeyError(f"Unknown agent '{agent_name}'.")` (`404`) if unknown; target `[agent_name]`. Else target `list(cfg.agents.keys())`.
  - **Pre-Probe Lease Guard:** Read `ro_db.is_lease_active()` and `ro_db.list_dirty_agent_names(enabled_targets, include_active_cooldown=False)`: if an active lease is held **and** at least one targeted enabled agent has a clearable dirty row on disk, raise `LeaseError` (`409 Conflict`) immediately before spawning diagnostic subprocesses.
  - **Concurrent Zero-Token Probes (`smoke=False`):**
    - Disabled targets skip subprocesses: `{"agent_name": name, "adapter": profile.adapter, "enabled": False, "found": False, "authenticated": None, "version": None, "ok": False, "reset": False, "detail": "Disabled in config.toml"}`.
    - Enabled targets run `await adapter.check_health(smoke=False)` (`0` LLM tokens). On `(ValueError, OSError)` exception: `{"agent_name": name, "adapter": profile.adapter, "enabled": True, "found": False, "authenticated": None, "version": None, "ok": False, "reset": False, "detail": redact_secrets(str(exc))}`.
    - Passed condition: `health.found is True and health.authenticated is True`.
  - **Conditional Lease-Fenced Reset:** For passed targets present in clearable dirty rows, call `await asyncio.to_thread(clear_agent_health_rows, repo_root, passed_dirty, lease_command="health_check", reconcile_recovery=False, preserve_active_cooldown=True)` (updating `reset: True` only for agents in `cleared_agents`). Active unexpired `429 RATE_LIMITED` cooldowns and failed probes (`not found` or `authenticated is not True`) are **never** cleared.
  - Returns `{"checked_at": utc_now_iso(), "reset_count": int, "agents": {name: {...}}}` ordered by `cfg.agents`.

### 3.2 HTTP Endpoints (`src/rika/ui_server.py`)
- Register routes in exact order (static route **before** `{agent_name}` parameterized route):
  1. `Route("/api/agents/health-check", reprobe_all_agents_endpoint, methods=["POST"])`
  2. `Route("/api/agents/{agent_name}", update_agent_endpoint, methods=["POST"])` (explicitly rejecting `agent_name.lower() == "health-check"` with `ValueError` -> `400`)
  3. `Route("/api/agents/{agent_name}/health-check", reprobe_agent_endpoint, methods=["POST"])`
- Both health-check handlers validate `_EmptyPayload.model_validate(await _parse_json_object(request))`, invoke `await settings.reprobe_agent_health(resolved_repo, agent_name=...)` inside `_error_response_for_exception` (`KeyError -> 404`, `LeaseError -> 409`, `ValueError -> 400`), return `200` JSON with `_redact_json_value(result)`, and inherit `_SecurityMiddleware` auth/CSRF.

### 3.3 CLI Parity (`src/rika/cli.py`)
- Add `--reset-health` (`bool = False`) flag to `rika doctor`:
  - When `--reset-health` is `True`: resolve `repo_root = queries_mod.resolve_repo_root(pinned_repo=Path.cwd())` **before** loading `cfg` (preserving subdirectory invocation consistency and failing cleanly with exit `1` if uninitialized or containment fails).
  - Collect enabled agents whose probe passed (`probe_error is None and health is not None and health.found and health.authenticated is True`, and if `smoke` is `True`, also `not _smoke_failed(health, probe_error)`).
  - Delegate resetting to `settings.clear_agent_health_rows(repo_root, passed_agents, lease_command="doctor", reconcile_recovery=True, preserve_active_cooldown=True)` inside a clean error handler mapping `(LeaseError, QueryError, SymlinkEscapeError, sqlite3.Error, OSError)` to `err=True` + exit `1`, and print `Reset health to READY for N agent(s): ...` (or `none`).
- Refactor `rika status --clear-cooldown` to reuse `settings.clear_agent_health_rows(..., lease_command="status", reconcile_recovery=True, preserve_active_cooldown=False)` (preserving explicit manual override of cooldowns and all existing CLI output/error semantics).

### 3.4 UI Roster Health Controls (`src/rika/static/{index.html,app.js,styles.css}`)
- **`index.html`:** In `.roster-controls` alongside `#detect-models-btn`, add:
  ```html
  <button id="check-health-btn" type="button" class="btn btn-small btn-secondary">
    Check Health
  </button>
  ```
- **`app.js`:**
  - Add `healthCheckInFlight = false`, `reprobingAgents = Object.create(null)`, and `swarmConfigInFlight = false`.
  - Add `syncHealthButtons()` called on click/completion (`try ... finally`), inside `setActionsDisabled()`, `updateAgentRow()`, `applySnapshot()`, and `DOMContentLoaded`:
    - `#check-health-btn`: disabled when `!lastSnapshot || enabledCount === 0 || healthCheckInFlight || Object.keys(reprobingAgents).length > 0 || actionInFlight || swarmConfigInFlight || Boolean(lastSnapshot.lease_active)`; text `"Checking..."` when `healthCheckInFlight`, else `"Check Health"`.
    - Per-row `reprobeBtn` (`class="btn btn-small btn-secondary agent-reprobe-btn"`): appended **after** `configureBtn` inside `.agent-pill-badges` (preserving `collectByTag(li, "button")[0] === configureBtn`!), visible (`!hidden`) strictly when `Boolean(agent && agent.enabled) && !Boolean(agent && agent.cooldown_until) && (status === "ERROR" || Boolean(agent && agent.last_error))`; disabled when `healthCheckInFlight || Boolean(reprobingAgents[name]) || Boolean(savingAgents[name]) || actionInFlight || swarmConfigInFlight || Boolean(lastSnapshot && lastSnapshot.lease_active)`; text `"Checking..."` when `reprobingAgents[name]`, else `"Re-probe"`.
  - Update `syncEditorButtons(refs, name)` so `saveBtn` is also disabled while `healthCheckInFlight || Boolean(reprobingAgents[name])`.
  - Add `reprobeAgentHealth(agentNameOrNull)` (`try ... finally`):
    - Calls `POST /api/agents/health-check` (or `POST /api/agents/{name}/health-check`) with `{}`.
    - Updates `#action-feedback` deterministically:
      - Single agent: if `ok && reset` -> `"Health check ok: reset <name> to READY."`; if `ok && !reset` -> `"<name> is healthy (READY)."`; if `!ok` -> `"Health check failed for <name>: <detail>"` (`"err"`).
      - All agents: if `enabledEntries.length === 0` -> `"No enabled agents to check."` (`"info"`); else if `failedNames.length > 0` -> `"Health check complete: M healthy, K failed (<names>)."` (`"err"` if `healthyCount === 0` else `"info"`); else if `reset_count > 0` -> `"Health check ok: reset N agent(s) to READY."` (`"ok"`); else `"Health check complete (all enabled agents healthy)."` (`"ok"`).
    - Calls `await fetchState()`.

---

## 4. Deliverable 3 — Topbar Live Swarm Status, Swarm Config UI, Fixed Slot Bay & Single-Owner Verifier

### 4.1 Topbar Live Swarm Status (`src/rika/static/{app.js,styles.css}`)
- Update `renderRoomState(state, swarmState)`:
  - Called from both `applySnapshot(state)` (passing `state, lastSwarmState`) and `applySwarmState(swarmState)` (passing `lastSnapshot, swarmState`).
  - Guard `if (state && typeof state === "object")` around room-field updates (`#room-name-badge`, `#room-phase`, `#room-round`, `#room-decisions-rev`, `#room-quorum`) so an early `swarm` SSE event before `snapshot` (`lastSnapshot === null`) **never** throws or resets phase/round/quorum.
  - Determine `runStatus = swarmState && swarmState.run && swarmState.run.status ? String(swarmState.run.status).toUpperCase() : ""`.
  - If `runStatus === "RUNNING" || runStatus === "PAUSING"`:
    - Set `#room-status` `textContent` to `"SWARM " + runStatus` (`SWARM RUNNING` / `SWARM PAUSING`) and add class `status-live-swarm` on `#room-status`.
  - Else:
    - Set `#room-status` `textContent` to `state && state.room && state.room.status ? String(state.room.status) : "-"` and remove `status-live-swarm`.
- In `styles.css`, style `.status-live-swarm` with crisp cyan/amber emphasis matching active Swarm badges.

### 4.2 Swarm Composer Config Controls (`src/rika/static/{index.html,app.js,styles.css}`)
- **`index.html` (`#swarm-form`):**
  - Rename `#swarm-config-btn` label to `Save Swarm Config` (preserving `id="swarm-config-btn"` and `data-swarm-action="config"`).
  - Add `.swarm-composer-config-row` below `.swarm-composer-row`:
    - `<label for="swarm-max-workers">Max Workers</label>` + `<input id="swarm-max-workers" type="number" min="1" max="6" step="1" value="3" class="input-text input-num" />`
    - `<label for="swarm-per-cli-cap">Per-CLI Cap</label>` + `<input id="swarm-per-cli-cap" type="number" min="1" max="4" step="1" value="1" class="input-text input-num" />`
    - `<label class="checkbox-row" title="Run Tier-1 lint/test checks concurrently across isolated worktrees (disable if tests share a local port or DB)"><input id="swarm-test-parallel" type="checkbox" /><span>Parallel Tier-1</span></label>`
    - `<span id="swarm-concurrency-hint" class="meta-text swarm-concurrency-hint hidden"></span>`
- **`app.js`:**
  - Add `lastSwarmConfig = null` and `swarmConfigDirty = false`.
  - Mark `swarmConfigDirty = true` on `input`/`change` events on `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `#swarm-orchestrator-select`, `#swarm-verifier-select`.
  - Add `updateSwarmConcurrencyHint()` called inside `fetchSwarmConfig()`, `applySnapshot()`, and on `#swarm-max-workers`/`#swarm-per-cli-cap`/`#swarm-test-parallel` `input`/`change`:
    - Reads current worker/per-CLI values and `enabledCount` (from `lastSnapshot && Array.isArray(lastSnapshot.agents)`, returning hidden if `!lastSnapshot` or `enabledCount < 1`).
    - When legacy `lastSwarmConfig` exceeds caps (`> 6` or `> 4`) or when `workers > enabledCount * perCliCap`, surfaces an accurate non-contradictory segmented hint (e.g. `"Max 3 concurrent worker LLM turns (3 CLIs x 1 per-CLI); up to 6 pipelined slots across coding, Tier-1, and verifying"` plus `"Legacy config exceeds 1..6 / 1..4 caps"` if applicable), else `.hidden`.
  - Add `fetchSwarmConfig(options)`: `GET /api/swarm/config` (`silent: true` on `DOMContentLoaded` so Node VM tests asserting `#action-feedback` stays `.hidden` remain unbroken!), sets `lastSwarmConfig`, syncs `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, and role selects when `!swarmConfigDirty`, calls `updateSwarmConcurrencyHint()`, and calls `renderSwarmTopology(lastSwarmState)` if present. Also called on `#refresh-state-btn` click and after `POST /api/swarm/config` succeeds (`swarmConfigDirty = false`).
  - Fix `DOMContentLoaded` race in `renderSwarmRoleSelects(state)`: when `!swarmConfigDirty && lastSwarmConfig`, prefer `lastSwarmConfig.orchestrator_agent` and `lastSwarmConfig.verifier_agent` (when present in `names`) instead of `names[fallbackIdx]`.
  - **Strict Integer Validation & Legacy Pass-Through:**
    - `parseBoundedIntInput(el, label, min, max, legacyRaw)`:
      - Trims `el.value`. If `!el` or `raw === ""` (empty / legacy stub), returns `{ status: "empty", value: null }`.
      - Validates `/^\d+$/.test(raw)` and `min <= num <= max`. If invalid: if `legacyRaw !== undefined && raw === String(legacyRaw)` (an untouched out-of-range legacy value from `config.toml`), returns `{ status: "legacy_unchanged", value: null }` so users can still save `Verifier` or `Parallel Tier-1` changes without being locked out; otherwise returns `{ status: "invalid", error: label + " must be an integer between " + min + " and " + max + "." }`.
      - Otherwise returns `{ status: "valid", value: num }`.
    - `#swarm-config-btn` click: validates `#swarm-max-workers` (`1..6`) and `#swarm-per-cli-cap` (`1..4`). If either returns `"invalid"`, displays `"err"` feedback and aborts. If an existing browser input was explicitly cleared by the user (`status === "empty"` when `lastSwarmConfig` had populated it and `el` is a real non-stub input with `el.id` set and user dirtied it), also reject with `"err"` feedback; otherwise omit `empty`/`legacy_unchanged` fields and send `orchestrator_agent`, `verifier_agent`, valid integer caps, and `test_parallel` under `swarmConfigInFlight = true` (`try ... finally` calling `syncHealthButtons()` + `updateSwarmAvailability()`).
    - `#swarm-form` submit: validates `#swarm-max-workers` (`1..6`); aborts with `"err"` feedback on `"invalid"`, includes `max_workers` when `"valid"`, and omits/`null` when `"empty"` or `"legacy_unchanged"` (runtime clamps safely).
  - Update `formatActionFeedback("/api/swarm/config", ...)` to include `workers: <N>, per-CLI: <M>, parallel Tier-1: <on|off>`.
  - Update `evaluateSwarmButton(action, ...)`: `"config"` is disabled while `swarmConfigInFlight || actionInFlight || healthCheckInFlight || isLiveRun` (hint `"Pause or finish swarm before saving config"` during live runs) or external lease; `"start"` is likewise disabled while `swarmConfigInFlight || healthCheckInFlight`.

### 4.3 Fixed Slot Bay & Single-Owner Verifier Handoff (`src/rika/static/{app.js,styles.css}`)
- **Slot Count & Sanitized Persistent Slot Affinity (`sessionStorage` + Attempt Order):**
  - Compute `configuredSlots = clampInt((run && run.max_total_workers) || (lastSwarmConfig && lastSwarmConfig.max_total_workers) || 3, 1, 6)`.
  - Active tasks are tasks with `status === "RUNNING" || status === "VERIFYING"`.
  - Define an open attempt strictly as `!att.finished_at && String(att.outcome || "").toUpperCase() === "RUNNING"` (matching `db.py` where `outcome` is `NOT NULL` `'RUNNING'` until finished). Order unassigned active tasks by earliest open attempt `id` (or `started_at`), falling back to `Number(task.id)` ascending.
  - `slotCount = Math.max(configuredSlots, activeTasks.length)`.
  - Persist `swarmSlotMap` (`taskId -> slotIndex`) both in memory and in `sessionStorage` (`rika.swarmSlots.<run_id>`, wrapped in `try/catch`; cleared when `run` is null or `run.id` changes):
    - On restore, validate that parsed JSON is a non-null plain object, each value is an integer `0 <= slot < slotCount`, and each `slot` is assigned to **at most one** active task (rejecting duplicates cleanly).
    - Retain valid mappings for still-active tasks, then assign unassigned active tasks to the lowest unoccupied slot `0 .. slotCount - 1`.
  - `topoKey` becomes `[run ? String(run.id || "") : "", String(slotCount)].join("|")`. Reconciling `slots[0..slotCount-1]` in-place guarantees **zero `<svg>` teardown** across `RUNNING -> VERIFYING -> FINISHED` transitions and dynamic task starts.
- **Three Worker Bay States (`data-bot-role="worker"` ALWAYS — NEVER `"verifier"`):**
  1. **`RUNNING` task:**
     - Set `card.dataset.taskId = String(task.id)` and `card.setAttribute("data-task-id", String(task.id))`.
     - `card` & `botSvg`: `data-bot-role="worker"`, `data-bot-state=resolveChibiBotState(live.activity, "worker")`, `data-bot-active=String(Boolean(live.active))`, `data-adapter=resolveAgentAdapter(workerAgent)`.
     - Header: `Slot <i+1> | #<id> <task_key>` + `RUNNING` badge.
     - Ticker: `formatActivityCaption(live.detail, live.activity, "worker")`.
     - Meta: `worker: <workerAgent> | paths: <pathsText>`.
  2. **`VERIFYING` task (Worker Handoff State):**
     - Set `card.dataset.taskId = String(task.id)` and `card.setAttribute("data-task-id", String(task.id))`.
     - Resolve `verAgent = String(task.verifier_agent || (run && run.verifier_agent) || standbyVerAgent || "codex")` and `handoffWorkerAgent = String(task.assigned_agent || task.preferred_agent || "worker")`.
     - `card` & `botSvg`: `data-bot-role="worker"`, `data-bot-state="handoff"`, `data-bot-active="false"`, `data-adapter=resolveAgentAdapter(handoffWorkerAgent)`.
     - Card classes: `"swarm-worker-card state-handoff is-handoff"`.
     - Header: `Slot <i+1> | #<id> <task_key>` + `VERIFYING` badge.
     - Ticker: `"Handed off \u2192 " + verAgent`.
     - Meta: `worker: <handoffWorkerAgent> \u2192 verifier: <verAgent>`.
     - Never renders verifier shield, `^ ^` `done` eyes, `"Turn completed"`, or verifier tool tickers (`mcp_tool_call`).
  3. **Empty Slot:**
     - Clear `delete card.dataset.taskId` and `card.removeAttribute("data-task-id")` so stale `[data-task-id]` selectors never match recycled empty slots.
     - Consistent terminal/idle mapping (`stalledOrFailed = runStatus === "FAILED" || runStatus === "INTERRUPTED" || (!isLiveRun && stalledCount > 0)`):
       - `emptyState = stalledOrFailed ? "fault" : (runStatus === "COMPLETED" || (tasks.length > 0 && finishedCount === tasks.length)) ? "done" : "idle"`.
     - `card` & `botSvg`: `data-bot-role="worker"`, `data-bot-state=emptyState`, `data-bot-active="false"`, `data-adapter="neutral"`.
     - Card classes: `"swarm-worker-card is-empty-slot state-" + (emptyState === "fault" ? "error" : emptyState)`.
     - Header: `Slot <i+1>` + badge (`DONE` if `emptyState === "done"`, `FAULT` if `emptyState === "fault"`, else `IDLE`).
     - Ticker: `"All tasks verified"` (`done`), `"Run halted"` (`fault`), `"Waiting for queued task"` (active run with queued tasks), or `"Idle slot"`.
     - Meta: `run ? (queuedCount + " queued | " + tasks.length + " total") : "Ready for parallel dispatch"`.
- **Single-Owner `VERIFIER & BRANCH`:**
  - Remains the **sole** element with `data-bot-role="verifier"`.
  - When `verifyingTasks.length > 0`:
    - Primary verifying task precedence: (1) task matching an active/fault `liveVerEntry.taskId`, else (2) `VERIFYING` task with the earliest open `swarm_task_attempts` row (`!att.finished_at && String(att.outcome || "").toUpperCase() === "RUNNING"`), else `verifyingTasks[0]`.
    - `verBotState`: if active/fault verifier telemetry exists for the primary task with `retrying`/`cooldown`/`error`, `"fault"`; else `"verifying"`.
    - `verBotActive = (verBotState === "verifying")`.
    - `verTickerText = formatActivityCaption(rawDetail, verStateClass, "verifier")`.
    - `refs.verQueueBadge` inside `.swarm-node-badges`: visible (`!hidden`) when `verifyingTasks.length > 1`, displaying `"#" + String(primaryTask.id) + " active (+" + String(verifyingTasks.length - 1) + " queued)"`; `.hidden` otherwise.

### 4.4 Live `ORCHESTRATOR` Cycle Monitoring & SSE Replay/Fault Fidelity (`src/rika/static/app.js`)
- **SSE Replay Terminal Preservation & Fault Tracking (`handleStreamTelemetry()`):**
  - Store `settledReason: "done" | "fault" | null` on `swarmActivity` records (`"fault"` when `act === "error" || act === "retrying" || act === "cooldown"`, `"done"` when `act === "done"`, `null` when active work).
  - When `isReplay && isTerminal`: if `(lastSwarmState && isSwarmEntryAllowed(roleKey, taskIdNum, name, lastSwarmState)) || swarmActivity[swarmKey]`, update `swarmActivity[swarmKey]` with `activity: act`, `detail: ...`, `settled: true`, `settledReason: act === "error" ? "fault" : "done"` instead of dropping it early.
  - When a new non-fault event (`thinking`/`reading`/`coding`/`testing`/`validating`) arrives for a role+task (`orchestrator:0` or `verifier:taskId`), clear any prior agent's fault record for that role+task so failover success cleanly replaces the old error state!
- **Fault Preservation in `reconcileSwarmActivityWithState()` & Lookup Helpers:**
  - In `reconcileSwarmActivityWithState()`:
    - While `isLiveRun` and `rec.role === "orchestrator"` and `rec.settledReason === "fault"`, preserve `rec` across snapshots until a non-fault orchestrator turn starts or the run leaves `RUNNING`/`PAUSING`.
    - While `isLiveRun` and `rec.role === "verifier"` and `rec.taskId > 0`: if `t` is still `VERIFYING` and `rec.settledReason === "fault"`, preserve `rec` even while `t.verifier_agent` temporarily resets to `null` or transitions between failover peers, settling/clearing it only when a newer non-fault verifier event supersedes it or `t.status !== "VERIFYING"`.
  - Update `findActiveOrchestratorTelemetryAgent()` and `findLiveVerifierEntry(verifyingTasks)` to surface active unsettled entries **or** live `settledReason === "fault"` entries for the active orchestrator / `VERIFYING` task (prioritizing unsettled active entries matching `vt.verifier_agent`, then falling back to any live `settledReason === "fault"` verifier entry for `vt.id` during failover peer transitions).
- **Live `ORCHESTRATOR` Monitoring Transition (`renderSwarmTopology()`):**
  - When `isLiveRun` (`RUNNING` or `PAUSING`):
    1. If `orchRec && orchRec.settledReason === "fault"`, render `"fault"` (`data-bot-state="fault"`, `faultActive=true`) so live orchestrator errors remain visible.
    2. Else if `orchRec && !orchRec.settled`, render active planning telemetry (`resolveChibiBotState(orchRec.activity, "orchestrator")`, `formatActivityCaption(orchRec.detail, orchRec.activity, "orchestrator")`).
    3. Else if `runningCount > 0 || verifyingCount > 0 || runStatus === "PAUSING"` (handles both `orchRec.activity === "done"` AND `orchRec == null` after 200-line SSE replay eviction!), render `monitoring`:
       - `orchBotState = "monitoring"`, `orchActive = true`, `orchActivity = "monitoring"`.
       - Caption: `"Pausing after active batch..."` (if `PAUSING`) else `"Monitoring cycle " + cycle + " (" + runningCount + " coding, " + verifyingCount + " verifying)"`.
    4. Else render `orchBotState = "thinking"`, `orchActive = true`, caption `"Planning cycle " + cycle`.
  - When `!isLiveRun`: keep terminal states (`COMPLETED` -> `"done"`, `FAILED`/`INTERRUPTED` -> `"error"`/`"fault"`, `PAUSED`/`CANCELLED` -> `"idle"`).

---

## 5. Deliverable 4 — Expressive Role-Locked Bot Choreography & Human-Readable Telemetry Captions

### 5.1 Frontend Single-Source Telemetry Caption Normalizer (`src/rika/static/app.js`)
Leave `src/rika/adapters/{base,agy,codex,claude}.py` `StreamEvent.detail` untouched (preserving all existing parser contract tests and raw `StreamEvent.text` in the collapsible Raw SSE Console). Make `formatActivityCaption(rawDetail, activity, role)` in `src/rika/static/app.js` the single role-aware caption presenter for both live SSE events and historical NDJSON replays:
- Normalize trimmed lowercase `rawDetail` via per-role lookup tables:
  - **Shared read tool keys:** `read_file`, `view_file`, `view_file_outline`, `view_code_item`, `list_dir`, `find_by_name`, `grep_search`, `ripgrep`
  - **Shared edit tool keys:** `write_to_file`, `write_file`, `edit_file`, `replace_file_content`, `multi_replace_file_content`, `apply_patch`, `file_change`
  - **Shared exec tool keys:** `run_command`, `command_execution`, `bash`, `terminal`
  - **Role mappings:**
    - `verifier`: read tools / `mcp_tool_call` -> `"Inspecting diff"`; exec tools -> `"Checking diff"`; `reasoning` / `Reasoning...` -> `"Reviewing diff"`; `Drafting output` -> `"Writing verdict"`; `Processing prompt` / `Turn started` / `Session initialized` -> `"Starting verification"`.
    - `worker`: read tools -> `"Reading files"`; edit tools -> `"Editing code"`; exec tools -> `"Running checks"`; `mcp_tool_call` -> `"Using tool"`; `reasoning` / `Reasoning...` -> `"Analyzing task"`; `Drafting output` -> `"Writing changes"`; `Processing prompt` / `Turn started` / `Session initialized` -> `"Starting task"`.
    - `orchestrator`: read tools / `mcp_tool_call` -> `"Inspecting repo"`; `reasoning` / `Reasoning...` -> `"Planning cycle"`; `Drafting output` -> `"Drafting task DAG"`; `Processing prompt` / `Turn started` / `Session initialized` -> `"Starting planner"`.
    - `council`: read tools -> `"Reading repo"`; `mcp_tool_call` -> `"Inspecting context"`; exec tools -> `"Checking repo"`; `reasoning` -> `"Reasoning..."`.
- Unrecognized or already-descriptive strings (`"Checks passed (exit 0)"`, `"Retrying verifier turn"`, error strings, redacted fallback names, `"Monitoring cycle ..."`) pass through unchanged; empty/whitespace/`null` `rawDetail` falls back cleanly to `String(activity || "").trim() || "idle"`.

### 5.2 Role-Locked Activity Stabilization (`src/rika/static/app.js`)
Update `resolveChibiBotState(activity, role)` (default `role = "council"` for backward compatibility with Council Stage):
- Terminal, intermediate, & fault states map directly regardless of role:
  - `retrying` / `cooldown` / `error` -> `"fault"`
  - `handoff` -> `"handoff"`
  - `monitoring` -> `"monitoring"`
  - `done` -> `"done"`
  - `idle` / `waiting` -> `"idle"`
- Active work states (`thinking`, `reading`, `coding`, `testing`, `validating`):
  - `role === "worker"`: `thinking` / `reading` / `coding` -> `"coding"`; `testing` / `validating` -> `"verifying"`.
  - `role === "verifier"`: all five -> `"verifying"`.
  - `role === "orchestrator"`: all five -> `"thinking"` (active Commander planning pose).
  - `role === "council"`: `thinking` / `reading` -> `"thinking"`, `coding` -> `"coding"`, `testing` / `validating` -> `"verifying"`.

### 5.3 Distinct Pure-DOM SVG Role Chassis & Expressive Motion (`src/rika/static/{app.js,styles.css}`)
Preserve `viewBox="0 0 180 140"`, `.chibi-bot-svg`, `0` `<defs>` IDs, strict CSP, compositor-only `@keyframes` (`transform`/`opacity`, `>= 0.5s`), `--rika-delay`, `body.motion-paused .rika-anim`, and place **all** CSS `display:` declarations strictly before `.hidden { display: none; }` in `src/rika/static/styles.css`.
**Preserved SVG/CSS Class Contract:** Every `.chibi-bot-svg` MUST retain all 16 Wave 8 SVG/layer classes (`chibi-body-group`, `chibi-core`, `chibi-think-ring`, `chibi-verify-ring`, `chibi-fume-1..3`, `chibi-smoke-1..3`, `chibi-spark`, `chibi-role-council`, `chibi-role-orchestrator`, `chibi-role-worker`, `chibi-role-verifier`, `chibi-fault-visor`) and `--rika-delay` declarations in `styles.css`. New role chassis geometry and visors are added inside those role/body groups without removing or renaming any existing class:
- **Commander (`data-bot-role="orchestrator"`):**
  - Add swept shoulder fins (`path.chibi-orch-wing`), floating tactical holo-ring (`ellipse.chibi-orch-holo`), and glowing command baton (`g.chibi-orch-baton`, `stroke-width: 3.2`) alongside `chibi-orch-crest` / `chibi-orch-orb`.
  - Add `.chibi-monitor-visor` (steady glowing cyan horizontal bar) shown when `[data-bot-state="monitoring"]`.
  - Motion: `monitoring` applies calm `5px` hover (`rika-orch-hover` `2.6s`) + slow tactical ring rotation (`rika-ring-spin` `5.5s`); `thinking` adds brisk `±18deg` command baton wave (`rika-baton-wave` `1.1s`) + energetic holo-ring pulse.
- **Forge Mech (`data-bot-role="worker"`):**
  - Add armored welding brow plate (`path.chibi-worker-brow`), broad industrial pauldrons (`rect.chibi-worker-pauldron`), and bold glowing tip on `chibi-worker-wrench` (`stroke-width: 3.4`) alongside `chibi-worker-pack`.
  - Add `.chibi-handoff-visor` (calm dimmed amber/slate standby bars) shown when `[data-bot-state="handoff"]`; chassis reduces brightness (`opacity: 0.78`) and stays still (`data-bot-active="false"`).
  - Motion when `coding` (`data-bot-active="true"`): energetic `6px` bounce (`rika-forge-bob` `1.3s`), wide `±22deg` alternating hammering/welding arm & wrench swing (`rika-forge-swing` `0.9s`), and bold rising forge sparks (`chibi-fume-1..3`, `stroke-width: 2.4`).
- **Aegis Inspector (`data-bot-role="verifier"`):**
  - Add wide scanner hood (`path.chibi-verifier-hood`), inner shield chevron (`path.chibi-verifier-chevron`, `stroke-width: 2.6`), and diff-tablet prop (`rect.chibi-verifier-tablet`) alongside `chibi-verifier-shield` / `chibi-verifier-reticle`.
  - Motion when `verifying` (`data-bot-active="true"`): high-contrast laser scan beam sweeping `±14px` vertically across visor & tablet (`rika-scan-beam` `1.3s`), pulsing radar ripple (`2.0s`), and subtle scanner tilt (`±6deg`, `rika-verify-sway` `2.0s`).
- **Scholar (`data-bot-role="council"`):**
  - Enlarge and animate `chibi-council-quill` (`±14deg` drafting sway) alongside `chibi-council-halo`.
- **Existing Node VM Test Updates (`tests/test_ui_static.py`):**
  - Update `fetch` mocks across all 7 Node VM tests in `tests/test_ui_static.py` (`GET /api/swarm/config`), and extend Swarm test stubs for `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `#check-health-btn`, and `POST /api/agents/health-check`.
  - Update lines `4369-4370` in `tests/test_ui_static.py` (which previously asserted the duplicate-verifier behavior `afterWorkerCard.getAttribute("data-bot-role") === "verifier"` during `VERIFYING`) to assert `data-bot-role === "worker"`, `data-bot-state === "handoff"`, `data-bot-active === "false"`, and `"Handed off"` text on `.swarm-worker-card`, while `.swarm-node-verifier` exclusively owns `data-bot-role === "verifier"` and `data-bot-state === "verifying"`.

---

## 6. Verification Plan & Details Left to the Builder

### Verification Requirements
1. **Unit & Contract Tests (`uv run --offline pytest -W error`):**
   - `tests/test_config.py`: `MAX_CONCURRENT_PER_CLI_CAP == 4`, `MAX_TOTAL_WORKERS_CAP == 6`, backward compatibility with existing `.rika/config.toml` (including legacy values `> 4` / `> 6` and `[agents.health-check]` loading cleanly).
   - `tests/test_queries.py`: `read_swarm_config()` read-only containment + zero DB writes; `collect_room_state()` (`12` keys) & `read_swarm_state()` (`5` keys) invariance.
   - `tests/test_db.py`: `list_dirty_agent_names()` distinguishing raw on-disk expired `RATE_LIMITED` / `last_error` rows from active unexpired cooldowns and projected `READY` rows.
   - `tests/test_swarm.py`: `update_swarm_config()` validation/409/persistence for all 5 fields; fair `_select_worker_agent()` least-used scheduling (proving `claude` is never starved, `READY` beats `ERROR` even over `preferred_agent` or `busy=0`, seeded resume fairness excluding `RATE_LIMITED`, startup stale-`ERROR` heal after heartbeat start, role-scoped `run_excluded_workers`/`run_excluded_verifiers` circuit breakers + event-loop non-busy guard when excluded + cooled, load-aware late-binding `select_verifier_agent()`, symmetric runtime cap clamping, `max_concurrent_per_cli=2` concurrent dispatch).
   - `tests/test_settings.py`: `clear_agent_health_rows()` & `reprobe_agent_health()` zero-token `smoke=False` probe, conditional lease-fenced reset strictly when `found && authenticated` (including raw expired `RATE_LIMITED` rows while **preserving** active unexpired `cooldown_until`), zero DB writes when already clean on disk (`reconcile_recovery=False`), pre-probe `409` when lease active + dirty row, no reset on auth failure/missing binary, `404` unknown agent, `400` `"health-check"` reservation.
   - `tests/test_ui_server.py`: `GET/POST /api/swarm/config` (`Cache-Control: no-store`), `POST /api/agents/health-check` (before `{agent_name}` routing!), `POST /api/agents/{name}/health-check`, `POST /api/agents/HEALTH-CHECK` `400`, strict `_EmptyPayload`/CSRF/auth/409 checks.
   - `tests/test_cli.py`: `rika swarm config` (read + mutate + `--json`), `rika doctor --reset-health` (initialized vs uninitialized, subdirectory resolution, startup recovery + lease error, auth failure not cleared), `rika status --clear-cooldown` unconditional recovery parity, `rika swarm start --max-workers` bounds.
   - `tests/test_ui_static.py`: CSP/zero-`defs`/`.hidden`-last/16-preserved-SVG-class invariants; Node VM tests for topbar `SWARM RUNNING`/`SWARM PAUSING` (including `lastSnapshot === null`), Swarm config controls + strict `/^\d+$/` validation + legacy pass-through + `DOMContentLoaded` race + dirty-flag preservation, Fixed Slot Bay stability + sanitized `sessionStorage` affinity + `data-task-id` cleanup + `VERIFYING` worker handoff (`!att.finished_at && outcome === "RUNNING"`) vs single-owner Verifier + Verifier queue badge, live `ORCHESTRATOR` monitoring + SSE replay terminal preservation + 200-line eviction fallback + fault preservation across failover, `Check Health` / `Re-probe` button mutual exclusion + `configureBtn` `[0]` preservation, role-locked `resolveChibiBotState()`, and `formatActivityCaption()`.
2. **Release & Live Gates (at implementation completion):**
   - Packaging & lockfile (`uv lock --check --offline`, `uv build --wheel --offline`), CI-env `tests/test_cli.py`, full `-W error` pytest suite.
   - Live `chrome-devtools-plugin` (`browser` subagent) E2E on `rika ui --port 0`.
   - Live multi-CLI Swarm dogfood exercising parallel worker slots, fair CLI distribution, health re-probe, and live UI visual verification.
   - `/egm:egm-drift-report`, `superpowers:requesting-code-review`, SonarQube MCP check, `docs/CHECKPOINTS.md` update, and version bump to `0.7.0`.

### Left to the Builder
- Exact SVG element coordinates inside `viewBox="0 0 180 140"` and exact CSS custom-property colors/stroke widths within the Cyber-Dojo palette.
- Internal helper decomposition and naming inside `app.js`, `styles.css`, `settings.py`, `swarm.py`, and `db.py`.
