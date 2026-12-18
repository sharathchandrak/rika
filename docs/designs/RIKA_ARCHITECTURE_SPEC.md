# Rika — Multi-Agent Orchestration Domain (v1.x + Track B Specification — Rev 1.7)

> **Metaphor:** Named after Rika (Jujutsu Kaisen) — an external, persistent **Rika Domain** (*Domain Expansion* storage layer) that holds project memory, locked decisions, and execution state while invoking unmodified frontier CLI agents on demand without exhausting their context windows or subscription quotas. *(Internal SQLite `rooms` tables, `[room]` TOML config, and `"room"` JSON keys are preserved for backward compatibility.)*

---

## 1. Problem Statement, Goals & Non-Goals

Developers using multiple frontier coding CLIs (Antigravity `agy`, OpenAI `codex`, Anthropic `claude`) lack a local, deterministic way to run independent design reviews and parallel implementation bake-offs without copy-pasting transcripts, burning rolling quotas on repeated context, or causing concurrent file collisions.

### Goals (v1.x)
1. **Deterministic Multi-Agent Control Plane:** Coordinate `N` configured CLI agent profiles (defaulting to `agy`, `codex`, `claude`) through structured protocols using pure deterministic code.
2. **Token & Quota Discipline:** Minimize cloud token re-reads via compact deterministic deltas, cold on-disk artifacts, and optional adaptive native session resume.
3. **Strict Execution Isolation:** Separate strictly read-only discussion rounds (orchestrator-owned writes, out-of-tree round staging) from isolated per-agent `git worktree` build bake-offs.
4. **CLI-First Core + Thin Local Web Domain UI:** Deliver all core logic in a headless CLI package (`rika`), paired with an authenticated `127.0.0.1` SSE Rika Domain studio (`rika ui`).
5. **Read-Only IDE Interop Bridges (`v1.2`):** Expose `.rika/` domain state, deltas, registered artifacts, and bake-off diffs to IDE coding agents via a zero-dependency tool-only `stdio` MCP server (`rika mcp`) and a bundled cross-vendor `SKILL.md` (`rika skill`), guarded against recursive child invocation (`RIKA_NESTED=1`). *(Detailed MCP contracts and schemas live in [2026-12-14-v1x-interop-bridges-design.md](../superpowers/specs/2026-12-14-v1x-interop-bridges-design.md).)*
6. **Rika Domain Ergonomics & Agent Model/Effort Controls (`v1.3`):** Rebrand user-facing surfaces to **Rika Domain**, surface configured and vendor-reported models across `rika ui`, `rika status`, `rika doctor`, and `rika mcp`, support validated per-agent `model` and `effort` overrides in `.rika/config.toml` and `rika ui` with cached 0-token discovery, enforce session invalidation on model/effort edits, and raise default `doctor --smoke` timeout to `90s`. *(Detailed contracts live in [2026-12-15-wave5-ui-agent-ergonomics-design.md](../superpowers/specs/2026-12-15-wave5-ui-agent-ergonomics-design.md).)*
7. **Cyber-Dojo UI Studio, Structured Live Telemetry, Disk-Cached Model Discovery & Wave 6.1 Polish (`v1.4`):** Upgrade `rika ui` to a Stage-First Cyber-Dojo Studio (`Option A` zero-build CSS + inline SVG Mecha-Orbs with collapsible raw SSE console, persistent shared inspector, above-the-fold Task Composer, and WCAG reduced-motion + Pause Motion controls); enrich `StreamEvent` with optional `activity`/`detail`/`sub_activity` telemetry plus read-only `is_running`/`active_command`/`total_turns` projection (monotonic post-lock `TURN_OK` count in `collect_room_state()`); persist redacted model discovery results out-of-tree in `model_cache.json`; deduplicate `agy` model families with per-model `supported_efforts` validation; guard against empty/placeholder `# Brief` council runs; format human-readable `#action-feedback` banners (`<= 240` chars, no raw JSON dumps); emit concise single-line bake-off lifecycle `detail` tickers; add phase-aware atmospheric SVG motion; and map `agy` `finished_reason == "print_timeout"` / `_PRINT_TIMEOUT_RE` `stderr` fallback to `TIMEOUT`. *(Detailed contracts live in [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](../superpowers/specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md) and [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](../superpowers/specs/2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md).)*
8. **Autonomous Swarm Orchestrator, Two-Tier Cross-CLI Verification & Option C Hybrid Split Cockpit (`v1.5` / Track B `v0.5.0`):** Add bounded dynamic multi-file orchestration (`rika swarm`) alongside Blind Council and Parallel Bake-Off: selectable `READ_ONLY` Lead Orchestrator (`[swarm].orchestrator_agent`, with `orchestrator_failover`) producing Kahn-validated Task DAGs with `casefold()` `allowed_paths` prefix locks; parallel `WORKTREE_WRITE` Worker Pool sharing global `max_concurrent_per_cli = 1` across roles + `429` failover; Two-Tier Verification Gate (pre-test commit onto `rika/swarm/<run_id>/t<task_id>_a<attempt_no>`, drift trial-rebase against `rika/swarm/<run_id>/integration` + Tier 1 `lint_cmd`/`test_cmd` or explicit `NONE_CONFIGURED`, Tier 2 cross-CLI `READ_ONLY` Verifier with in-place peer failover and `CROSS_CLI`/`SELF_VERIFIED` badge); additive `swarm_*` SQLite tables + `.rika/SWARM_BOARD.md` + `read_swarm_state` 5-key contract; live non-blocking controls (`pause [--immediate]`, `resume`, `cancel`, `inject`, `edit`, `override`); explicit human `rika swarm promote`; and Option C Hybrid Split Cockpit UI (`6` workspace tabs, animated topology flow + `RE-DO` arc, Live Task Queue Rail, `data-swarm-action` controls, `202 Accepted` async launch, and `event: swarm` SSE). *(Detailed contracts live in [2026-12-16-wave7-swarm-orchestrator-design.md](../superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md).)*
9. **Scoped Empirical Domain Memory, DAG Handoffs, Out-of-Scope Tier-1 Escalation & Chibi Mecha Workshop Bots (`v1.6` / Wave 8 `v0.6.0`):** Add verification-gated, zero-extra-LLM empirical memory (`domain_memories` SQLite table + atomic `.rika/MEMORY.md` mirror + `rika memory list|clear`) harvesting Channel A module-resolution fixes (`convention`) and Channel B coupled source <-> test invariants (`invariant`) strictly from `final_tier1_status == "PASSED"` merges with path-scoped nonced `<rika_untrusted_data role="repo_memory">` prompt injection; deterministic upstream -> downstream DAG handoffs (`handoff_md`, `merged_base_commit`) across a cancellable Phase-1 / zero-`await` Phase-2 merge architecture with DB-first bounded abort teardown; capture-time pre-truncation `parse_tier1_failures()` + Step-A/Step-B `[OUT_OF_SCOPE_TEST_HINT]` / `[SCOPE_ESCALATION]` immediate recovery and `scope_grace_used`; and animated Chibi Mecha Workshop Bots (`buildChibiBotSvg`), line-buffered `StreamingSecretRedactor`, `agy` 6-tuple stream deltas with SSE console coalescing, unified `resolveActiveStagePhase()`, external-lease `evaluateSwarmButton()` lockouts, consistent `_read_consistent_ui_bundle()` SSE polling, `"Attention"` queue counts, and hardened `_SWARM_VERIFIER_PROTOCOL`. *(Detailed contracts live in [2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md](../superpowers/specs/2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md).)*
10. **Parallel Multi-Agent Swarm Execution, Fair Scheduling & Expressive Bot Choreography (`v1.7` / Wave 9 `v0.7.0`):** Expose bounded Swarm concurrency & test-parallel controls (`MAX_CONCURRENT_PER_CLI_CAP = 4`, `MAX_TOTAL_WORKERS_CAP = 6`, `queries.read_swarm_config()`, `swarm.update_swarm_config()`, `GET/POST /api/swarm/config`, `rika swarm config`) while keeping legacy `.rika/config.toml` read tolerance; replace config-index worker bias with least-used & load-aware scheduling (`cli_dispatch_counts`, `_select_worker_agent()`, load-aware late-binding `select_verifier_agent()` + `cli_avail_event`), startup stale-`ERROR` zero-token auto-heal, role-scoped `run_excluded_workers` / `run_excluded_verifiers` circuit breakers, and disjoint per-module `tests/test_<module>.py` planning guidance; add zero-token agent health recovery (`ReadOnlyDatabase.list_dirty_agent_names()`, `settings.clear_agent_health_rows()`, `settings.reprobe_agent_health()`, `POST /api/agents/health-check`, `POST /api/agents/{agent_name}/health-check`, `rika doctor --reset-health`) preserving active unexpired `429` cooldowns; and upgrade `rika ui` with live topbar `SWARM RUNNING`/`SWARM PAUSING` status, Fixed Slot Bay (`swarmSlotMap` + `sessionStorage` slot affinity, `handoff` worker pose, single-owner `VERIFIER & BRANCH`), live `ORCHESTRATOR` `monitoring` transitions + SSE replay/failover fault preservation, role-locked `resolveChibiBotState()`, `formatActivityCaption()`, and distinct pure-DOM SVG chassis (`Commander`, `Forge Mech`, `Aegis Inspector`, `Scholar`). *(Detailed contracts live in [2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md](../superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md).)*

### Non-Goals & Out of Scope (Rev 1.7)
- **No 4th-LLM moderator or 1-shot `RIKA:BRIEF` LLM repair in Blind Council/Critique (`Track A`):** Zero extra LLM calls are spent compiling `RIKA:BRIEF` deltas or moderating `council`/`critique` rounds.
- **No local LLMs, `PINNED` human memory tier, `7th` UI Memory tab, `/api/memory*` HTTP routes, or `NONE_CONFIGURED` memory harvesting (`Wave 8`):** `decisions` -> `.rika/DECISIONS.md` (`rika lock`) remains the sole human-curated canonical tier; `rika mcp` retains its `5`-tool read-only contract without memory tools or tombstones.
- **No unauthenticated health resets, cooldown bypasses, legacy config read breaks, or `<svg>` DOM teardown (`Wave 9`):** Zero-token health checks never reset missing/unauthenticated CLIs or active unexpired `429` cooldowns, never mutate `collect_room_state()` (`12` keys) / `read_swarm_state()` (`5` keys) / SQLite table schemas, never reject pre-Wave-9 `.rika/config.toml` values on read, and never tear down `<svg>` nodes across task transitions.
- **No 4th-LLM moderator or 1-shot `RIKA:BRIEF` LLM repair in Blind Council/Critique (`Track A`):** Zero extra LLM calls are spent compiling `RIKA:BRIEF` deltas or moderating `council`/`critique` rounds.
- **No local LLMs, `PINNED` human memory tier, `7th` UI Memory tab, `/api/memory*` HTTP routes, or `NONE_CONFIGURED` memory harvesting (`Wave 8`):** `decisions` -> `.rika/DECISIONS.md` (`rika lock`) remains the sole human-curated canonical tier; `rika mcp` retains its `5`-tool read-only contract without memory tools or tombstones.
- **No recursive swarm-of-swarms (`max_depth = 1`) or unpromoted `repo_root` auto-mutation (`Track B`):** Swarm workers run with `RIKA_NESTED=1` (cannot spawn nested sub-swarms) and commit only onto isolated out-of-tree branches until explicit human `rika swarm promote`.
- **No OAuth/token extraction or raw API proxying:** Invoke only unmodified official vendor CLI binaries via subprocess argument arrays.
- **No multi-domain `.rika/` workspaces:** Enforces one domain (`rooms.id = 'default'`) per repository `.rika/` directory.
- **No Electron/Tauri wrappers or Node/Vite build pipelines:** `rika ui` uses vanilla HTML/CSS/JS served by Python.
- **No mutating MCP tools, MCP `resources/*` endpoints, or HTTP/SSE MCP transports:** `rika mcp` is strictly read-only and tool-only over `stdio`; mutations stay CLI/UI-only.
- **Deferred Work:** Tracked in [docs/ROADMAP.md](../ROADMAP.md).

