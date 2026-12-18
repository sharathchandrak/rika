# Project Rika — Post-v0.1.0 Roadmap

Tracks planned v1.x features, live dogfooding findings, and deferred maintenance items following the `v0.1.0` release.

---

## 1. v1.x Interop Bridges *(Completed in Wave 4 / v0.2.0)*
- **Read-only `rika mcp` server & IDE `SKILL.md`:** Delivered `ReadOnlyDatabase`, shared Layer 1 `src/rika/queries.py`, zero-dependency tool-only stdio `rika mcp`, `RIKA_NESTED=1` recursion guard (including empty-tool nested MCP handshake), bundled pressure-tested `SKILL.md` (`rika skill`), dynamic `*.dist-info/` wheel checks in `.github/workflows/ci.yml`, global `SKILL.md` installation, and live `agy` (`1.5.31`) + `codex` (`0.177.4`) interop dogfood.

---

## 2. v1.x UI & Agent Ergonomics *(Completed in Wave 5 / v0.3.0)*
Delivered in Wave 5 (`62c5a7a`) and released as `v0.3.0`:

- **Domain Branding ("Rika Domain"):** Rebranded user-facing UI titles/labels, CLI copy, MCP prose, core domain messages, `README.md`, and `SKILL.md` to **Rika Domain** while preserving internal SQLite `rooms`/`room_id` schemas, TOML `[room]`, JSON `"room"`, `"not initialized"`, and MCP tool schemas.
- **Agent Model & Thinking-Depth Visibility + Overrides:** Added `room.smoke_timeout_sec = 90` (`rika doctor --smoke-timeout`), per-agent `model`/`effort` config validation & verified adapter flags (`agy`, `codex`, `claude`), rollback-safe `reported_model` provenance & session config-drift invalidation, uniform `queries.py` / `rika status` / `rika mcp` model/effort surfacing, lease-fenced `POST /api/agents/{agent_name}`, lock-free/TOCTOU-guarded zero-token `POST /api/models/discover`, in-place 1 Hz SSE DOM reconciliation, and phase/lease/quorum-aware `Phase Actions`.
- **Additional UI Tweaks *(Deferred)*:** Dedicated placeholder for further layout, visual polish, and workflow ergonomics surfaced during future `rika ui` sessions.

---

## 3. Wave 6 + Wave 6.1 (`v0.4.0`): Cyber-Dojo UI Studio, Atmospheric Motion & Timeout Fixes *(Completed in `v0.4.0`)*
- **Design Docs:** [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](superpowers/specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md) + [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](superpowers/specs/2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md)
- **Scope Delivered:**
  - `agy` model-family deduplication, per-model `supported_efforts` validation (preventing `--effort` conflicts/errors on orchestrator and bounded-effort models), benign `stderr` progress cleanup, and `finished_reason == "print_timeout"` `TIMEOUT` mapping.
  - Out-of-tree disk-persisted model cache (`model_cache.json`) for `0ms` startup model loading.
  - Additive structured activity telemetry on `StreamEvent` (`activity`, `detail`, `sub_activity`) emitted across adapters, `orchestrator.py`, and concise single-line `detail` tickers in `bakeoff.py`, plus post-lock cumulative `total_turns` projection in `collect_room_state()`.
  - Placeholder `# Brief` guard preventing accidental empty Round 1 council execution.
  - Zero-build **Option A / Style A (Cyber-Dojo / Domain Expansion) / Layout 1 (Stage-First Cockpit)** UI studio: anchored searchable Model Picker Popover + Effort Guard, above-the-fold Task Composer, phase-aware `#stage-phase-banner` + responsive HTML/SVG Mecha-Orb Stage with atmospheric motion & traveling conduit packets, human-readable `#action-feedback` banner, collapsible Raw SSE Console, persistent shared Inspector beside Tabbed Workspace, and WCAG Pause Motion toggle.

---

