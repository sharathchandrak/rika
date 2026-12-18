# Wave 9 Drift Report — `v0.7.0` Parallel Multi-Agent Swarm Execution, Fair Scheduling & Expressive Bot Choreography

**Date:** 2026-12-18  
**Authoritative Docs Audited:**
- `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.7)
- `docs/designs/ADAPTER_NOTES.md`
- `docs/superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md`

**Supporting Release & Governance Surfaces Checked:** `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `src/rika/skills/rika/SKILL.md`, `README.md`, `docs/ROADMAP.md`, `src/rika/*`, `tests/*`

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:** `10` (`4` Wave 9 documentation/decomposition nits + `6` carried-forward documentation-shorthand nits)

Live implementation across `src/rika/` and `tests/` matches Rev 1.7 of `RIKA_ARCHITECTURE_SPEC.md`, `ADAPTER_NOTES.md`, and the Wave 9 (`v0.7.0`) design specification across all schema, state, CLI, HTTP, scheduling, health-recovery, choreography, CSP, and packaging contracts.

---

## 1. Confirmed Implementation-to-Documentation Alignment

### 1.1 Bounded Swarm Config & Concurrency Controls (`src/rika/config.py`, `src/rika/queries.py`, `src/rika/swarm.py`, `src/rika/ui_server.py`, `src/rika/cli.py`)
- `config.py` defines `MAX_CONCURRENT_PER_CLI_CAP = 4` and `MAX_TOTAL_WORKERS_CAP = 6` (`src/rika/config.py:21-22`), keeps `SwarmConfig.max_concurrent_per_cli` (`default=1, ge=1`), `SwarmConfig.max_total_workers` (`default=3, ge=1`), and `_validate_agent_identifier()` (`name.lower() == "rika"` only) tolerant on read (`src/rika/config.py:56-66, 107-111`), and defines `BakeoffConfig.test_parallel: bool = False` (`src/rika/config.py:136`).
- `queries.read_swarm_config(repo_root)` validates domain containment read-only via `prepare_domain_config(repo_root)` with zero DB writes and returns `{**cfg.swarm.model_dump(), "test_parallel": bool(cfg.bakeoff.test_parallel)}` (`src/rika/queries.py:920-926`, exported in `__all__` at `src/rika/queries.py:1161`).
- `swarm.update_swarm_config(...)` validates all 5 fields (`orchestrator_agent`, `verifier_agent`, `max_concurrent_per_cli` `1..4`, `max_total_workers` `1..6`, `test_parallel`), rejects all-`None` payloads, rejects bool/out-of-range caps and reserved `"health-check"`/`"rika"` names (`400`), guards against `RUNNING`/`PAUSING` runs both pre-lease and inside the `swarm_ctrl` lease (`409`), and atomically saves `.rika/config.toml` (`src/rika/swarm.py:2273-2396`).
- Runtime caps clamp legacy `.rika/config.toml` and resumed run values symmetrically in `_resolve_swarm_roles_and_workers()` (`src/rika/swarm.py:1398-1415`) and `_SwarmRuntime.__init__()` (`src/rika/swarm.py:3014-3020, 3040-3043`).
- `ui_server.py` consolidates `GET/POST /api/swarm/config` into `swarm_config_endpoint` (`Cache-Control: no-store` on `GET`, `_SwarmConfigPayload` `extra="forbid", strict=True` listing all 5 fields on `POST`; `src/rika/ui_server.py:822-849, 1687-1710, 1885`) and caps `_SwarmStartPayload.max_workers` at `MAX_TOTAL_WORKERS_CAP` (`src/rika/ui_server.py:809`).
- `cli.py` adds `rika swarm config` (`--orchestrator`, `--verifier`, `--max-workers` `1..6`, `--max-concurrent-per-cli` `1..4`, `--test-parallel/--no-test-parallel`, `--json`) enforcing `_reject_if_nested("swarm config")` and read-only `read_swarm_config()` when no mutation flags are passed (`src/rika/cli.py:1218-1299`), and enforces `min=1, max=6` on `rika swarm start --max-workers` (`src/rika/cli.py:931-939`).