---

## 2. Runtime Stack & Non-Negotiable Guardrails

- **Stack:** Python 3.14+ managed by `uv`, standard-library `sqlite3` (3.50+), `typer`, `pydantic`, `psutil`, prebuilt binary wheels only (`--only-binary :all:` verified on Python 3.14.3). Layer 2 (`rika ui`) uses Starlette/Uvicorn + Server-Sent Events (SSE) + vanilla static HTML/CSS/JS. Layer 3 (`rika mcp`) uses stdlib binary `stdio` JSON-RPC 2.0 + `pydantic`.
- **Target Platforms:** Windows 11 (PowerShell/CreateProcess) and POSIX (Linux/macOS).

**Engineering Guardrails:**
1. **No Naive Group Chat:** Agents never converse in unstructured loops; all cross-agent visibility happens via compiled round deltas at explicit barriers.
2. **Zero-Hallucination CLI Integration:** Every adapter flag and output parser is verified against live `--help` output and recorded in [ADAPTER_NOTES.md](ADAPTER_NOTES.md) before production adapter code is wired.
3. **Graceful Degradation:** Rate limits, timeouts, or errors from one CLI never deadlock the domain; remaining healthy agents proceed when quorum is met.
4. **Prompt & Process Safety:** Prompts travel via `stdin` (never `argv`), subprocesses run in isolated process trees (Win32 Job Objects / POSIX process groups), and peer inputs are framed as untrusted data.

---

## 3. Layered Architecture & Security Model

### Layer 1: Headless Core & CLI (`rika`)
All state, subprocess management, delta compilation, read-only queries, and git worktree orchestration live in one UI-independent Python package:
- `.rika/` blackboard projection & SQLite WAL state engine, separated cleanly into writable lease-fenced state management and a dedicated read-only SQLite facade (`?mode=ro` + `PRAGMA query_only=ON`, single-snapshot `BEGIN DEFERRED` reads, pure in-memory cooldown-expiry projection, and unbounded round-author queries across `events`)
- Shared Layer 1 read-only query layer (`src/rika/queries.py`) enforcing `.rika/` symlink containment, SQLite artifact registration verification (`rounds` + `config.toml` or `events`), canonical SQLite decision rendering, `.rika/` repo-relative POSIX paths, secret redaction across CLI/Web UI/MCP, `collect_room_state()`'s 12-key contract (with cumulative `total_turns` per agent), `read_swarm_state()`'s 5-key contract `{"run", "tasks", "controls", "attempts", "board_md"}`, `read_swarm_config()` (`{**cfg.swarm.model_dump(), "test_parallel": bool}`), `read_memory_state()` (`{"entries", "count", "enabled"}`), `_read_consistent_ui_bundle()` (single-snapshot room + swarm bundle), `read_swarm_task_diff()`, and `check_swarm_phase_compatibility()`, paired with `ReadOnlyDatabase.list_dirty_agent_names()` and shared Layer 1 recovery/re-probe helpers `settings.clear_agent_health_rows()` + `settings.reprobe_agent_health()` *(see [2026-12-14-v1x-interop-bridges-design.md](../superpowers/specs/2026-12-14-v1x-interop-bridges-design.md) and [2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md](../superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md))*
- Out-of-tree run staging barrier, NDJSON stream logs, and line-buffered `blackboard.StreamingSecretRedactor`
- Deterministic `RIKA:BRIEF` parser, `sanitize_untrusted_text()` breakout sanitizer, and delta compiler (`src/rika/compiler.py`), scoped empirical domain memory & DAG handoff compiler (`src/rika/memory.py`), plus Swarm DAG / `allowed_paths` / `rika-swarm-plan` / `rika-verdict` schemas (`src/rika/swarm_schemas.py`)
- Subprocess process-tree runner & CLI adapters (`agy`, `codex`, `claude`)
- Shared out-of-tree git/worktree/check/process-tracker primitives (`src/rika/worktrees.py`, including `run_git_async()`, `diff_tree_status_paths()`, and `on_step_output`), parallel `git worktree` bake-off manager (`src/rika/bakeoff.py`), and autonomous Swarm coordinator + Two-Tier Verifier Gate (`src/rika/swarm.py`, including `parse_tier1_failures()` / `filter_oos_failures()`)