## 4. Wave 7 (`v0.5.0`): Autonomous Swarm Orchestrator, Two-Tier Verification & Hybrid Split Cockpit *(Track B — Completed in `v0.5.0`)*
- **Design Doc:** [2026-12-16-wave7-swarm-orchestrator-design.md](superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md)
- **Scope Delivered:**
  - **Shared Worktree Primitives & Clean Guard (`src/rika/worktrees.py`, `src/rika/bakeoff.py`):** Extracted shared git/worktree/check/process-tracker primitives and updated `bakeoff.run_clean()` (`_inspect_swarm_clean_guard`) to preserve `rika/swarm/*` branches and active swarm staging logs.
  - **Selectable Lead Orchestrator & Parallel Worker Pool (`src/rika/swarm.py`, `src/rika/swarm_schemas.py`):** Selectable `READ_ONLY` Lead Orchestrator (`[swarm].orchestrator_agent`, default `"agy"`, with `orchestrator_failover`) decomposes tasks into a Kahn-validated Task DAG with `casefold()` directory-prefix `allowed_paths` locks, executing autonomously by default (with opt-in `--review-plan` / `Review DAG first` Cycle 0 stop) across healthy CLIs sharing global `max_concurrent_per_cli = 1` across roles and `429 RATE_LIMITED` failover.
  - **Two-Tier Verification & Git Promotion:** Pre-test diff validation (rejecting `.rika/`, `.git/`, symlinks `120000`, gitlinks `160000`) & commit onto `rika/swarm/<run_id>/t<task_id>_a<attempt_no>`, drift trial-rebase against `rika/swarm/<run_id>/integration` + Tier 1 checks (`[bakeoff].lint_cmd` / `test_cmd`, or explicit `NONE_CONFIGURED`), Tier 2 cross-CLI `READ_ONLY` Verifier (`[swarm].verifier_agent`, default `"codex"`, with in-place peer failover and explicit `SELF_VERIFIED` badge when single-CLI), and explicit human `rika swarm promote` (`--ff-only`, `--merge`, `--allow-partial`).
  - **Bounded Quota & Safety Guardrails:** Additive SQLite WAL tables (`swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`), `.rika/SWARM_BOARD.md`, `read_swarm_state` 5-key contract, `max_depth = 1` (`RIKA_NESTED=1`), `max_total_workers = 3`, `max_total_tasks = 24`, `max_retries_per_task = 2`, `max_rate_limit_retries_per_task = 6`, `max_cycles = 12`, `max_total_llm_turns = 60`, `max_wall_time_sec = 3600`, `no_progress_cycle_limit = 2`, nonced `<rika_untrusted_data>` isolation, startup crash recovery (`RUNNING`/`PAUSING` -> `INTERRUPTED`), and live non-blocking controls (`pause [--immediate]`, `resume`, `cancel`, `inject`, `edit`, `override`).
  - **Option C Hybrid Split Cockpit (`src/rika/ui_server.py`, `src/rika/static/*`):** Non-blocking `202 Accepted` Swarm HTTP endpoints + `PATCH` CSRF validation, `event: swarm` SSE updates, bounded initial stream replay (`200` lines), `6` workspace tabs (`Artifacts | Bake-Off | Swarm | Decisions | History | Brief`), animated Orchestrator ↔ Worker Pool ↔ Two-Tier Verifier topology with `RE-DO` arc, filterable Live Task Queue Rail, persistent `<dialog>` modals, and `data-swarm-action` controls immune to room-lease lockouts.

---