### 1.2 Fair Least-Used Scheduling, Auto-Heal, Circuit Breakers & Disjoint Planning (`src/rika/swarm.py`, `src/rika/prompts.py`)
- `_SwarmRuntime.__init__()` initializes `cli_dispatch_counts` from non-`RATE_LIMITED` `swarm_task_attempts` rows, per-role error maps (`cli_consecutive_worker_errors`, `cli_consecutive_verifier_errors`), role-scoped exclusions (`run_excluded_workers`, `run_excluded_verifiers`), and `cli_avail_event` (`src/rika/swarm.py:3022-3038`). `_record_worker_dispatch()` increments counts strictly inside `_run_task_pipeline()` after `bootstrap_cmd` and `_reserve_llm_turn()` (`src/rika/swarm.py:3080-3083, 5012`).
- `_SwarmRuntime._select_worker_agent()` sorts eligible `effective_workers` by `(health_rank, busy, pref_rank, dispatches, idx, name)` (`READY` before `ERROR`, idle before stacked, least-used fairness; `src/rika/swarm.py:4054-4081`), while `_dispatch_ready_tasks()` and `run()` compute `all_cooled` strictly over `effective_workers` and sleep interruptibly (`0.5s`) instead of busy-spinning when zero dispatchable workers exist (`src/rika/swarm.py:5522-5533, 5672-5693`).
- `select_verifier_agent()` accepts `active_cli_counts` / `max_concurrent_per_cli`, ranking peers by `(health_rank, tier_busy, active_count, pref_rank, idx, peer)` (`src/rika/swarm.py:1267-1325`). `_run_tier2_verifier_loop()` scopes `verifier_exclude` to `run_excluded_verifiers` when another peer exists, waits on `cli_avail_event` when cross-CLI peers are saturated (late binding), records role turn success/errors cleanly, and preserves `SELF_VERIFIED` fallback (`src/rika/swarm.py:4321-4545`).
- `_auto_heal_stale_error_agents()` runs concurrently (`smoke=False`) on `ERROR` agents with `cooldown_until is None` strictly after `heartbeat_task` starts in `run()` (`src/rika/swarm.py:3109-3136, 5624`).
- `_record_role_turn_error()` isolates worker vs verifier exclusions (`>= 2` non-`RATE_LIMITED` failures while another enabled CLI remains; `src/rika/swarm.py:3085-3107, 4498, 4516, 4529, 5082-5095`).
- `_SWARM_ORCHESTRATOR_PROTOCOL` (`src/rika/prompts.py:378-379`) directs the Orchestrator to prefer disjoint per-module `tests/test_<module>.py` files and restrict shared test file widening to genuine breaking changes.

### 1.3 Zero-Token Agent Health Re-Probe & Recovery (`src/rika/db.py`, `src/rika/settings.py`, `src/rika/ui_server.py`, `src/rika/cli.py`)
- `ReadOnlyDatabase.list_dirty_agent_names()` inspects raw SQLite `agent_health` columns, handles missing/0-byte DBs or missing tables safely, returns dirty rows `(status != 'READY' OR cooldown_until IS NOT NULL OR last_error IS NOT NULL)`, and excludes active unexpired `cooldown_until > now` rows by default (`src/rika/db.py:1348-1391`).
- `settings.clear_agent_health_rows()` provides a zero-write fast path when `reconcile_recovery=False` and no dirty rows exist, runs unconditional `reconcile_startup_recovery` + `lease_session` when `reconcile_recovery=True`, and re-checks live rows inside the lease to protect active unexpired cooldowns when `preserve_active_cooldown=True` (`src/rika/settings.py:743-812`).
- `settings.reprobe_agent_health()` enforces `AGENT_NAME_RE` + reserved `"health-check"`/`"rika"` validation (`ValueError` -> `400`), unknown agent `KeyError` (`404`), pre-probe `LeaseError` (`409`) when dirty rows exist under an active lease, concurrent zero-token `adapter.check_health(smoke=False)` probing, and lease-fenced resets strictly when `found is True and authenticated is True` (`src/rika/settings.py:815-936`).
- `ui_server.py` registers `POST /api/agents/health-check` before `POST /api/agents/{agent_name}` before `POST /api/agents/{agent_name}/health-check` (`src/rika/ui_server.py:1917-1927`), rejects `"health-check"` / `"rika"` on `update_agent_endpoint` (`src/rika/ui_server.py:1234-1235`), and validates `_EmptyPayload` on both health-check handlers (`src/rika/ui_server.py:1252-1275`).
- `cli.py` adds `rika doctor --reset-health` (resolving `repo_root` pre-config, delegating passed agents to `clear_agent_health_rows(..., lease_command="doctor", reconcile_recovery=True, preserve_active_cooldown=True)`) and refactors `rika status --clear-cooldown` onto `clear_agent_health_rows(..., lease_command="status", reconcile_recovery=True, preserve_active_cooldown=False)` (`src/rika/cli.py:291-390, 452-473`).