### Layer 2: Thin Local Domain Web UI (`rika ui`)
An optional local HTTP + SSE viewer and phase controller exposing Layer 1 state over `127.0.0.1`:
- **Network, Host & Auth Security:**
  - Startup **rejects any non-loopback `ui.host`** override; binds strictly to `127.0.0.1` on an ephemeral or configured port.
  - Generates a cryptographically random single-use `launch_token` (exchanged at `/auth`) and a per-process programmatic `bearer_token` (exposed on the in-process `UiServerHandle` for programmatic/test callers, constant-time validated, valid for the server process lifetime). `GET /auth?token=<launch_token>` (exempt from session-cookie auth, still enforcing `Host`) validates the launch token in constant time, marks it consumed, sets an `HttpOnly; SameSite=Strict` session cookie, and redirects to `/` with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`.
  - **Every HTTP route** (`/auth`, `/favicon.ico` `204`, `GET` static files, `GET /api/*`, `GET /api/swarm`, `GET /api/stream`, and `POST`/`PATCH` mutations) enforces `Host == 127.0.0.1:<bound_port>` (anti-DNS-rebinding). All routes except `/auth` require a valid session cookie or `Authorization: Bearer` token. Cookie-authenticated mutating requests (`POST`/`PATCH`/`PUT`/`DELETE`, including `/api/agents/{agent_name}`, `/api/models/discover`, and `/api/swarm/*` mutations) require `Origin == http://127.0.0.1:<bound_port>` and `Sec-Fetch-Site: same-origin` (rejecting missing `Origin`); `GET /api/stream` SSE requires `Sec-Fetch-Site: same-origin` (and matching `Origin` if present). Regular `GET /api/*` and static routes rely on cookie `SameSite=Strict` + `Host` checks, and non-browser `Authorization: Bearer` clients are exempt from browser `Origin`/`Sec-Fetch-Site` checks.
- **Agent Configuration, On-Demand Model Discovery, Zero-Token Health Re-Probe & Swarm HTTP Control Plane:**
  - `POST /api/agents/health-check` (registered strictly ahead of `{agent_name}`) and `POST /api/agents/{agent_name}/health-check` validate `_EmptyPayload`, enforce the pre-probe lease guard when dirty clearable rows exist, run concurrent `adapter.check_health(smoke=False)` (`0` LLM tokens), and delegate lease-fenced resets to `settings.clear_agent_health_rows(..., preserve_active_cooldown=True)` strictly when `found is True and authenticated is True` (never clearing active unexpired `429` cooldowns).
  - `POST /api/agents/{agent_name}` acquires the SQLite domain lease, rejects reserved `"health-check"` / `"rika"` names (`400`), validates strict `model` / per-adapter & per-model `effort` / `enabled` inputs against flag injection and discovered `supported_efforts` rules, atomically persists `.rika/config.toml` under symlink containment, and reconciles active sessions and `reported_model` provenance.
  - `POST /api/models/discover` validates `.rika/` containment and exposes cached 0-token vendor model discovery backed by an async server lock, session cache, and out-of-tree `%LOCALAPPDATA%/rika/model_cache.json` (`~/.cache/rika/model_cache.json`); `GET /api/state` (projecting `lease_active`, `is_running`, and cumulative `total_turns`), `GET /api/swarm` (delegating to `queries.read_swarm_state()`), `GET /api/swarm/config` (delegating to `queries.read_swarm_config()` with `Cache-Control: no-store`), and `GET /api/stream` (`stream_endpoint()` polling `queries._read_consistent_ui_bundle(repo_root)` on every tick—emitting initial `snapshot -> swarm (if run) -> stream (replay=True)`, live `swarm -> snapshot -> stream` even when `new_lines` is empty, and one-shot `run: null` on reset) remain strictly subprocess-free.
  - Swarm HTTP routes expose non-blocking `202 Accepted` launch/resume (`POST /api/swarm/start`, `POST /api/swarm/resume`), lease-safe live controls (`POST /api/swarm/pause`, `POST /api/swarm/cancel`, `GET/POST /api/swarm/config` via `swarm_config_endpoint` updating `orchestrator_agent`, `verifier_agent`, `max_concurrent_per_cli` `1..4`, `max_total_workers` `1..6`, and `test_parallel`, `POST /api/swarm/tasks`, `PATCH /api/swarm/tasks/{task_id}`, `POST /api/swarm/tasks/{task_id}/override`), `GET /api/swarm/tasks/{task_id}/diff` (`text/plain` slice), `POST /api/swarm/promote`, and `POST /api/swarm/clean`. Server lifespan shutdown issues `--immediate` swarm pause, awaits up to `4.0s` (`timeout_graceful_shutdown=5`), and reaps active `swarm:*` process trees before exiting.
  - The frontend runs the **Option C Hybrid Split Cockpit** (`6` tabs: `Artifacts | Bake-Off | Swarm | Decisions | History | Brief`), renders all state/stream updates with `textContent`-only DOM construction (no `innerHTML` or inline `style`), displays live `SWARM RUNNING`/`SWARM PAUSING` topbar state (`.status-live-swarm` in `renderRoomState()`), validates Swarm concurrency composer inputs (`#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `parseBoundedIntInput()`, `fetchSwarmConfig()`, `updateSwarmConcurrencyHint()`), exposes zero-token Roster `Check Health` / `Re-probe` buttons (`syncHealthButtons()`, `reprobeAgentHealth()`), reconciles a Fixed Slot Bay (`swarmSlotMap` + `sessionStorage` slot affinity, keeping `VERIFYING` tasks on their worker card in dimmed `handoff` pose while `VERIFIER & BRANCH` is sole `data-bot-role="verifier"` owner with queue badge) and expressive role-locked **Chibi Mecha Workshop Bots** (`buildChibiBotSvg()`, `viewBox="0 0 180 140"`, `0` `<defs>` IDs, preserving all 16 core SVG classes plus role-specific `Commander` `chibi-orch-wing`/`chibi-orch-holo`/`chibi-orch-baton`/`chibi-monitor-visor`, `Forge Mech` `chibi-worker-brow`/`chibi-worker-pauldron`/`chibi-handoff-visor`, `Aegis Inspector` `chibi-verifier-hood`/`chibi-verifier-chevron`/`chibi-verifier-tablet`, and `Scholar` chassis) via `resolveChibiBotState()` and `formatActivityCaption()`, transitions `ORCHESTRATOR` cleanly to `monitoring` while preserving SSE replay/failover fault state, coalesces `entry.delta === true && entry.kind === "stdout"` SSE lines cleanly (`<= 512` chars/line), unifies phase banners via `resolveActiveStagePhase(snapshot)`, enforces external-lease & `ERROR`-room lockouts in `evaluateSwarmButton()`, separates `"Attention"` (`redoCount` vs `stalledCount` in `buildSwarmRedoArc()`), preserves open drafts across 1 Hz SSE updates via persistent `<dialog>` modals, formats concise `#action-feedback` banners (`<= 240` chars), and gates compositor-only animations behind `prefers-reduced-motion` and Pause Motion. *(Module-level schemas and UI layout contracts live in [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](../superpowers/specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md), [2026-12-16-wave7-swarm-orchestrator-design.md](../superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md), [2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md](../superpowers/specs/2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md), and [2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md](../superpowers/specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md).)*
- **XSS-to-RCE & Path-Traversal Defenses:**
  - Strict response headers on all routes: `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'` and `X-Content-Type-Options: nosniff`. All artifact, diff, and stream APIs return explicit `application/json` or `text/plain; charset=utf-8`.
  - The frontend renders all untrusted agent artifacts, decisions, model labels, and `git diff` output exclusively via `textContent` / DOM text nodes (raw `innerHTML` is forbidden on dynamic content).
  - Static asset serving stays contained inside the package's static directory in `ui_server.py`, while domain state, registered artifact, and non-`CLEANED` bake-off diff endpoints delegate to the shared Layer 1 read-only query layer (enforcing SQLite registration, `.rika/` symlink containment, and Windows-normalized `realpath` bounds).
- **Live Streaming & Control:** Layer 1 `run_turn()` accepts an optional `on_event(StreamEvent)` callback (with optional `task_id` / `role`) and appends redacted NDJSON progress events to an out-of-tree stream log (`<staging_root>/streams/<mode>_r<N>_a<attempt>_<agent>.ndjson`, `bakeoff_<run_id>_<agent>.ndjson` during bake-offs, or `swarm_<run_id>_c<cycle>_orch_<agent>.ndjson` / `swarm_<run_id>_t<task_id>_a<attempt>_<role>_<agent>.ndjson` during swarms). `rika ui` tails active stream logs (bounding initial SSE replay to `_MAX_INITIAL_STREAM_LINES = 200` lines and deriving fallback `(task_id, role)` from `swarm_*.ndjson` filenames when absent) to push SSE updates and acquires the same SQLite domain lease when locking decisions, editing agent/swarm config, or triggering commands.

### Layer 3: Read-Only IDE Interop Bridges (`rika mcp` & `SKILL.md`)
*(Full protocol framing, schemas, and error contracts are specified in [2026-12-14-v1x-interop-bridges-design.md](../superpowers/specs/2026-12-14-v1x-interop-bridges-design.md).)*
- **Tool-Only Read-Only Stdio MCP Server (`rika mcp [--repo PATH] [--print-config]`):**
  - Communicates over binary UTF-8 newline-delimited JSON-RPC 2.0 on `stdin`/`stdout` (diagnostics on `stderr`, zero extra runtime dependencies beyond stdlib + `pydantic`), negotiating MCP protocol versions `2025-06-18`, `2025-03-26`, and `2024-11-05` (`structuredContent` emitted only on non-error responses when negotiated `>= 2025-06-18`).
  - **Global-First + Optional Pin:** Without `--repo`, resolves repositories from optional `repo_path` (or `cwd`) via `.git`-bounded ancestor walk-up (never escaping an uninitialized git repo, never creating files, never reading outside `.rika/`). With `--repo <path>`, rejects `repo_path` arguments outside the pinned root.
  - **Tool-Only Surface (`readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false`):** Exposes 5 read-only tools (`rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff` with paginated `offset`/`max_chars` slicing and untrusted-data framing) backed strictly by Layer 1 read-only SQLite + symlink-safe `.rika/` queries. MCP `resources/*` are intentionally omitted in v1.x.
- **Nested-Safe Recursion Guard (`RIKA_NESTED=1`):** Child adapter subprocesses (`agy`, `codex`, `claude`) receive `RIKA_NESTED=1` (stripped from bake-off verification commands). Rika CLI commands touching `.rika/`, spawning processes, or installing skills refuse execution (`exit 2`), while `rika mcp` performs a nested-safe empty handshake (`tools/list -> []`, returning `isError: true` on tool calls) so globally configured child turns do not crash at MCP startup.
- **Bundled IDE `SKILL.md` (`rika skill`):** Packaged inside the wheel (`src/rika/skills/rika/SKILL.md`, verified with behavioral pressure scenarios) and surfaced via `rika skill` (`stdout` UTF-8 or `--install project|global --target agents|gemini|claude` / `--output`). Teaches IDE agents non-recursion, `.rika/` single-writer rules, untrusted-data handling, token-first MCP reads, and human checkpoints before `rika lock`, `rika bakeoff`, and `rika swarm promote`.

---

## 4. Token-Minimization, Staging Barrier & Output Contract

### 4.1 Read-Only Ownership, Cleanliness Guard & Atomic Staging Barrier
In `READ_ONLY` discussion rounds (`council`, `critique`, `retry`), **agents never write to `.rika/` or the repository**.
1. Rika derives `<repo_hash>` as `sha256(os.path.normcase(os.path.realpath(repo_root)))[:16]` and stages in-flight outputs and stream logs out-of-tree under `%LOCALAPPDATA%/rika/runs/<repo_hash>/` (Windows) or `~/.cache/rika/runs/<repo_hash>/` (POSIX).
2. Before starting a `READ_ONLY` round, Rika snapshots `.rika/` file SHA-256 hashes and—if inside a git repo—`git status --porcelain -uall` plus SHA-256 hashes of all existing dirty/untracked non-ignored files (or a non-git workspace file hash walk).
3. Rika runs each CLI in verified read-only mode (`READ_ONLY`) and captures structured stdout (`json`/`stream-json`) or adapter-CLI output flag (`-o <raw_file>`, cleaned up after parsing) into per-attempt staging (`<staging_root>/r<N>_a<attempt>/<agent>_turn.md`). Concurrent Round `N` peers cannot read each other's in-flight files, guaranteeing strict blind independence.
4. After all Round `N` agents exit/timeout/grace-expire, Rika re-checks working-tree (including dirty-file content hashes) and `.rika/` cleanliness (and any temporary retry workspace); if any unauthorized repository mutation occurred during a `READ_ONLY` round, Rika marks the round `FAILED` and refuses to publish tainted artifacts.
5. Otherwise, when quorum is met, Rika redacts secrets, compiles `r<N>_delta.md`, and **atomically publishes** (`temp file + fsync + os.replace`) `.rika/artifacts/r<N>_<agent>.md` and `.rika/deltas/r<N>_delta.md`.

### 4.2 Hot State vs. Cold Artifacts (Deterministic Character Budgets)
Budgets are enforced deterministically in **Unicode characters** (`len(str)`, with approximate token counts in parentheses):
- **Hot State (auto-injected into fresh sessions):**
  - `System Protocol` + untrusted-data framing (~1,200 chars / ~300 tokens)
  - `BRIEF.md` (hard cap `2,000` chars / ~500 tokens; `rika init` writes starter `# Brief\n\n`, and `rika council` rejects empty/placeholder `# Brief` input as well as briefs exceeding `brief_max_chars` without silent truncation; while `phase == 'INIT'` and `current_round == 0`—including after a `FAILED` Round 1 attempt—`rika council "<task>"` may still update `BRIEF.md`, after which it is immutable)
  - `DECISIONS.md` (hard cap `4,000` chars / ~1,000 tokens; single decisions whose formatted title+body exceed `decisions_max_chars` are rejected by `rika lock`. When adding a valid decision would exceed cap, older superseded entries—and if still over budget, oldest active decision bodies—roll into `.rika/archive/decisions_archive.md`, leaving a compact `D-<id>: <title> [archived]` index line; if even the index exceeds `decisions_max_chars`, rendered output is strictly hard-capped at `decisions_max_chars`)
  - `MANIFEST.md` (active-phase index formatted as `# Manifest` + 1 `- <repo_relative_posix_path>` bullet per published artifact/active diff, hard cap `1,200` chars / ~300 tokens; truncates oldest non-current round lines first if exceeded)
  - `Current Delta` (`r<N-1>_delta.md` on Round `N` critique, or unread `round_deltas` with `seq > last_seen_seq` deduplicated to the latest `attempt_no` per `round_no`; payload capped at `1,200` chars per agent)
- **Cold Artifacts (on disk only, 0 auto-injected chars):** Full agent proposals and diffs in `.rika/artifacts/`. Starting in Round 2 (`critique`), `MANIFEST.md` lists exact published cold artifact paths so peers may inspect a peer's full proposal with their native read tools only when verifying a specific claim.

### 4.3 Cache-Friendly Prompt Ordering & Adaptive Session Continuity
- **Prompt Ordering:** Fresh sessions order prompt sections strictly static-to-dynamic: `System Protocol` -> `BRIEF.md` -> `DECISIONS.md` (append-only) -> `MANIFEST.md` -> `Delta & Task`.
- **Stateless Baseline + Adaptive Resume:** Stateless delta replay is the guaranteed baseline across all adapters. When an adapter supports verified session resume (`cli_session_id`), Rika resumes only if **all** hold:
  1. Prior turn finished with `status == 'OK'` (never resume after `TIMEOUT`, `ERROR`, `RATE_LIMITED`, or straggler kill),
  2. Elapsed time since `last_turn_at` is within `session_cache_ttl_sec` (default `270`s),
  3. `cwd` has not changed (never reuse discussion sessions in a bake-off worktree),
  4. No `rika lock` / decision change (`decisions_rev` matches `rooms.decisions_rev`),
  5. `turn_count < max_session_turns` (default `6`), and
  6. Configured `model` and `effort` match `agent_sessions.{model,effort}`.
  Otherwise Rika archives the session row (`is_active = 0`, `archived_at = now`) and starts a clean session seeded with current hot state. `rika critique --fresh` forces clean sessions to eliminate Round 1 self-anchoring.
- **Watermark Semantics:** `agent_sessions.last_seen_seq` stores the highest `round_deltas.seq` already delivered to that active session, updated on every `OK` turn (both fresh and resumed). Resumed sessions inject only the latest `attempt_no` row per `round_no` among `round_deltas` rows with `seq > last_seen_seq`, preventing duplicate injection when a prior round was retried.

### 4.4 `RIKA:BRIEF` Output Contract & Zero-LLM Fallback
Rika uses one universal primary contract across all adapters (no extra LLM self-repair turns):
- Instruct each discussion prompt to begin with a fenced JSON block (` ```rika-brief ... ``` `) containing all four fields:
  - `position` (`str`, max `200` chars)
  - `key_choices` (`list[str]`, serialized bullets max `350` chars)
  - `risks_or_conflicts` (`list[str]`, serialized bullets max `350` chars)
  - `files_referenced` (`list[str]`, serialized list max `150` chars)
  followed by `## Full Proposal & Tradeoffs`.
- *(Optional adapter optimization: if [ADAPTER_NOTES.md](ADAPTER_NOTES.md) verifies a CLI supports native `--json-schema`/`--output-schema` cleanly alongside live streaming without Windows shim quoting bugs, the adapter may pass a schema file; any schema parse failure still falls straight to deterministic fallback below.)*
- **Parser & Immediate Deterministic Fallback (0 LLM Calls):**
  1. Parse the first top-level ` ```rika-brief ... ``` ` block (skipping Markdown `>` blockquotes); require a valid JSON dict with non-empty `position` and `key_choices` (`risks_or_conflicts` and `files_referenced` may be empty lists `[]`), strip any embedded `<rika_peer_data` / `</rika_peer_data` or HTML comment markers, and truncate/enforce per-field caps above (`1,050` chars content + `<= 150` chars headings/formatting = `<= 1,200` chars total within `delta_per_agent_max_chars`).
  2. If the block is missing, truncated, or invalid JSON, deterministically extract the first Markdown heading and leading bullet lines (or first sentences) up to `1,200` chars, truncating at clean Unicode boundaries and closing any unclosed code fences. Tag the delta entry `[UNVALIDATED FALLBACK]` and log a `SCHEMA_WARNING` event (`author = <agent_name>`).

### 4.5 Prompt Injection & Secret Redaction
- **Untrusted Framing:** Each agent's compiled delta payload (`<= 1,200` chars) is wrapped **after** truncation inside `<rika_peer_data agent="..." nonce="<rand>"> ... </rika_peer_data>` tags (escaping any residual `<rika_peer_data` / `</rika_peer_data>` tag text inside fallback payloads) so closing tags can never be severed. Swarm, fresh discussion (`not is_resumed`), and Bake-Off prompts (`prompts.py`) likewise sanitize metadata (`compiler.sanitize_untrusted_text()`) and wrap bounded untrusted payloads (`SWARM_BOARD.md`, Tier 1 logs, diffs, verifier feedback, scoped `repo_memory`, and upstream `task_handoff`) inside `<rika_untrusted_data role="worker_diff|tier1_log|verifier_feedback|repo_context|repo_memory|task_handoff" nonce="<16-hex>"> ... </rika_untrusted_data>` tags via `wrap_untrusted_data()` / `_wrap_bounded_untrusted()` (omitting `repo_memory` on resumed Critique turns and Verifier turns so `agent_sessions` KV caches stay intact).
- **Secret Redaction:** Deterministic regex redaction (API keys, bearer tokens, private key blocks/headers using bounded non-backtracking patterns, `.env` assignments matching `*_KEY`/`*_TOKEN`/`*_SECRET`/`*_PASSWORD`) and line-buffered `blackboard.StreamingSecretRedactor` (64 KiB single-line cap, `_redact_non_pem_segment()` for unclosed `.env` quotes, cross-chunk PEM `BEGIN..END` / split-opener preservation, and `flush()` cleanup) run before persisting or returning any `StreamEvent`, `events.summary_md`, `agent_health.last_error`, `worktrees.check_summary`, `SWARM_BOARD.md`, `MEMORY.md`, `domain_memories`, `swarm_*` rows/feedback, `git diff` output, `stderr_snippet`, artifact, or delta.

---

## 5. On-Disk Storage, Canonical Decisions & SQLite Schema

`rika init` creates `.rika/` and verifies/appends `.rika/`, `.worktrees/` (guarding custom local `worktree_root` overrides), and `*.sqlite*` to `.gitignore`.

```text
.rika/
├── config.toml                   # Agent profiles, binary paths, budgets, bakeoff & swarm settings
├── state.sqlite                  # Canonical runtime state, health, rounds, decisions, swarm_*, PIDs
├── BRIEF.md                      # Task spec + constraints (immutable once Round 1 completes)
├── DECISIONS.md                  # Deterministic read-only projection of SQLite decisions
├── MANIFEST.md                   # Auto-generated active-phase index
├── MEMORY.md                     # Bounded read-only projection of SQLite domain_memories (created on first memory)
├── SWARM_BOARD.md                # Bounded read-only projection of active Swarm run, tasks & badges
├── archive/                      # Rolled-over decision bodies when DECISIONS.md caps
├── deltas/
│   ├── r1_delta.md               # Compiled cross-agent brief
│   └── r2_delta.md               # Compiled Round 2 critique brief
└── artifacts/                    # Cold storage (written atomically by Rika only)
    ├── r1_agy.md
    ├── r1_codex.md
    ├── r1_claude.md
    ├── bakeoff_<run_id>_<agent>.diff
    └── swarm_<run_id>_t<task_id>_a<attempt_no>.diff
```

### Canonical Decisions & `rika lock`
- **Single Source of Truth:** SQLite `decisions` is the sole canonical append-only store. `DECISIONS.md` is regenerated deterministically after every lock action (and read-only consumers project directly from SQLite `decisions`). Normal new/superseding rulings append `### D-<id>: <title> [(SUPERSEDES D-<old>)]` at EOF until rollover occurs.
- **Ergonomic `rika lock`:** Disallowed in `INIT` phase (requires `COUNCIL`, `CRITIQUE`, `LOCKED`, or `BAKEOFF`). Supports non-interactive flags (`--title "..." --body "..." [--supersedes D-1]`) and `--edit` (opens `$VISUAL`, `$EDITOR`, or `notepad`/`vi` on a temporary `.md` template with `title:` / `supersedes_id:` headers above a `---` body divider), validates inputs and `supersedes_id` existence, commits inside `BEGIN IMMEDIATE`, re-renders `DECISIONS.md`, increments `decisions_rev`, advances `rooms.phase`, and archives active `agent_sessions` (preserving `rooms.status` if `ERROR` until cleanliness recovery succeeds).

### SQLite Pragmas, Concurrency & Schema
Writable connections open with:
`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;`
Read-only query connections open with `?mode=ro`, `PRAGMA busy_timeout=5000; PRAGMA query_only=ON; PRAGMA foreign_keys=ON;` inside `BEGIN DEFERRED` snapshots.
All timestamps are ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). Write transactions use `BEGIN IMMEDIATE`.

- `rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
  - Seeded by `rika init` with `id = 'default', name = 'default', phase = 'INIT', status = 'IDLE', current_round = 0, decisions_rev = 0`.
  - `phase`: `INIT | COUNCIL | CRITIQUE | LOCKED | BAKEOFF`
  - `status`: `IDLE | RUNNING | ERROR` (`ERROR` gates `bakeoff` and recovers cleanly via `council`, `critique`, or `retry` once repository cleanliness issues are resolved; `rika lock` preserves `status = 'ERROR'`)
- `leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL)` — Atomic domain mutex; long commands renew `heartbeat_at` / `expires_at` every 15s (60s TTL). Every mutating `BEGIN IMMEDIATE` SQLite write and atomic `.rika/` publish re-verifies `lease_token` matches the active row (fencing stale post-sleep processes). Stale leases with dead `owner_pid` (verified with `owner_create_time`, treating `STATUS_ZOMBIE` as dead and falling back to PID liveness if `create_time` is `None`) or expired `expires_at` are reclaimed on startup.
- `active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL, task_id INTEGER, role TEXT)` — Recorded before/at spawn for every adapter, `bakeoff`, and `swarm` subprocess (`bootstrap_cmd`, `lint_cmd`, `test_cmd`, plus `orchestrator`/`worker`/`verifier` turns with `task_id` and `role`, migrated idempotently on pre-Wave 7 DBs). Startup reaps any row not owned by a live lease after verifying `pid != os.getpid()` and `process_create_time` (preventing PID-reuse kills; if `process_create_time` is `None`, falls back to PID liveness only).
- `agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, reported_model TEXT, reported_for_model TEXT, reported_for_effort TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (room_id, agent_name))`
  - `status`: `READY | RATE_LIMITED | ERROR` (`TIMEOUT` maps to `status = ERROR`, `last_error = 'TIMEOUT'`). `reported_model` persists the latest secret-redacted vendor-reported model alongside config provenance (`reported_for_model`, `reported_for_effort`): updated/cleared on `OK` turns, updated when an error/timeout/rate-limit turn emits a model or cleared when its provenance mismatches current config (otherwise preserved), and projected to `None` in read-only queries whenever `.rika/config.toml` changes. Decoupled from `agent_sessions` so cooldowns persist across TTL resets, `rika lock`, and `bakeoff`. Read-only paths project expired `cooldown_until` as `READY` in memory (and default missing columns to `None` on pre-v1.3 DBs); writable paths apply rollback-safe `ALTER TABLE` migrations (only setting migrated state post-`COMMIT`) and perform physical cooldown resets during lease-held writes or `rika status --clear-cooldown <agent|all>`.
- `agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, model TEXT, effort TEXT, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT)` — Unique partial index on `(room_id, agent_name) WHERE is_active = 1`. Legacy `v0.1.0`/`v0.2.0` databases auto-migrate missing `model`/`effort` columns idempotently inside write transactions.
- `rounds (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, attempt_no INTEGER NOT NULL DEFAULT 1, mode TEXT NOT NULL, status TEXT NOT NULL, quorum_required INTEGER NOT NULL, succeeded_count INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (room_id, round_no))`
  - `mode`: `COUNCIL | CRITIQUE`
  - `status`: `RUNNING | PARTIAL_OK | COMPLETED | QUORUM_NOT_MET | FAILED` (rerunning `council` or `critique` after a `FAILED` round updates the existing `(room_id, round_no)` row with incremented `attempt_no`; `QUORUM_NOT_MET` requires `rika retry` rather than rerunning `council`/`critique`)
- `round_deltas (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, attempt_no INTEGER NOT NULL DEFAULT 1, delta_path TEXT NOT NULL, content_md TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (room_id, round_no, attempt_no))` — `rika retry` increments `attempt_no` and inserts a new row with a higher `seq`; resumed sessions deduplicate to the latest `attempt_no` per `round_no`.
- `events (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, author TEXT NOT NULL, type TEXT NOT NULL, summary_md TEXT, artifact_path TEXT, exit_code INTEGER, duration_ms INTEGER, created_at TEXT NOT NULL)`
  - `round_no`: callers pass `round_no` explicitly (`None` resolves internally to `rooms.current_round` for non-round events such as `DECISION_LOCKED` and `BAKEOFF_CHECK`).
  - `author`: `<agent_name>` (including `SCHEMA_WARNING` and per-agent `BAKEOFF_CHECK`) or `'rika'` (system events such as `DECISION_LOCKED`, `ROUND_COMPILED`, and crash-recovery `TURN_ERROR`).
  - `type`: `TURN_OK | TURN_RATE_LIMITED | TURN_TIMEOUT | TURN_ERROR | COOLDOWN_SKIPPED | SCHEMA_WARNING | ROUND_COMPILED | DECISION_LOCKED | BAKEOFF_CHECK`
- `decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), title TEXT NOT NULL, body TEXT NOT NULL, supersedes_id INTEGER REFERENCES decisions(id), locked_at TEXT NOT NULL)`
- `worktrees (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), run_id TEXT NOT NULL, agent_name TEXT NOT NULL, branch_name TEXT NOT NULL, path TEXT NOT NULL, base_commit TEXT NOT NULL, status TEXT NOT NULL, check_exit_code INTEGER, check_summary TEXT, created_at TEXT NOT NULL, cleaned_at TEXT)`
  - `status`: `ACTIVE | PASSED | FAILED | ERROR | CLEANED` (persisted diffs live at `.rika/artifacts/bakeoff_<run_id>_<agent_name>.diff` and remain inspectable until `rika clean` marks the worktree `CLEANED` once its path is removed)
- **Additive Wave 7/8 Swarm & Memory Tables (`swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`, `domain_memories`):** Created idempotently in `init_schema()` / `_ensure_schema_migrations()` without altering `rooms` or `events`; `ReadOnlyDatabase` checks `sqlite_master` so unmigrated `v0.4` DBs cleanly return `read_swarm_state` = `{"run": None, "tasks": [], "controls": [], "attempts": [], "board_md": ""}` (the canonical **5-key API contract**) and `list_domain_memories()` returns `[]`:
  - `swarm_runs (id TEXT PRIMARY KEY, room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id), goal_md TEXT NOT NULL DEFAULT '', base_branch TEXT NOT NULL DEFAULT '', base_commit TEXT NOT NULL DEFAULT '', integration_branch TEXT NOT NULL DEFAULT '', integration_worktree TEXT NOT NULL DEFAULT '', orchestrator_agent TEXT NOT NULL DEFAULT 'agy', verifier_agent TEXT NOT NULL DEFAULT 'codex', orchestrator_session_id TEXT, orchestrator_decisions_rev INTEGER NOT NULL DEFAULT 0, orchestrator_model TEXT NOT NULL DEFAULT '', orchestrator_effort TEXT NOT NULL DEFAULT '', max_total_workers INTEGER NOT NULL DEFAULT 3, review_plan INTEGER NOT NULL DEFAULT 0, status TEXT CHECK (status IN ('RUNNING','PAUSING','PAUSED','COMPLETED','FAILED','CANCELLED','INTERRUPTED')), cycle_count INTEGER NOT NULL DEFAULT 0, no_progress_count INTEGER NOT NULL DEFAULT 0, scope_grace_used INTEGER NOT NULL DEFAULT 0, total_tasks INTEGER NOT NULL DEFAULT 0, total_llm_turns INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', finished_at TEXT, stop_reason TEXT, promoted_at TEXT, cleaned_at TEXT)`
  - `swarm_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES swarm_runs(id), task_key TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 100, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', acceptance_criteria_json TEXT NOT NULL DEFAULT '[]', allowed_paths_json TEXT NOT NULL DEFAULT '["*"]', depends_on_json TEXT NOT NULL DEFAULT '[]', preferred_agent TEXT, assigned_agent TEXT, verifier_agent TEXT, cross_cli_verified INTEGER, status TEXT CHECK (status IN ('QUEUED','RUNNING','VERIFYING','FINISHED','REDO','INVALID','UNFINISHED','INTERRUPTED','CANCELLED')), retry_count INTEGER NOT NULL DEFAULT 0, remediated_after_attempt_no INTEGER NOT NULL DEFAULT 0, rate_limit_count INTEGER NOT NULL DEFAULT 0, last_feedback TEXT, last_diff_path TEXT, merged_base_commit TEXT, merged_commit TEXT, handoff_md TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (run_id, task_key))`
  - `swarm_task_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES swarm_tasks(id), run_id TEXT NOT NULL REFERENCES swarm_runs(id), attempt_no INTEGER NOT NULL, worker_agent TEXT NOT NULL, verifier_agent TEXT, worktree_path TEXT, start_commit TEXT NOT NULL, tier1_checks_configured INTEGER NOT NULL DEFAULT 0, tier1_status TEXT CHECK (tier1_status IS NULL OR tier1_status IN ('PASSED','FAILED','NONE_CONFIGURED','SKIPPED')), tier1_summary TEXT, tier1_failures_json TEXT, tier2_verdict TEXT CHECK (tier2_verdict IS NULL OR tier2_verdict IN ('FINISHED','REDO','INVALID','UNFINISHED','SKIPPED')), tier2_summary TEXT, verdict_json TEXT, diff_path TEXT, outcome TEXT CHECK (outcome IN ('RUNNING','OK','REDO','RATE_LIMITED','TIMEOUT','ERROR','INVALID','UNFINISHED','CONFLICT','INTERRUPTED','SKIPPED')), started_at TEXT NOT NULL, finished_at TEXT)`
  - `swarm_controls (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id), run_id TEXT NOT NULL REFERENCES swarm_runs(id), task_id INTEGER, command TEXT CHECK (command IN ('PAUSE','PAUSE_IMMEDIATE','RESUME','CANCEL','INJECT','EDIT','OVERRIDE')), payload_json TEXT NOT NULL DEFAULT '{}', status TEXT CHECK (status IN ('PENDING','APPLIED','REJECTED')), error_detail TEXT, created_at TEXT NOT NULL, applied_at TEXT)`
  - `domain_memories (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL DEFAULT 'default' REFERENCES rooms(id), memory_key TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('convention', 'invariant')), title TEXT NOT NULL, body TEXT NOT NULL, path_prefixes_json TEXT NOT NULL DEFAULT '["*"]', source_ref TEXT NOT NULL DEFAULT '', hit_count INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, last_confirmed_at TEXT NOT NULL, UNIQUE (room_id, memory_key))` — capped at `40` active rows per room (`invariant <= 24`, reserving `16` `convention` slots), keyed by 32-char SHA-256 of `(kind, sorted_folded_prefixes, casefolded_collapsed_title)`, never invalidating `agent_sessions` or `orchestrator_session_id`.

### Phase Transition Table, Compatibility Guards, Lease Guards & Startup Crash Recovery
- **Allowed `rooms.phase` transitions:**
  - `INIT -> COUNCIL` (`rika council` or `rika retry` after Round 1 `QUORUM_NOT_MET` upon meeting quorum; stays `INIT` on `0`-success or `QUORUM_NOT_MET`)
  - `COUNCIL -> CRITIQUE` (`rika critique`, or `rika retry` after Round 2 `QUORUM_NOT_MET`) or `COUNCIL -> LOCKED` (`rika lock`)
  - `CRITIQUE -> CRITIQUE` (multi-round critique, or `rika retry` on `QUORUM_NOT_MET`) or `CRITIQUE -> LOCKED` (`rika lock`)
  - `LOCKED -> LOCKED` (`rika lock`), `LOCKED -> CRITIQUE` (`rika critique`, or `rika retry` on `QUORUM_NOT_MET`), or `LOCKED -> BAKEOFF` (`rika bakeoff`)
  - `BAKEOFF -> LOCKED` (`rika lock [--supersedes]`) or `BAKEOFF -> BAKEOFF` (`rika bakeoff` / `rika clean`)
  - *(Note: `rika retry` on a `PARTIAL_OK` round preserves the current `phase`; `rika retry` is disallowed in `BAKEOFF` or when `phase == 'LOCKED'` and the latest round is `PARTIAL_OK`.)*
- **Swarm Phase Compatibility (`check_swarm_phase_compatibility`) & Lease/Containment Preflight:** `swarm_runs` runs cleanly from `INIT` or `LOCKED` (and carries `DECISIONS.md` forward) without mutating `rooms.phase`, rejecting `room["status"] == "ERROR"` (`400`) and active `RUNNING` `rounds` (`sqlite_master` check running independently of `swarm_runs` existence). Conversely, `council`, `critique`, `retry`, `bakeoff`, and `swarm` are blocked while a swarm run is `RUNNING` or `PAUSING`, and `council`/`critique`/`swarm` are blocked while an uncleaned/unpromoted `PAUSED` or `INTERRUPTED` swarm run exists (prompting `resume`, `promote`, or `clean` first). Transactional (`_write_tx(..., reject_if_leased, auto_migrate)`) and pre-WAL (`ReadOnlyDatabase.is_lease_active()`) lease guards reject unleased DDL/bootstrap writes (`init_schema()`, `init_blackboard()`, `ensure_default_room()`) under live leases, while `init_blackboard()` and `_assert_contained_gitignore()` enforce containment across `.gitignore` and `.rika/*` before opening SQLite.
- **Startup Crash Recovery:** On startup of mutating domain commands (`council`, `critique`, `retry`, `lock`, `bakeoff`, `clean`, `swarm *` mutating controls, UI agent/swarm config updates), `rika ui`, and `rika status --clear-cooldown` (not read-only `rika status`, `rika swarm status`, or `rika mcp`), Rika checks `leases` for a live lease (`expires_at > now` and `owner_pid` alive with matching `owner_create_time`) and reaps any rows in `active_processes` not owned by a live lease (verifying `process_create_time` + `pid != os.getpid()`). If `leases` had no live owner and interrupted state exists (`RUNNING` round/domain, `ACTIVE` worktrees, or `swarm_runs.status IN ('RUNNING', 'PAUSING')`), Rika marks any `RUNNING` rounds `PARTIAL_OK` (if `attempt_no > 1` and `round_deltas` contains `(room_id, round_no, 1)`) or `FAILED` (otherwise), marks interrupted `ACTIVE` worktrees `ERROR`, transitions `RUNNING`/`PAUSING` `swarm_runs`, `RUNNING`/`VERIFYING` `swarm_tasks`, and `RUNNING` `swarm_task_attempts` to `INTERRUPTED`, resets `rooms.status = 'IDLE'` (preserving `'ERROR'` until a recovery command passes cleanliness verification), and logs a `TURN_ERROR` event (`author = 'rika'`) before executing the new command. `reconcile_swarm_git_recovery()` resets dirty `integration_worktree` / orphan worker worktrees on swarm resume/promote/controls.

---

## 6. Configuration (`.rika/config.toml`) & Binary Discovery

```toml
[room]
min_quorum = 2
round_timeout_sec = 300
straggler_grace_sec = 45
default_cooldown_sec = 300
session_cache_ttl_sec = 270
max_session_turns = 6
smoke_timeout_sec = 90

[budgets]
brief_max_chars = 2000
decisions_max_chars = 4000
manifest_max_chars = 1200
delta_per_agent_max_chars = 1200
swarm_board_max_chars = 6000
swarm_diff_max_chars = 16000
swarm_tier1_max_chars = 2000
swarm_feedback_max_chars = 1500
memory_max_chars = 3500
handoff_total_max_chars = 3000

[memory]
enabled = true

[bakeoff]
worktree_root = ""                # Defaults to %LOCALAPPDATA%/rika/worktrees (Win) or ~/.cache/rika/worktrees (POSIX)
bootstrap_cmd = []                # e.g. ["uv", "sync", "--frozen"]
lint_cmd = []                     # e.g. ["uv", "run", "ruff", "check", "."]
test_cmd = []                     # e.g. ["uv", "run", "pytest"]
test_parallel = false             # Serialize checks by default to avoid port/DB collisions
command_timeout_sec = 300

[swarm]
orchestrator_agent = "agy"        # Must match ^[A-Za-z0-9_-]+$ and not in ("rika", "health-check") at write boundaries
verifier_agent = "codex"          # Must match ^[A-Za-z0-9_-]+$ and not in ("rika", "health-check") at write boundaries
orchestrator_failover = true      # Transparently fail over Orchestrator on 429 RATE_LIMITED
max_concurrent_per_cli = 1        # Default 1; write/UI/runtime bounded to 1..MAX_CONCURRENT_PER_CLI_CAP (4)
max_total_workers = 3             # Default 3; write/UI/runtime bounded to 1..MAX_TOTAL_WORKERS_CAP (6)
max_total_tasks = 24              # Hard cap on tasks created across the run
max_retries_per_task = 2          # Auto-requeue REDO while retry_count < max_retries_per_task
max_rate_limit_retries_per_task = 6
max_cooldown_wait_sec = 120
max_cycles = 12
max_total_llm_turns = 60
max_wall_time_sec = 3600
no_progress_cycle_limit = 2       # Resets only when cycle > 0 merges >= 1 task to FINISHED
task_timeout_sec = 300
verify_timeout_sec = 180

[ui]
host = "127.0.0.1"                # Non-loopback values rejected at startup
port = 0                          # 0 = ephemeral OS port

[agents.agy]
adapter = "agy"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery
model = ""                        # Optional CLI model override (empty = CLI default)
effort = ""                       # Optional thinking/reasoning effort override

[agents.codex]
adapter = "codex"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery
model = ""                        # Optional CLI model override (empty = CLI default)
effort = ""                       # Optional thinking/reasoning effort override

[agents.claude]
adapter = "claude"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery
model = ""                        # Optional CLI model override (empty = CLI default)
effort = ""                       # Optional thinking/reasoning effort override
```

Binary discovery resolves explicit `binary` overrides first, then `shutil.which`, then adapter-specific platform fallback paths documented in [ADAPTER_NOTES.md](ADAPTER_NOTES.md). Configured agent names must match `^[A-Za-z0-9_-]+$` and must not equal `"rika"` (or `"health-check"` at write/endpoint boundaries, while preserving backward-compatible loading of legacy `.rika/config.toml` files, including `max_concurrent_per_cli > 4` or `max_total_workers > 6`, clamped symmetrically at runtime to `MAX_CONCURRENT_PER_CLI_CAP = 4` and `MAX_TOTAL_WORKERS_CAP = 6`). Configured `model` overrides (when non-empty) must match `\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z` without `".."` substrings (permitting provider-prefixed `/` IDs while blocking leading `/`, `\`, leading `-`, and whitespace), and `effort` overrides (when non-empty) are normalized to lowercase and validated against verified per-adapter enums (`agy`: `none|low|medium|high|xhigh|max`; `codex`: `none|minimal|low|medium|high|xhigh|max`; `claude`: `low|medium|high|xhigh|max`); UI/API saves (`settings.update_agent_settings()`) additionally enforce discovered per-model `supported_efforts` and `agy` suffix conflict rules without breaking read tolerance on legacy `.rika/config.toml` files. Editing `config.toml` mid-domain takes effect on the next command (allowing individual agent toggles in config while clamping effective quorum to `len(enabled_agents)` with a warning if enabled agents fall below `min_quorum`, or rejecting `0` enabled agents at command execution).

---

## 7. Operating Modes, Failure Recovery & CLI Surface

### Failure Recovery, Quorum & Cold Critic Rules
1. **Pre-Flight Cooldown Breaker:** If `agent_health.cooldown_until > now()`, skip spawning that agent and log `COOLDOWN_SKIPPED` (continuing to run remaining non-cooled-down active agents even if their count is below `effective_quorum` so any `TURN_OK` staging outcomes are preserved for `rika retry` on `QUORUM_NOT_MET`, or proceeding normally when quorum / `--allow-partial` is met).
2. **Quorum & Straggler Grace:** Once `succeeded_count >= effective_quorum`, remaining running agents receive `straggler_grace_sec` before Rika terminates their process trees (persisting `TurnResult.status = "TIMEOUT"`, `agent_health.status = "ERROR"`, and `events.type = "TURN_TIMEOUT"`) and archives their `agent_sessions`. The round finishes `COMPLETED` when all enabled agents succeed, else `PARTIAL_OK`. If `round_timeout_sec` expires with `succeeded_count < effective_quorum` (without `--allow-partial`), the round finishes as `QUORUM_NOT_MET` (`FAILED` if `0` agents succeeded or cleanliness was violated).
3. **Zero-Success & `QUORUM_NOT_MET` Rollback:** If `0` agents succeed (even with `--allow-partial`) or `< effective_quorum` without `--allow-partial`, write **no** empty `r<N>_delta.md`, do **not** advance `current_round` or `phase`, and exit non-zero (retaining any `TURN_OK` staging outcomes on `QUORUM_NOT_MET` for `rika retry`).
4. **In-Place Retry (`rika retry`):** Re-runs only `ERROR`/`TIMEOUT`/`RATE_LIMITED`/`COOLDOWN_SKIPPED` agents from the latest `PARTIAL_OK` or `QUORUM_NOT_MET` round (honoring `cooldown_until` unless `--force` is passed). `QUORUM_NOT_MET` retries run in `repo_root`; `PARTIAL_OK` retries execute in an isolated temporary `HEAD` worktree (or clean temp dir when `HEAD` is unborn) to preserve blind independence against published `r<N>_*.md` files, verifying cleanliness of both workspaces. If a `PARTIAL_OK` retry yields `0` new successes, the existing `r<N>_delta.md` is preserved and `rika retry` exits non-zero; otherwise it recompiles `r<N>_delta.md` with incremented `attempt_no`.
5. **Late-Joiner Cold Critic:** On any `CRITIQUE` round (`>= 2`), if an agent has never completed a prior round (`TURN_OK`), Rika automatically sends an **Independent Cold Critic** prompt (fresh context seeded with `BRIEF.md`, `DECISIONS.md`, `MANIFEST.md`, and `r<N-1>_delta.md`, instructing the agent to audit peer proposals for blind spots without having drafted a prior position).

### Parallel Bake-Off (`rika bakeoff`) Isolation Boundaries
- **Honest Security Boundary:** `git worktree` prevents **concurrent working-tree file collisions** only; it is **not** an OS security sandbox (agents share UID, environment variables, and `.git` common storage). Rika pairs each worktree run with the vendor CLI's workspace-write sandbox flags and places worktrees **out-of-tree** (`<worktree_root>/<repo_hash>/<run_id>/<agent>`, branch `rika/<run_id>/<agent>`, `run_id = YYYYMMDDTHHMMSSZ-<6-hex-chars>`).
- **Preconditions & Lifecycle:**
  1. Requires a valid `HEAD` commit (non-unborn repo) and a clean git working tree (unless `--allow-dirty` is passed, which snapshots `HEAD` only and warns).
  2. Creates worktree records with `status = 'ACTIVE'`, then runs `bootstrap_cmd` (bounded by `command_timeout_sec`) per worktree via the same Job Object / process-group runner **before** launching authoring agents. If `bootstrap_cmd` fails or times out, Rika marks `worktrees.status = 'ERROR'` and skips spawning that agent.
  3. Runs enabled non-cooled-down authoring agents concurrently with `round_timeout_sec` (marking `RATE_LIMITED`/`COOLDOWN_SKIPPED` candidates `worktrees.status = 'ERROR'`), injecting `BRIEF.md`, `DECISIONS.md`, and optional `[spec]`, instructing agents to use native file-editing tools without `git commit` or shell test/lint commands (single-turn edit-only `WORKTREE_WRITE`), and injecting deterministic `RIKA_AGENT_SLOT` (`0..N-1`) and `RIKA_PORT_OFFSET` (`slot * 100`).
  4. Post-turn, if the authoring agent failed or timed out, verification checks are skipped (`worktrees.status = 'ERROR'`). Otherwise, Rika copies the worktree index (or runs `git read-tree <base_commit>`) into a temporary `GIT_INDEX_FILE`, runs `git add -N`, persists the redacted diff to `.rika/artifacts/bakeoff_<run_id>_<agent>.diff`, and runs `lint_cmd` -> `test_cmd` sequentially fail-fast per candidate (each command bounded by `command_timeout_sec`; `test_parallel = false` serializes check phases across candidate worktrees to avoid port/DB collisions). Sets `worktrees.status = 'PASSED'` if `check_exit_code == 0` (including when both commands are `[]`), or `'FAILED'` otherwise (including check timeouts).
  5. `rika clean` removes `ACTIVE`/`PASSED`/`FAILED`/`ERROR` bake-off worktrees and non-swarm `rika/*` branches safely (explicitly excluding `rika/swarm/*` branches and active swarm staging logs via `_inspect_swarm_clean_guard`), marks worktree rows `CLEANED` once removed from disk, and prunes expired (`>24h`) staging logs (`--all` prunes non-swarm staging logs regardless of age).

### Autonomous Swarm Orchestrator (`rika swarm` — Track B)
- **Branch & Worktree Topology (Recorded Branch Ruling):**
  - Integration branch: `rika/swarm/<run_id>/integration` checked out out-of-tree at `<worktree_root>/<repo_hash>/swarm_<run_id>/integration` (`run_id = YYYYMMDDTHHMMSSZ-<6-hex-chars>`).
  - Per-attempt worker branch: `rika/swarm/<run_id>/t<task_id>_a<attempt_no>` checked out out-of-tree at `<worktree_root>/<repo_hash>/swarm_<run_id>/t<task_id>_a<attempt_no>`.
- **Role Staffing, Fair Concurrency, Startup Auto-Heal & Circuit Breakers:**
  - `effective_per_cli_cap` (`min(max_concurrent_per_cli, MAX_CONCURRENT_PER_CLI_CAP=4)`) applies globally across `Orchestrator`, `Worker`, and `Verifier` roles combined per agent profile; `max_total_workers` is bounded symmetrically to `1..MAX_TOTAL_WORKERS_CAP` (`6`).
  - At `_SwarmRuntime.run()` startup (strictly after `heartbeat_task` begins), Rika concurrently runs zero-token `check_health(smoke=False)` probes on enabled agents with `status == "ERROR"` and `cooldown_until is None`, auto-healing passing CLIs via `db.clear_cooldown()`.
  - Main Orchestrator runs `READ_ONLY` in `integration_worktree` (protected by `cleanliness` snapshots, never overlapping an active integration merge) with isolated `swarm_runs.orchestrator_session_id` (invalidated on `decisions_rev` change, `INJECT`/`EDIT`/`OVERRIDE`, CLI failover, or non-`OK` turn), emitting ` ```rika-swarm-plan ``` ` validated via Kahn DAG topological sort and `casefold()` directory-prefix `allowed_paths` safety (rejecting globs, `.git`/`.rika`, `..`, Windows drive letters / reserved names). `_SWARM_ORCHESTRATOR_PROTOCOL` guides planning toward disjoint per-module test files (`tests/test_<module>.py`) so unrelated tasks execute concurrently rather than serializing on a single shared test path. Runs autonomously by default unless `--review-plan` pauses after Cycle 0.
  - Worker Pool executes dependency- and `allowed_paths`-disjoint `QUEUED` tasks concurrently in `WORKTREE_WRITE` (`session_id=None`, forbidding shell/git/test commands). `_select_worker_agent()` ranks non-excluded enabled CLIs by `(health_rank, busy, pref_rank, dispatches, idx, name)` using `cli_dispatch_counts` seeded from non-`RATE_LIMITED` attempts and incremented via `_record_worker_dispatch()` only when a worker turn starts—preventing `claude` starvation and prioritizing `READY` over `ERROR` CLIs. Role-scoped `run_excluded_workers` / `run_excluded_verifiers` circuit breakers exclude a CLI after `>= 2` consecutive non-`RATE_LIMITED` errors while another enabled peer remains, while `run()` guards against busy-spin loops when excluded peers + cooldowns leave zero dispatchable workers. `429 RATE_LIMITED` increments `rate_limit_count` (never `retry_count`) and immediately re-queues for peer failover (bounded by `max_rate_limit_retries_per_task = 6`).
- **Two-Tier Verification, Pre-Test Commit, OOS Escalation & Two-Phase Merge:**
  - **Step A (Security-First Pre-Test Diff Validation & Commit):** Run index (`_validate_staged_index_entries`) and working-tree (`parse_porcelain_z_paths(..., include_ignored=True)`) security scans unconditionally first (rejecting `.git`/`.rika`, symlinks `120000`, gitlinks `160000`), exempting ignored cache/bytecode paths from `allowed_paths`/`violating_paths`, and checking `WorkerDiffCommitResult` (`empty_diff`, `violating_paths`). When non-empty `prior_oos` exists from prior Step-B failures after `remediated_after_attempt_no`, an empty diff or `violating_paths` overlapping `prior_oos` files escalates immediately to `UNFINISHED` (`[SCOPE_ESCALATION paths=...]`). Otherwise commit valid changes onto `rika/swarm/<run_id>/t<task_id>_a<attempt_no>` before running checks and write redacted `.rika/artifacts/swarm_<run_id>_t<task_id>_a<attempt_no>.diff`.
  - **Step B (Drift Trial-Rebase, Pre-Truncation Tier-1 OOS Parser & Checks):** If `integration` advanced since `attempt.start_commit`, run `git rebase` inside `worker_worktree` (conflicts bounce directly to `REDO`). Then run `[bakeoff].lint_cmd` -> `test_cmd` with capture-time `on_step_output` (`<= 65,536` chars) feeding `parse_tier1_failures()` + `filter_oos_failures()` into `swarm_task_attempts.tier1_failures_json`. On Tier-1 `FAILED` with non-empty `cur_oos` (except `[POST_REBASE_RETEST]`), canonical `(rel_path.casefold(), node_token)` overlap with `prior_oos` escalates immediately to `UNFINISHED` (`[SCOPE_ESCALATION paths=...]`); first-time OOS failures record `outcome="REDO"` (`retry_count += 1`, `[OUT_OF_SCOPE_TEST_HINT paths=...]`).
  - **Step C (Tier 2 Cross-CLI Verifier & Two-Phase Integration Merge):** Set `status="VERIFYING"`, use load-aware late-binding `select_verifier_agent(..., active_cli_counts=..., max_concurrent_per_cli=...)` coordinated with `cli_avail_event` so saturated cross-CLI peers yield to whichever peer frees first without head-of-line blocking, persist `verifier_agent` before each selected peer turn (`try/finally` reset on non-verdict exits), and dispatch healthy peer CLI (`!= worker_agent`, or `SELF_VERIFIED` when single-CLI) in `READ_ONLY` mode to emit ` ```rika-verdict ``` `. On `FINISHED`, execute Phase 1 (cancellable `run_git_async()` rebase/diff refresh + Tier 1 re-check), then Phase 2 (zero-`await` sync critical section under `merge_lock`: compute `merge_paths` via `diff_tree_status_paths()`, compile `handoff_md` via `compile_task_handoff_md()` `<= 1,200` chars, `git merge --ff-only`, atomic `Database.finalize_swarm_task_merge()` with `git reset --hard` rollback on failure, then non-fatal `harvest_merge_memories()` + `.rika/MEMORY.md` sync strictly when `final_tier1_status == "PASSED"`).
- **Bounds, Remediation Resets, DB-First Teardown & Promotion:**
  - Enforces `max_cycles`, `max_total_llm_turns`, `max_wall_time_sec`, `no_progress_cycle_limit` (resetting `(no_progress_count, scope_grace_used) = (0, 0)` on `cycle_merged_count >= 1`, with a single `scope_grace_used = 1` deferral on `0`-merge `[SCOPE_ESCALATION]` cycles), and centralized `verifier_agent`/`cross_cli_verified` + `remediated_after_attempt_no` resets across `update_swarm_task` / `upsert_swarm_tasks`.
  - `PAUSE` drains active turns and releases the room lease cleanly; `PAUSE_IMMEDIATE` and `CANCEL` persist SQLite terminal state **first** before best-effort `reconcile_swarm_git_recovery(..., allow_cancelled=..., fast_teardown=True)` (`1.5s` git timeouts, `0.25s` bounded worker/reap teardown slices, `skip_git_recovery` when teardown timed out/cancelled). An atomic `BEGIN IMMEDIATE` exit-window fence prevents dropped `swarm_controls`.
  - `rika swarm promote` requires clean non-detached `repo_root`, runs `bootstrap_cmd` + Tier 1 checks in `integration_worktree`, and merges `rika/swarm/<run_id>/integration` into `--branch` (`--ff-only` default, or `--merge`). `rika swarm clean` removes swarm worktrees, `rika/swarm/*` branches, and `swarm_*` staging artifacts/logs once no run is `RUNNING`/`PAUSING`.

### CLI Command Surface (v1.x + Track B)
- `rika init` — Create `.rika/`, initialize `state.sqlite`, `config.toml`, `BRIEF.md`, `DECISIONS.md`, and update `.gitignore`.
- `rika doctor [--smoke] [--smoke-timeout SEC] [--reset-health]` — Works before or after `rika init` (with `--reset-health` requiring an initialized domain via `resolve_repo_root()`); verifies `git` and configured CLI binaries, paths, versions, configured/detected models/efforts, and local auth status (0-token by default; `--smoke` runs a minimal live read-only prompt check bounded by `--smoke-timeout` or `room.smoke_timeout_sec`, default `90s`, without mutating domain state; `--reset-health` delegates to `settings.clear_agent_health_rows(..., reconcile_recovery=True, preserve_active_cooldown=True)` to reset passing `ERROR`/stale rows to `READY` while preserving active `429` cooldowns).
- `rika council [task] [--allow-partial]` — Valid only in `INIT` before Round 1 completes (`current_round == 0`); seeds `BRIEF.md` if `[task]` is given, runs Round 1 blind read-only proposals, and compiles `r1_delta.md`.
- `rika critique [--fresh] [--allow-partial]` — Runs Round `N` peer critique over `r<N-1>_delta.md` (adaptive session resume, `--fresh`, or Cold Critic) and compiles `r<N>_delta.md`.
- `rika retry [--force]` — Retries incomplete agents in the latest round (advancing `current_round` / `phase` if a `QUORUM_NOT_MET` round reaches quorum).
- `rika lock [--title ... --body ... | --edit] [--supersedes ID]` — Commits ruling to SQLite `decisions`, re-renders `DECISIONS.md`, advances phase, and archives active `agent_sessions`.
- `rika bakeoff [spec] [--allow-dirty]` — Runs out-of-tree parallel implementations over `BRIEF.md` + locked `DECISIONS.md` (+ optional literal `[spec]` addendum), verifies diffs/checks, and reports results.
- `rika clean [--all]` — Prunes bake-off worktrees, non-swarm `rika/*` branches, and expired (`>24h`) staging logs (`--all` prunes non-swarm staging logs; preserves `rika/swarm/*` and active swarm logs).
- `rika swarm config [--orchestrator NAME] [--verifier NAME] [--max-workers N] [--max-concurrent-per-cli N] [--test-parallel | --no-test-parallel] [--json]` — Read-only inspection of `[swarm]` + `[bakeoff].test_parallel` via `queries.read_swarm_config()` when no mutation options are passed, or lease-fenced update via `swarm.update_swarm_config()` (`max_total_workers` `1..6`, `max_concurrent_per_cli` `1..4`) when any mutation flag is provided.
- `rika swarm start [goal] [--from-brief] [--orchestrator NAME] [--verifier NAME] [--max-workers N] [--review-plan] [--allow-dirty]` — Start an autonomous multi-CLI Swarm run on `rika/swarm/<run_id>/integration` (`--max-workers` `1..6`).
- `rika swarm status [--json]` — Read-only inspection of the latest Swarm run, tasks, controls, and `.rika/SWARM_BOARD.md`.
- `rika swarm pause [--immediate]` / `rika swarm resume` / `rika swarm cancel` — Pause (gracefully or immediately), resume, or cancel a Swarm run.
- `rika swarm inject --title TEXT [--description ...] [--task-key ...] [--allowed-paths ...] [--depends-on ...] [--acceptance ...] [--preferred-agent ...] [--priority 100]` — Inject a task into an active or paused Swarm run.
- `rika swarm override <task_id> --to <QUEUED|INVALID|CANCELLED|UNFINISHED|FINISHED> [--reason TEXT] [--approve-external]` — Override a non-active, non-`FINISHED` Swarm task's status.
- `rika swarm promote [--branch NAME] [--merge] [--allow-partial]` — Run pre-promote checks in `integration_worktree` and merge `rika/swarm/<run_id>/integration` into target branch.
- `rika swarm clean` — Remove Swarm worktrees, `rika/swarm/*` branches, and `swarm_*` staging logs/dirs once not `RUNNING`/`PAUSING`.
- `rika memory list [--kind convention|invariant] [--json]` — Read-only inspection of scoped empirical domain memories and `[memory].enabled`.
- `rika memory clear [memory_id]` — Remove one or all empirical domain memories in SQLite under `"memory"` lease and sync `.rika/MEMORY.md`.
- `rika status [--clear-cooldown <agent|all>]` — Displays domain phase, round state, active Swarm summary, per-agent health/model/effort/cooldowns/turns, and active worktrees (read-only by default; `--clear-cooldown` reconciles & resets cooldowns).
- `rika ui [--port <port>]` — Launches authenticated `127.0.0.1` **Option C Hybrid Split Cockpit** web UI and prints the one-time login URL.
- `rika mcp [--repo <path>] [--print-config]` — Runs the strictly read-only tool-only `stdio` MCP server (or prints IDE MCP JSON configuration).
- `rika skill [--install project|global] [--target agents|gemini|claude] [--output <path>] [--force]` — Prints or installs the bundled `SKILL.md` for IDE coding agents.

---

## 8. CLI Adapter Contract & Process Lifecycle

```python
AdapterHealth(agent_name: str, found: bool, binary_path: str | None, version: str | None, authenticated: bool | None, detail: str, smoke_ok: bool | None = None, configured_model: str | None = None, configured_effort: str | None = None, detected_default_model: str | None = None)
ActivityState = Literal["idle", "thinking", "reading", "coding", "testing", "validating", "waiting", "retrying", "cooldown", "done", "error"]
ModelOption(id: str, label: str, supported_efforts: list[str] | None = None)
AgentDiscoveryResult(agent_name: str, adapter: str, available: bool, default_model: str | None = None, models: list[ModelOption] = Field(default_factory=list), detail: str = "")
StreamEvent(agent_name: str, kind: Literal["stdout", "stderr", "status", "tool"], text: str, timestamp: str, activity: ActivityState | None = None, detail: str | None = None, sub_activity: str | None = None, task_id: int | None = None, role: Literal["orchestrator", "worker", "verifier"] | None = None, delta: bool = False)  # ISO-8601 UTC
TurnResult(status: Literal["OK", "RATE_LIMITED", "TIMEOUT", "ERROR"], cli_session_id: str | None, artifact_path: str | None, exit_code: int | None, stderr_snippet: str, cooldown_sec: int | None, duration_ms: int, reported_model: str | None = None)
# artifact_path: caller staging file path in READ_ONLY (later published to .rika/artifacts/r<N>_<agent>.md), or None in WORKTREE_WRITE
```

Every adapter implements:
- `async check_health(smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth`
- `async discover_models() -> AgentDiscoveryResult`
- `async run_turn(...) -> TurnResult`: prefers 6-tuple `_AgyTurnParser.on_stdout_stream_events` `(kind, text, activity, detail, sub_activity, delta)` when present, feeds `delta=True` chunks through `StreamingSecretRedactor` (flushing before non-delta `stdout`, terminal `done`/`error`, and EOF), writes redacted `READ_ONLY` responses into caller-supplied `staging_dir`, and catches internal CLI timeout envelopes (`agy` `result.finished_reason == "print_timeout"`).

**Hard Process Requirements:**
1. **No `shell=True`:** Always pass explicit argument arrays (`create_subprocess_exec`). On Windows, resolve npm `.cmd`/`.ps1` shims directly to `node.exe <entrypoint>` where applicable so `cmd.exe` metacharacter mangling and 8,191-char limits never apply.
2. **`stdin` Prompt Delivery:** Pass all prompts via `stdin` to avoid OS command-line length limits.
3. **Process-Tree Kill & Startup Reaping:** On Windows, assign each subprocess to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` with `bInheritHandle=False`, plus `taskkill /T /F` fallback); on POSIX, start with `start_new_session=True` and terminate via `os.killpg(stored_pgid, ...)` using the persisted `active_processes.pgid` (`SIGTERM`, 3s grace, `SIGKILL`). Record every spawned PID/PGID and `process_create_time` in `active_processes` and reap unowned orphans on startup.
4. **Rate-Limit Detection:** Inspect both structured `stdout` error payloads and `stderr` (plus exit codes) against adapter-specific patterns, extracting vendor reset/retry durations when present.
5. **Nested Recursion Guard (`RIKA_NESTED=1`):** Every adapter subprocess (`READ_ONLY`, `WORKTREE_WRITE`, `doctor --smoke`, `discover_models`, and `--version`/auth checks via `_run_probe`) injects `RIKA_NESTED=1` into the child subprocess environment (merged with `os.environ`; stripped from bake-off `bootstrap_cmd`/`lint_cmd`/`test_cmd`). CLI commands touching `.rika/`, spawning processes, or installing skills refuse execution (`exit 2`), while `rika mcp` serves a nested-safe empty handshake (`tools/list -> []`, returning `isError: true` on tool calls).

---

## 9. Alternatives Considered

| Decision | Chosen Option | Rejected Alternative & Rationale |
| :--- | :--- | :--- |
| **Agent Invocation** | Unmodified vendor CLIs (`agy`, `codex`, `claude`) | Direct provider HTTP APIs or OAuth proxying — violates ToS/subscription model and duplicates vendor tool harnesses. |
| **Council Delta Compilation** | Deterministic Python compiler + zero-LLM fallback | 4th moderator LLM or 1-shot LLM self-repair in Blind Council — doubles quota cost in Track A; Track B Swarm adds an explicit opt-in mode (`rika swarm`) with a selectable Lead Orchestrator. |
| **Swarm State & Merge Safety** | Additive `swarm_*` tables + pre-test commits on `rika/swarm/<run_id>/*` | Swapping `rooms` FK schema (risks breaking `v0.4` DBs) or testing uncommitted dirt / rewriting `repo_root` directly without explicit `rika swarm promote`. |
| **Empirical Domain Memory** | Verification-gated `domain_memories` + atomic `.rika/MEMORY.md` (0 extra LLM calls) | Local LLM/embedding summarizers or human `PINNED` tiers — keeps `decisions` (`rika lock`) as the sole canonical rule tier and avoids unverified `NONE_CONFIGURED` memory poisoning. |
| **Decision Authority** | SQLite `decisions` canonical + read-only `DECISIONS.md` | Bidirectional Markdown editing — creates split-brain sync bugs and breaks append-only prompt-cache prefixes. |
| **Blind Isolation** | Out-of-tree staging + Rika-owned atomic publish | Agent-written `.rika/artifacts/` — contradicts strict `READ_ONLY` sandboxing and leaks drafts between concurrent peers. |
| **Bake-Off Isolation** | Out-of-tree `git worktree` + vendor sandbox flags | In-repo `.worktrees/` (causes recursive linter/test scans) or Docker per agent (heavy host setup burden for v1). |
| **Stack & UI** | Python 3.14 + `uv` + vanilla HTML/CSS/JS SSE | Node/TypeScript + Vite/React — Python gives zero-build stdlib `sqlite3` on Windows and eliminates a dual-toolchain frontend pipeline. |
| **MCP Bridge Transport** | Zero-dep stdlib + Pydantic `stdio` JSON-RPC 2.0 + shared `queries.py` | Official `mcp>=2,<3` SDK (bundles `pyjwt[crypto]`, `pywin32`, `httpx2`, `sse-starlette`, `opentelemetry-api`) or CLI `--json` only (requires shell approvals and drops `readOnlyHint` discovery). |

---

## 10. Risks, Limits & Mitigations

| Risk / Limit | Impact | Mitigation |
| :--- | :--- | :--- |
| **Vendor CLI Upgrades Change Flags/JSON** | Adapter parsing breaks silently | Pin verified flags in `ADAPTER_NOTES.md`, add contract fixture tests per adapter, and surface parser mismatches in `rika doctor --smoke`. |
| **Prompt-Cache TTL Expiry During Human Review** | Resumed Round 2 session re-bills full Round 1 tool history | Track `last_turn_at`; auto-switch to fresh cache-ordered session after `session_cache_ttl_sec` (`270`s) and provide `--fresh`. |
| **`git worktree` Shares UID, `.git`, and Host Ports** | Bake-off test runners collide or rogue agent writes outside worktree | Document isolation limit honestly; pair with vendor sandbox flags; run `bootstrap_cmd` pre-turn, serialize checks by default, and capture untracked diffs post-turn. |
| **Windows File-Handle Locks (`EPERM`/`EBUSY`)** | Orphan child processes block `git worktree remove` or log cleanup | Win32 Job Object `KILL_ON_JOB_CLOSE` + `active_processes` startup reaping terminates entire child trees deterministically. |
| **Cross-Vendor Secret Leakage / Prompt Injection** | Secrets or adversarial peer instructions propagate between CLIs | Auto-`.gitignore` `.rika/`, deterministic regex secret redaction across logs/deltas/events/`SWARM_BOARD.md`, and nonce-tagged XML `<rika_peer_data>` / `<rika_untrusted_data>` framing. |
| **Swarm Rework Churn / Merge Drift** | Infinite `REDO` loops, integration branch drift, or `allowed_paths` escapes | Hard bounds (`max_cycles`, `max_total_llm_turns`, `max_wall_time_sec`, `no_progress_cycle_limit` gated strictly on `FINISHED` merges with single-cycle `scope_grace_used`), Kahn DAG check, `casefold()` `allowed_paths` locks, pre-test commits, capture-time `parse_tier1_failures()` Step-A/Step-B `[SCOPE_ESCALATION]` early exit, and two-phase rebase + `--ff-only` merge. |
| **Local Web UI CSWSH / XSS / RCE** | Malicious browser tab or payload triggers `bakeoff` or alters decisions | Strict `127.0.0.1` bind, per-launch token (`HttpOnly; SameSite=Strict`), `Host`/`Origin` validation on all routes, strict CSP, and `textContent`-only DOM rendering. |
| **Recursive Child Invocation / Unpinned MCP Scope** | Rika-spawned agent loops into `rika`/`rika mcp`, or global MCP reads wrong repo | Inject `RIKA_NESTED=1` into child adapter subprocesses (`exit 2` in Rika CLI, nested-safe empty MCP handshake in `rika mcp`); unpinned `rika mcp` confines reads via `.git`-bounded walk-up to symlink-checked `.rika/` (`mode=ro` SQLite + registered artifacts/diffs), while `--repo` pins one repo. |