## 5. Wave 8 (`v0.6.0`): Scoped Empirical Domain Memory, DAG Handoffs, Out-of-Scope Tier-1 Escalation & Chibi Mecha Workshop Bots *(Completed in `v0.6.0`)*
- **Design Doc:** [2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md](superpowers/specs/2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md)
- **Scope Delivered:**
  - **Verification-Gated Scoped Empirical Domain Memory (`src/rika/memory.py`, `src/rika/db.py`, `src/rika/config.py`, `src/rika/compiler.py`, `src/rika/cli.py`):** Additive `domain_memories` SQLite table (`40` rows/room cap, `16` reserved `convention` slots), atomic `.rika/MEMORY.md` mirror, `[memory].enabled` & `memory_max_chars = 3500`, zero-extra-LLM Channel A (`convention` module-resolution fixes) and Channel B (`invariant` source <-> test coupling via `diff_tree_status_paths`) harvesting strictly on `final_tier1_status == "PASSED"` merges, `sanitize_untrusted_text()`, path-scoped `<rika_untrusted_data role="repo_memory">` prompt injection (Swarm, fresh discussion rounds, Bake-Off), `queries.read_memory_state()`, and lazy `rika memory list|clear` CLI commands while preserving canonical `decisions` -> `.rika/DECISIONS.md` (`rika lock`).
  - **Deterministic DAG Handoffs & DB-First Bounded Teardown (`src/rika/swarm.py`, `src/rika/worktrees.py`, `src/rika/db.py`):** Additive `swarm_tasks.{handoff_md, merged_base_commit}` columns, `compile_task_handoff_md()` (`<= 1200` chars/upstream, `handoff_total_max_chars = 3000`) replayed as `<rika_untrusted_data role="task_handoff">`, cancellable Phase-1 `run_git_async()` + zero-`await` Phase-2 `finalize_swarm_task_merge()` critical section, transactional/pre-WAL lease guards + `.gitignore`/`.rika/` containment preflight, and DB-first bounded abort teardown (`fast_teardown`, `allow_cancelled`, `0.25s` worker/reap slices).
  - **Out-of-Scope (OOS) Tier-1 Early Escalation (`src/rika/swarm.py`, `src/rika/prompts.py`, `src/rika/queries.py`):** Capture-time `on_step_output` pre-truncation `parse_tier1_failures()` + `filter_oos_failures()`, `swarm_task_attempts.tier1_failures_json`, security-first `WorkerDiffCommitResult` checks, Step-A/Step-B `[OUT_OF_SCOPE_TEST_HINT]` & `[SCOPE_ESCALATION]` immediate `UNFINISHED` matrix, centralized `verifier_agent`/`cross_cli_verified` remediation resets (`remediated_after_attempt_no`), `scope_grace_used` single-cycle grace, and `check_swarm_phase_compatibility()` (`sqlite_master` `rounds` guard).
  - **Chibi Mecha Workshop Bots & Live-Test Telemetry/UI Polish (`src/rika/static/*`, `src/rika/adapters/{base.py,agy.py}`, `src/rika/blackboard.py`, `src/rika/ui_server.py`):** In-place reconciled `buildChibiBotSvg()` SVGs (`viewBox="0 0 180 140"`, `0` `<defs>` IDs, strict CSP), live `verifier_agent` attribution lifecycle, `agy` 6-tuple `on_stdout_stream_events` + `StreamEvent.delta` + line-buffered `StreamingSecretRedactor`, SSE `stdout` delta coalescing, unified `resolveActiveStagePhase()`, external-lease `evaluateSwarmButton()` lockouts, consistent `queries._read_consistent_ui_bundle()` SSE polling, `"Attention"` filter + `buildSwarmRedoArc` counts, and hardened `_SWARM_VERIFIER_PROTOCOL`.

---