### 1.4 Topbar Live Status, Fixed Slot Bay & Role-Locked Bot Choreography (`src/rika/static/{index.html,styles.css,app.js}`)
- **Topbar & Controls:** `renderRoomState()` renders `SWARM RUNNING` / `SWARM PAUSING` with `.status-live-swarm` even when `lastSnapshot === null` (`src/rika/static/app.js:924-983`; `src/rika/static/styles.css:117-123`). `index.html` adds `#check-health-btn`, renames `#swarm-config-btn` to `Save Swarm Config`, and adds `#swarm-max-workers` (`1..6`), `#swarm-per-cli-cap` (`1..4`), `#swarm-test-parallel`, and `#swarm-concurrency-hint` (`src/rika/static/index.html:77-83, 210-295`). `app.js` implements `parseBoundedIntInput()`, `updateSwarmConcurrencyHint()`, `fetchSwarmConfig()`, `renderSwarmRoleSelects()` race handling, `evaluateSwarmButton()` lockouts, `formatActionFeedback()` `/api/swarm/config` formatting, `syncHealthButtons()`, `syncEditorButtons()`, and `reprobeAgentHealth()` (`src/rika/static/app.js:546-574, 1490-1545, 1732-1741, 1773-1785, 3579-3738, 3950-3992, 6185-6382, 6876-7068`).
- **Fixed Slot Bay & Verifier Ownership:** `assignSwarmSlots()` maintains persistent `1..6` slot affinity (`swarmSlotMap` + sanitized `sessionStorage` `rika.swarmSlots.<run_id>`, ordered by earliest open `!att.finished_at && outcome === "RUNNING"` attempt), keeping `VERIFYING` tasks on their worker card in `state-handoff is-handoff` (`data-bot-role="worker"`, `data-bot-state="handoff"`, `data-bot-active="false"`, `"Handed off -> <verifier>"`) while `.swarm-node-verifier` remains the sole `data-bot-role="verifier"` owner with `refs.verQueueBadge` (`src/rika/static/app.js:4245-4451, 4513-5000`; `src/rika/static/styles.css:1905-1934`).
- **Live Orchestrator Monitoring & SSE Fault Fidelity:** `handleStreamTelemetry()`, `reconcileSwarmActivityWithState()`, `findActiveOrchestratorTelemetryAgent()`, `findLiveVerifierEntry()`, and `renderSwarmTopology()` preserve terminal replay entries and `settledReason === "fault"` across failover transitions while moving idle-after-planning live runs to `ORCHESTRATOR` `monitoring` (`"Monitoring cycle ..."` / `"Pausing after active batch..."`; `src/rika/static/app.js:3804-3889, 4454-4511, 4751-4838, 5715-5815`).
- **Role-Locked Choreography & Pure-DOM SVG Chassis:** `resolveChibiBotState()` and `formatActivityCaption()` (`src/rika/static/app.js:42-147, 2259-2313`) leave adapter `StreamEvent.detail` formats untouched while rendering Commander (`chibi-orch-wing`, `chibi-orch-holo`, `chibi-orch-baton`, `chibi-monitor-visor`), Forge Mech (`chibi-worker-brow`, `chibi-worker-pauldron`, `chibi-worker-wrench-tip`, `chibi-handoff-visor`), Aegis Inspector (`chibi-verifier-hood`, `chibi-verifier-chevron`, `chibi-verifier-tablet`), and Scholar (`chibi-council-quill`) inside `buildChibiBotSvg()` (`viewBox="0 0 180 140"`, `0` `<defs>`, all 16 preserved SVG classes intact; `src/rika/static/app.js:2447-2764`; `src/rika/static/styles.css:964-1245, 1716-1786, 2123-2259`, `.hidden { display: none; }` last at `2344-2346`).

### 1.5 Packaging, `SKILL.md` & Test Coverage (`pyproject.toml`, `uv.lock`, `SKILL.md`, `tests/*`)
- `pyproject.toml`, `src/rika/__init__.py`, and `uv.lock` all match version `0.7.0` with exact `7` Python runtime dependencies (`typer>=0.29.3`, `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `psutil>=7.2.2`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `anyio>=4.16.0`) and `dev` deps (`pytest>=9.2.0`, `httpx>=0.29.0`) (`pyproject.toml:1-38`; `src/rika/__init__.py:1-3`; `uv.lock:304-339`).
- `src/rika/skills/rika/SKILL.md` is `76` lines (`< 500`), covers `rika doctor ... [--reset-health]`, `rika swarm config`, Fixed Slot Bay, and `Check Health` / `Re-probe` (`src/rika/skills/rika/SKILL.md:1-76`).
- Contract & regression test suites cover every Wave 9 deliverable (`tests/test_config.py:473-496`, `tests/test_queries.py:1369-1382`, `tests/test_db.py:1791-1815`, `tests/test_settings.py:676-740`, `tests/test_ui_server.py:4543-4578`, `tests/test_cli.py:1392-1439`, `tests/test_swarm.py:3144-3241`, `tests/test_ui_static.py:21-269, 4532-4587, 6250-6349`, `tests/test_packaging.py:174-184`).

### 1.6 Verified Symbol & `file:line` Evidence Table

| Subsystem | Verified Symbol / Constant / Contract | Location |
|---|---|---|
| Config Bounds & Legacy Read | `MAX_CONCURRENT_PER_CLI_CAP = 4`, `MAX_TOTAL_WORKERS_CAP = 6`, `_validate_agent_identifier`, `SwarmConfig`, `BakeoffConfig.test_parallel` | `src/rika/config.py:21-22, 56-66, 107-111, 136` |
| Swarm Config Read/Write | `queries.read_swarm_config`, `swarm.update_swarm_config`, `_resolve_swarm_roles_and_workers` | `src/rika/queries.py:920-926, 1161`; `src/rika/swarm.py:1373-1415, 2273-2396` |
| Fair Scheduling & Auto-Heal | `select_verifier_agent`, `_SwarmRuntime.{effective_per_cli_cap, cli_dispatch_counts, cli_avail_event, run_excluded_workers, run_excluded_verifiers, _record_worker_dispatch, _record_role_turn_success, _record_role_turn_error, _auto_heal_stale_error_agents, _select_worker_agent, _run_tier2_verifier_loop, _dispatch_ready_tasks, run}` | `src/rika/swarm.py:1262-1325, 3014-3136, 4054-4081, 4321-4545, 5012, 5082-5095, 5522-5533, 5624, 5672-5693` |
| Disjoint Test Planning | `_SWARM_ORCHESTRATOR_PROTOCOL` (`tests/test_<module>.py`) | `src/rika/prompts.py:375-380` |
| Health Re-Probe & Reset | `ReadOnlyDatabase.list_dirty_agent_names`, `_validate_agent_update_args`, `clear_agent_health_rows`, `reprobe_agent_health` | `src/rika/db.py:1348-1391`; `src/rika/settings.py:484-485, 743-812, 815-936` |
| CLI Parity | `doctor --reset-health`, `status --clear-cooldown`, `swarm start --max-workers`, `swarm config` | `src/rika/cli.py:291-390, 452-473, 931-939, 1218-1299` |
| HTTP Endpoints & Order | `_SwarmStartPayload`, `_SwarmConfigPayload`, `update_agent_endpoint`, `reprobe_all_agents_endpoint`, `reprobe_agent_endpoint`, `swarm_config_endpoint`, route registration precedence | `src/rika/ui_server.py:809, 822-849, 1234-1275, 1687-1710, 1885, 1917-1927` |
| UI HTML / CSS | `#check-health-btn`, `#swarm-config-btn`, `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `#swarm-concurrency-hint`, `.status-live-swarm`, `.swarm-worker-card.is-handoff`, `.swarm-queue-badge`, role chassis CSS & `@keyframes`, `.hidden` last | `src/rika/static/index.html:77-83, 210-295, 451-518`; `src/rika/static/styles.css:117-123, 506-533, 964-1245, 1716-1786, 1905-1934, 2123-2259, 2344-2346` |
| UI JS Choreography | `CAPTION_*`, `CHIBI_*`, `renderRoomState`, `syncEditorButtons`, `syncHealthButtons`, `buildAgentRow`, `formatActivityCaption`, `resolveChibiBotState`, `buildChibiBotSvg`, `parseBoundedIntInput`, `updateSwarmConcurrencyHint`, `renderSwarmRoleSelects`, `reconcileSwarmActivityWithState`, `evaluateSwarmButton`, `assignSwarmSlots`, `findActiveOrchestratorTelemetryAgent`, `findLiveVerifierEntry`, `updateSwarmWorkerCard`, `renderSwarmTopology`, `handleStreamTelemetry`, `fetchSwarmConfig`, `reprobeAgentHealth`, `bindSwarmHandlers` | `src/rika/static/app.js:42-147, 546-574, 924-983, 1490-1545, 1773-1785, 2259-2313, 2447-2764, 3579-3738, 3804-3992, 4245-5000, 5715-5815, 6185-6382, 6876-7068` |
| Packaging & Docs | `version = "0.7.0"`, `__version__ = "0.7.0"`, 7 runtime deps, `SKILL.md` (`76` lines), `README.md`, `ROADMAP.md`, `ADAPTER_NOTES.md`, `RIKA_ARCHITECTURE_SPEC.md` | `pyproject.toml:1-38`; `src/rika/__init__.py:1-3`; `uv.lock:304-339`; `src/rika/skills/rika/SKILL.md:1-76`; `README.md:1-185`; `docs/ROADMAP.md:53-60`; `docs/designs/ADAPTER_NOTES.md:1-132`; `docs/designs/RIKA_ARCHITECTURE_SPEC.md:1-412` |

### 1.7 Preserved Contracts Table

| Preserved Contract | Verified Implementation | Location |
|---|---|---|
| Zero SQLite DDL Changes | `_SCHEMA_STATEMENTS`, `_SWARM_SCHEMA_STATEMENTS`, and `_MEMORY_SCHEMA_STATEMENTS` match Wave 8 (`0` new DDL statements/migrations) | `src/rika/db.py:185-315` |
| `collect_room_state()` | Invariant **12-key** payload (`room, quorum, lease_active, brief_md, decisions_md, manifest_md, decisions, agents, rounds, events, artifacts, worktrees`) | `src/rika/queries.py:705-718` |
| `read_swarm_state()` | Invariant **5-key** payload (`run, tasks, controls, attempts, board_md`) | `src/rika/queries.py:897-903` |
| `rika mcp` Read-Only Tools | Preserved **5-tool** surface (`rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff`) | `src/rika/mcp_server.py:180-236` |
| `7` Python Runtime Dependencies | Exact 7 runtime dependencies (`typer`, `pydantic`, `tomli-w`, `psutil`, `starlette`, `uvicorn`, `anyio`) + 2 dev deps (`pytest`, `httpx`) | `pyproject.toml:9-17, 27-31`; `uv.lock:304-339` |
| UI Tabs, CSP & Safe DOM | Exact `6` `role="tab"` tabs (`Artifacts`, `Bake-Off`, `Swarm`, `Decisions`, `History`, `Brief`), `0` inline `<script>`/`on*`/`style=`, `0` `innerHTML`/`eval`/`.style.`, `0` SVG `<defs>` | `src/rika/static/index.html:451-518`; `tests/test_ui_static.py:21-269` |

---

## 2. Minor / Nits

### Wave 9 Minor / Nits
1. **`docs/superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md:191` (`syncHealthButtons()` call-site decomposition):** Design spec states `syncHealthButtons()` is called inside `updateAgentRow()`, whereas `src/rika/static/app.js` instead calls `syncHealthButtons()` in `renderAgents()` (reconcile path at `app.js:2051`), `applySnapshot()` (`app.js:5686`), `saveAgentConfig()` (`app.js:1567, 1643`), `setActionsDisabled()` (`app.js:912`), `reprobeAgentHealth()` (`app.js:6266, 6379`), `#swarm-config-btn` (`app.js:7051, 7064`), and `DOMContentLoaded` (`app.js:7312`), omitting it inside `updateAgentRow()` (`app.js:1647-1744`) and the `renderAgents()` rebuild branch (`app.js:2072-2080`). Behavior in production is unaffected because `applySnapshot()` calls `syncHealthButtons()` immediately after `renderAgents()` and `discoverModels()` (`app.js:6092, 6119`) triggers the reconcile path on already-rendered rows.
2. **`docs/superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md:356` (Shifted test line reference):** Spec mentions updating lines `4369-4370` in `tests/test_ui_static.py`; after adding preceding Wave 9 Node VM tests, the updated `handoff` / single-owner verifier assertions sit at `tests/test_ui_static.py:4542-4553`.
3. **`docs/designs/ADAPTER_NOTES.md:4` (`Scope:` wave header):** Header `Scope:` still enumerates `Wave 0 ... Wave 7 ... (2026-12-16)` even though `ADAPTER_NOTES.md:32` was updated with the `2026-12-18 doctor --smoke Verification` (`--smoke-timeout 90` completing in `67.3s`).
4. **`src/rika/skills/rika/SKILL.md:23` (`config` and `edit` omitted in Rule 2 parenthetical):** `SKILL.md:23` lists `rika swarm <subcommand> (start, pause, resume, cancel, inject, override, promote, clean)`, omitting `config` (documented in the CLI table at `SKILL.md:51`) and UI/HTTP `edit` (`src/rika/ui_server.py:1887`). *(Total file length is `76` lines, `< 500`.)*

### Carried-Forward Documentation-Shorthand Nits (Non-Blocking)
5. **`docs/designs/RIKA_ARCHITECTURE_SPEC.md:322` (Backtick rejection omitted in `allowed_paths` prose):** Rev 1.7 line `322` lists `(rejecting globs, .git/.rika, .., Windows drive letters / reserved names)`, omitting `_normalize_single_rel_path()`'s explicit backtick (`` ` ``) rejection (`src/rika/swarm_schemas.py:64`).
6. **`docs/designs/RIKA_ARCHITECTURE_SPEC.md:131` (`RIKA:BRIEF` non-empty check):** Spec states `non-empty position and key_choices`, whereas `extract_brief()` (`src/rika/compiler.py:472-477`) accepts a `RIKA:BRIEF` block when any of the four brief fields is non-empty.
7. **`docs/designs/RIKA_ARCHITECTURE_SPEC.md:142` (`.worktrees/` gitignore entry):** Spec still notes `.worktrees/ (guarding custom local worktree_root overrides)`, while `blackboard.py:260-263` rejects in-repo `worktree_root` paths, making `.worktrees/` defense-in-depth.
8. **`docs/designs/RIKA_ARCHITECTURE_SPEC.md:196-200` (DDL prose shorthand):** Prose omits `NOT NULL` on 5 `CHECK`-constrained `swarm_*` columns (`src/rika/db.py:189, 222, 260, 277, 279`) and omits `idx_domain_memories_room_confirmed` (`src/rika/db.py:309-310`).
9. **`src/rika/skills/rika/SKILL.md:48, 50, 53` (CLI quick-reference shorthand):** Table omits `[--edit]` on `rika lock`, `[--description TEXT]` / `[--task-key KEY]` on `rika swarm inject`, and the active-swarm `swarm_*` staging log guard note on `rika clean [--all]` (`src/rika/cli.py`).
10. **`README.md:144, 157` (Summary prose shorthand):** `README.md:144` states Swarm state lives in `4 purely additive tables` (`domain_memories` at line `148` is the 5th additive table), and `README.md:157` cites `POST`/`PATCH` CSRF checks without listing `PUT`/`DELETE` (`_MUTATING_METHODS` in `src/rika/ui_server.py:93`) or `GET /api/stream` CSWSH checks (documented in `RIKA_ARCHITECTURE_SPEC.md:65`).

---

## Verdict

**PASS (`v0.7.0` / Wave 9 Clear to Ship)** — **0 🔴 Blockers**, **0 🟡 Majors**, **10 🔵 Minor / Nits** (`4` Wave 9 documentation/decomposition nits + `6` carried-forward documentation-shorthand nits, zero code defects or contract drift).