## 6. Wave 9 (`v0.7.0`): Parallel Multi-Agent Swarm Execution, Fair Scheduling & Expressive Bot Choreography *(Completed in `v0.7.0`)*
- **Design Doc:** [2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md](superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md)
- **Scope Delivered:**
  - **Bounded Swarm Concurrency Controls & CLI/HTTP Parity (`src/rika/config.py`, `src/rika/queries.py`, `src/rika/swarm.py`, `src/rika/ui_server.py`, `src/rika/cli.py`):** Added `MAX_CONCURRENT_PER_CLI_CAP = 4`, `MAX_TOTAL_WORKERS_CAP = 6`, legacy `.rika/config.toml` read tolerance with symmetric write/start/runtime clamping, reserved `"health-check"` agent-name guard, read-only `queries.read_swarm_config()`, `swarm.update_swarm_config()`, consolidated `GET/POST /api/swarm/config`, and `rika swarm config` (`--orchestrator`, `--verifier`, `--max-workers`, `--max-concurrent-per-cli`, `--test-parallel/--no-test-parallel`, `--json`).
  - **Fair Least-Used & Load-Aware Swarm Scheduling + Disjoint Test Planning (`src/rika/swarm.py`, `src/rika/prompts.py`):** Seeded `cli_dispatch_counts` (excluding `RATE_LIMITED`) with `_record_worker_dispatch()` and `(health_rank, busy, pref_rank, dispatches, idx, name)` worker selection so no CLI is starved; startup stale-`ERROR` zero-token auto-heal (`check_health(smoke=False)` after `heartbeat_task` starts); role-scoped `run_excluded_workers` / `run_excluded_verifiers` circuit breakers + non-busy-spin loop guard; load-aware late-binding `select_verifier_agent()` coordinated via `cli_avail_event`; and `_SWARM_ORCHESTRATOR_PROTOCOL` guidance preferring disjoint per-module `tests/test_<module>.py` files.
  - **Zero-Token Agent Health Re-Probe & Recovery (`src/rika/db.py`, `src/rika/settings.py`, `src/rika/ui_server.py`, `src/rika/cli.py`):** Added `ReadOnlyDatabase.list_dirty_agent_names()`, `settings.clear_agent_health_rows()`, and `settings.reprobe_agent_health()` (`smoke=False`, resetting dirty rows strictly when `found && authenticated` while preserving active unexpired `429` cooldowns, zero DB writes when clean on disk under `reconcile_recovery=False`), `POST /api/agents/health-check` (registered ahead of `/api/agents/{agent_name}`) & `POST /api/agents/{agent_name}/health-check`, `rika doctor --reset-health`, and shared recovery reuse in `rika status --clear-cooldown`.
  - **Topbar Live Status, Fixed Slot Bay & Expressive Role-Locked Bot Choreography (`src/rika/static/{index.html,app.js,styles.css}`):** Live `SWARM RUNNING`/`SWARM PAUSING` topbar indicator (`.status-live-swarm`), Swarm Composer config inputs (`#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `parseBoundedIntInput()`, `fetchSwarmConfig()`, `updateSwarmConcurrencyHint()`), Roster `Check Health` / `Re-probe` buttons (`syncHealthButtons()`, `reprobeAgentHealth()`), Fixed Slot Bay (`swarmSlotMap` + `sessionStorage` slot affinity, zero `<svg>` teardown, dimmed `handoff` worker pose while `VERIFIER & BRANCH` is sole `data-bot-role="verifier"` owner with queue badge), live `ORCHESTRATOR` `monitoring` cycle state & SSE replay/failover fault preservation, role-locked `resolveChibiBotState()`, `formatActivityCaption()` human-readable tickers, and distinct pure-DOM SVG chassis geometry (`Commander`, `Forge Mech`, `Aegis Inspector`, `Scholar`).

---

## 7. Deferred Future Advancements
- **Optional `rika[ui]` Extra / Split UI Wheel:** Separate Starlette/Uvicorn UI dependencies into an optional `rika[ui]` extra (or companion wheel) if UI dependencies ever grow beyond the current thin local server footprint.
- **Optional BYOK Vendor Python SDK Adapters:** Add optional API-key (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) adapters behind `BaseAdapter` for headless CI/automation without replacing Rika's core unmodified official CLI subprocess engine (preserving flat-rate subscription compatibility and ToS boundaries).
- **Long-Term Rust Core Rewrite Evaluation:** Re-evaluate porting the CLI/state/daemon core to Rust only after Track A and Track B UX/orchestration settle (cloud LLM inference dominates 99%+ of runtime today, so Python ergonomics take priority while the protocol evolves).

---

## 8. Maintenance & Verification Backlog
- **Resolved in `475d8c2` (`v0.2.0`):**
  - Reordered `run_bakeoff` to check `phase` before `rooms.status == "ERROR"` and removed duplicate `_validate_agent_name` ([src/rika/bakeoff.py](../src/rika/bakeoff.py)).
  - Materialized a filtered read-only `.rika/` subset (`BRIEF.md`, `DECISIONS.md`, filtered `MANIFEST.md`, redacted `< N` artifacts; excluding Round `>= N`, `state.sqlite*`, `config.toml`, `deltas/`, `archive/`) inside `_IsolatedRetryWorkspace` ([src/rika/orchestrator.py](../src/rika/orchestrator.py)).
  - Added `[project.urls]` and `hatchling>=1.27.0` lower bound in [pyproject.toml](../pyproject.toml).
  - Documented `$VISUAL` precedence before `$EDITOR` (`notepad`/`vi` fallback) for `rika lock --edit` in [README.md](../README.md) and [src/rika/cli.py](../src/rika/cli.py), and cleaned up unused `tomllib` import/catch in [src/rika/mcp_server.py](../src/rika/mcp_server.py).
- **Resolved in Wave 6.1 / `v0.4.0`:** Live `claude` (`2.1.348 (Claude Code)`) `ClaudeAdapter` verification completed cleanly (`auth status` `loggedIn: true`, Turn 1 `READ_ONLY`, Turn 2 `-r` resume, `WORKTREE_WRITE` + `--model sonnet --effort low`), recorded in [ADAPTER_NOTES.md](designs/ADAPTER_NOTES.md).
- **SonarQube Cloud Onboarding *(Deferred — Low Priority)*:** Connect `sharathchandrak/rika` to SonarQube Cloud and record project key / quality gate status.
