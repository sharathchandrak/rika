# 2026-12-17 — Wave 8 (`v0.6.0`) Spec-vs-Code Drift Report

**Audit Scope:** `main` (`d8b211f`) cross-checked against:
1. `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.6)
2. `docs/superpowers/specs/2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md` (Audited v17)
3. Format Benchmark: `docs/designs/2026-12-16_WAVE7_DRIFT_REPORT.md`

## Executive Summary

- **🔴 Blockers:** 0
- **🟡 Majors:** 0
- **🔵 Minor / Nits:** 9 (4 Wave 8 documentation-shorthand nits + 5 carried-forward documentation-shorthand nits from prior waves)

All Wave 8 deliverables, schemas, security/lease invariants, empirical memory extraction/injection flows, swarm coordinator robustness hardenings, SSE causality fixes, Chibi Mecha Workshop Bots UI, and packaging metadata are implemented and aligned with Rev 1.6 of the architecture specification and Audited v17 of the Wave 8 design document, while preserving every Wave 1–7 public contract.

---

## 1. Confirmed Implementation-to-Documentation Alignment

### 1.1 Config & Budgets (`src/rika/config.py`)
- `BudgetConfig` includes `memory_max_chars: int = Field(default=3500, ge=1)` and `handoff_total_max_chars: int = Field(default=3000, ge=1)`.
- `MemoryConfig` sets `model_config = ConfigDict(extra="forbid")` with `enabled: bool = True`.
- `RikaConfig.memory` defaults to `MemoryConfig()`, and `write_default_config()` emits `[memory]` alongside `[budgets]` (`memory_max_chars = 3500`, `handoff_total_max_chars = 3000`).

### 1.2 Schema, Migrations, Lease Guards & Preserved SQLite Contracts (`src/rika/db.py`, `src/rika/queries.py`, `src/rika/mcp_server.py`)
- `domain_memories` DDL and `idx_domain_memories_room_confirmed` (`(room_id, last_confirmed_at DESC, id DESC)`) match the spec and are wired into both `_SCHEMA_STATEMENTS` and `_ensure_schema_migrations()`.
- Additive Wave 8 columns are present in base DDLs, idempotent `ALTER TABLE` migrations, allowlisted update maps, and row decoders:
  - `swarm_runs.scope_grace_used INTEGER NOT NULL DEFAULT 0`
  - `swarm_tasks.handoff_md TEXT`, `swarm_tasks.merged_base_commit TEXT`, `swarm_tasks.remediated_after_attempt_no INTEGER NOT NULL DEFAULT 0`
  - `swarm_task_attempts.tier1_failures_json TEXT`
- Preserved legacy schemas (`rooms`, `events`, `decisions`, `agent_sessions`, `swarm_controls`) remain unchanged. `ReadOnlyDatabase.is_lease_active()` short-circuits to `False` on missing or 0-byte `state.sqlite` files before opening SQLite, `_is_lease_active_conn()` returns `False` when `leases` is absent, and `list_domain_memories()` returns `[]` on `?mode=ro` v0.4/v0.5 databases lacking `domain_memories`.
- `Database._write_tx(lease_token=None, room_id="default", reject_if_leased=False, auto_migrate=True)` enforces lease-safe gating: `init_schema()` runs a pre-WAL `ReadOnlyDatabase.is_lease_active()` check and sets `auto_migrate=False, reject_if_leased=True`; `ensure_default_room()` passes `reject_if_leased=True`; `reconcile_startup_recovery()` aborts cleanly when leased.
- `Database.upsert_domain_memory()` validates `kind`, normalizes/sorts `path_prefixes`, sanitizes `title`/`body`, rejects empty or `[REDACTED]`-only payloads, computes `fingerprint = sha256(json([kind, sorted_folded_prefixes, collapsed_title]))[:32]`, increments `hit_count` on conflict, enforces eviction (`40` max active / `24` max invariant / `16` reserved `convention` slots, protecting `keep_id`), and never invalidates `agent_sessions` or `orchestrator_session_id`.
- `Database.clear_domain_memories()` supports single-row deletion (`KeyError` on missing `memory_id`) and full-room clear.
- `Database.finalize_swarm_task_merge()` atomically updates `swarm_task_attempts` (`outcome='OK'`, `tier2_verdict='FINISHED'`) and `swarm_tasks` (`status='FINISHED'`, `handoff_md`, `merged_base_commit`, `merged_commit`) inside a lease-fenced `BEGIN IMMEDIATE` transaction.
- Rule 1/Rule 2 resets are enforced via `_is_swarm_scope_widened()` inside `upsert_swarm_tasks()` and `update_swarm_task(..., remediate=...)`.

### 1.3 Blackboard, Preflight, Path & Untrusted Data Sanitization (`src/rika/blackboard.py`, `src/rika/compiler.py`, `src/rika/swarm_schemas.py`)
- `init_blackboard()` runs `_assert_contained_gitignore()` and full `.rika/*` (including `MEMORY.md`) containment preflight prior to the pre-WAL `ReadOnlyDatabase(db_path).is_lease_active()` check.
- `compiler.sanitize_untrusted_text()` applies `_neutralize_markdown_line()` and `_PARTIAL_UNTRUSTED_TAIL_RE` stripping partial/complete `<rika_untrusted_data` tags, with optional `max_chars` truncation.
- `swarm_schemas._normalize_single_rel_path()` rejects backslashes (`\`), drive colons (`:`), backticks (`` ` ``), `..` traversal, `.git`/`.rika` prefixes, and globs (`*?[]`).
- `StreamingSecretRedactor` buffers up to `_MAX_LINE_BUF = 65_536` bytes per line, preserves `_PEM_TAIL_KEEP = 80` bytes across chunks via `_find_split_pem_opener_index()` / `_redact_non_pem_segment()`, and strips secrets across chunk boundaries and on `flush()`.

### 1.4 Empirical Domain Memory, Prompts & Preserved Read Contracts (`src/rika/memory.py`, `src/rika/prompts.py`, `src/rika/cli.py`, `src/rika/orchestrator.py`, `src/rika/bakeoff.py`, `src/rika/queries.py`)
- Constants in `src/rika/memory.py` match the spec (`MAX_ACTIVE_MEMORIES = 40`, `MAX_INVARIANT_MEMORIES = 24`, `RESERVED_CONVENTION_SLOTS = 16`, `MAX_PROMPT_BULLETS = 12`, `MAX_TITLE_CHARS = 120`, `MAX_BODY_CHARS = 400`, `MAX_SOURCE_REF_CHARS = 80`, `MAX_UPSTREAM_HANDOFF_CHARS = 1200`, `MAX_MEMORY_MD_CHARS = 8000`).
- Channel A (`_harvest_channel_a`: deterministic pytest/unittest `conftest.py` fixture inventory anchored to enclosing test dirs or `"*"`) and Channel B (`_harvest_channel_b`: verified `"tier1_check"` invariant memory on `PASSED` transitions after failure) run via `harvest_merge_memories()` exclusively when `self.cfg.memory.enabled` and `final_tier1_status == "PASSED"` in `_atomic_merge_under_lock()`.
- `project_memory_md()` and `sync_memory_md()` maintain the read-only `.rika/MEMORY.md` atomic projection; `compile_task_handoff_md()` builds bounded per-task handoff summaries.
- `select_prompt_memories()` / `load_prompt_memory()` rank and cap injected memory bullets under `budget.memory_max_chars`.
- `prompts.py` places untrusted `<rika_untrusted_data role="repo_memory">` and `<rika_untrusted_data role="task_handoff">` blocks under `_UNTRUSTED_DATA_RULE`; `orchestrator.py` omits `repo_memory` (`""`) on native session resume (`decision.use_resume`) to preserve KV cache, `bakeoff.py` passes `repo_memory`, `build_swarm_orchestrator_prompt()` and `build_swarm_worker_prompt()` inject `repo_memory` (`worker` also receives `task_handoff`), and `build_swarm_verifier_prompt()` deliberately omits `repo_memory`.
- `cli.py` adds lazy-loaded `rika memory list [--json]` and `rika memory clear [--id N | --yes]` commands and routes `rika init` through `_run_cli_action` with `sqlite3.Error` / `QueryError` handled cleanly.
- `_read_consistent_ui_bundle()` captures `room_state` and `swarm_state` inside a single `ReadOnlyDatabase.snapshot()`. All existing external contracts remain unchanged (`collect_room_state()` 12 keys, `read_swarm_state()` 5 keys, `rika mcp` 5 read-only tools).

### 1.5 Swarm Coordinator Robustness (`src/rika/worktrees.py`, `src/rika/swarm.py`)
- `worktrees._git_argv()` injects `-c core.longpaths=true` on Windows (`os.name == "nt"`). Both `run_git()` and `run_git_async()` enforce explicit `timeout` envelopes (`run_git_async()` uses `run_subprocess` and calls `reap_process_tree` on `asyncio.CancelledError`); `remove_worktree_entry()` supports `_accepts_timeout_kwarg()`.
- `validate_and_commit_worker_diff()` validates security rules (symlinks, forbidden prefixes, traversal, size/binary limits) before OOS `allowed_paths` checks and empty-diff checks, returning `WorkerDiffCommitResult(empty_diff=..., violating_paths=...)`.
- Step A (`_run_task_pipeline`) enforces `[SCOPE_ESCALATION paths=...]` against `prior_oos_cf` (immediately failing back to `UNFINISHED` without overwriting `last_diff_path` on diff-less rejection); Step B captures `last_seen_int_head` under `merge_lock`, handles `[SCOPE_ESCALATION]` using `swarm_runs.scope_grace_used` (`0 -> 1` single run-level grace retry before `UNFINISHED`), and persists `tier1_failures_json` via `parse_tier1_failures()` + `filter_oos_failures()`.
- Step C executes Tier-2 verification with deterministic `verifier_agent` assignment (`try/finally` rollback if verifier fails to persist) and passes `last_seen_int_head` into `_atomic_merge_under_lock()`, which splits Phase 1 (`git` diff/patch/check/harvest without `asyncio.shield`) and Phase 2 (zero-await DB finalize + `sync_memory_md` + `git update-ref`).
- `_build_task_handoff_context()` compiles sanitized topological DAG `handoff_md` replays strictly bounded by `handoff_total_max_chars` (`<= 3000`).
- Cancel/abort and shutdown handling persist DB state first (`_apply_cancel_to_db`, `_abort_and_finalize`, `_finalize_interrupted`) and constrain cleanup/reap/drain loops to bounded `0.25s` slices (`0.40s` / `0.30s` total teardown budgets falling back to `skip_git_recovery=True` -> `fast_teardown=True`).
- `check_swarm_phase_compatibility()` verifies active `rounds` (`RUNNING`) prior to early exit on missing `swarm_runs`; `prepare_swarm_start()` enforces lease -> phase compatibility (`409`) -> `room["status"] == "ERROR"` (`400`) -> goal validation; `prepare_swarm_resume()` resets `scope_grace_used = 0` when resetting stalled `no_progress` runs.

### 1.6 Adapters, SSE Causality & Chibi Mecha Workshop Bots UI (`src/rika/adapters/`, `src/rika/ui_server.py`, `src/rika/static/`)
- `StreamEvent.delta: bool = False` in `adapters/base.py`, paired with `CliAdapterBase.run_turn` preferring `on_stdout_stream_events` and filtering through `StreamingSecretRedactor`.
- `_AgyTurnParser.on_stdout_stream_events()` returns the 6-tuple `(events, session_id, usage_data, is_rate_limited, rate_limit_reason, finished_reason)` and emits milestone captions (`"Processing prompt"`, `"Reasoning..."`, `"Drafting output"`, `"Turn completed"`).
- `ui_server.stream_endpoint()` reads `_read_consistent_ui_bundle()`, emits `swarm -> snapshot -> stream` on updates, and emits a one-shot `{ "run": null }` `swarm` frame when an active run clears.
- `index.html` renders the 6 tabs (`Swarm`, `Timeline`, `Council & Critique`, `Artifacts & Worktrees`, `Memory`, `Events & Raw`) and `#swarm-filter-redo` defaulting to `"Attention (0)"`.
- `app.js` implements pure-DOM `buildChibiBotSvg()` (`viewBox="0 0 180 140"`, zero `<defs>`), `resolveActiveStagePhase()`, priority-ordered `evaluateSwarmButton()`, `buildSwarmRedoArc()`, `_topoKey` / `_topoRefs` reconciliation in `renderSwarmTopology()`, `syncQueueFilterChips()` (`"Attention"`), and `appendStreamLine()` delta coalescing.
- `styles.css` defines 13 compositor-only `@keyframes` (`transform`/`opacity`) gated under `@media (prefers-reduced-motion: no-preference)`, and places `.hidden { display: none; }` last (lines `2035-2037`) after `.chibi-*` / stage `display:` rules.

### 1.7 Docs & Packaging (`pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `SKILL.md`, `README.md`, `docs/ROADMAP.md`)
- `pyproject.toml`, `src/rika/__init__.py`, and `uv.lock` all align on `0.6.0` with `0` new runtime dependencies (unchanged 7 runtime packages: `anyio`, `psutil`, `pydantic`, `starlette`, `tomli-w`, `typer`, `uvicorn`).
- `src/rika/skills/rika/SKILL.md` is `76` lines (`< 500`), documents `.rika/MEMORY.md`, `rika memory list|clear`, and untrusted `<rika_untrusted_data>` handling for `repo_memory` and `task_handoff`.
- `README.md` and `docs/ROADMAP.md` document Wave 8 (`v0.6.0`) CLI, memory, robustness, and Chibi UI capabilities.

### 1.8 Verified Symbol & `file:line` Evidence Table

| Subsystem | Verified Symbol / Constant | Location |
|---|---|---|
| Config & Budgets | `BudgetConfig.{memory_max_chars=3500, handoff_total_max_chars=3000}`, `MemoryConfig`, `RikaConfig.memory` | `src/rika/config.py:79-100, 198-207, 230-232` |
| Schema & Migrations | `domain_memories` + `idx_domain_memories_room_confirmed`, `swarm_runs.scope_grace_used`, `swarm_tasks.{handoff_md, merged_base_commit, remediated_after_attempt_no}`, `swarm_task_attempts.tier1_failures_json` | `src/rika/db.py:192, 226-232, 255, 291-314, 434-442, 488-523, 609-610, 630-653` |
| Lease & DB Transactions | `ReadOnlyDatabase.is_lease_active`, `_is_lease_active_conn`, `Database._write_tx`, `init_schema`, `ensure_default_room`, `reconcile_startup_recovery` | `src/rika/db.py:1061-1073, 1308-1321, 1377-1433, 2590-2737` |
| Memory CRUD & Merge TX | `_evict_domain_memories`, `upsert_domain_memory`, `clear_domain_memories`, `finalize_swarm_task_merge`, `_is_swarm_scope_widened`, `upsert_swarm_tasks`, `update_swarm_task` | `src/rika/db.py:446-448, 1025-1052, 2868-2883, 2986-3005, 3082-3103, 3206-3308, 3661-3806` |
| Blackboard & Redactor | `StreamingSecretRedactor`, `_redact_non_pem_segment`, `_find_split_pem_opener_index`, `_assert_contained_gitignore`, `init_blackboard` | `src/rika/blackboard.py:79-104, 107-218, 270-279, 468-537` |
| Sanitization & Schemas | `sanitize_untrusted_text`, `_neutralize_markdown_line`, `_PARTIAL_UNTRUSTED_TAIL_RE` | `src/rika/compiler.py:41-49, 174-197` |
| Path Validation | `_normalize_single_rel_path`, `_GLOB_CHARS`, `_TASK_KEY_RE` | `src/rika/swarm_schemas.py:25-26, 58-71` |
| Memory Engine | `compile_task_handoff_md`, `project_memory_md`, `sync_memory_md`, `select_prompt_memories`, `load_prompt_memory`, `_harvest_channel_a`, `_harvest_channel_b`, `harvest_merge_memories` | `src/rika/memory.py:19-29, 206-239, 250-310, 347-444, 625-869` |
| Prompts & CLI | `_UNTRUSTED_DATA_RULE`, `_UNTRUSTED_ROLES`, `build_discussion_prompt`, `build_bakeoff_prompt`, `build_swarm_*_prompt`, `memory_app`, `memory_list`, `memory_clear` | `src/rika/prompts.py:14-17, 211-323, 392-627`; `src/rika/cli.py:40-48, 94, 106-107, 260-265, 1182-1269` |
| Queries & Consumers | `_SWARM_UNREDACTED_KEYS`, `read_memory_state`, `_read_consistent_ui_bundle`, `check_swarm_phase_compatibility`, `orchestrator` resume check, `bakeoff` inject | `src/rika/queries.py:37-74, 920-955, 1027-1126`; `src/rika/orchestrator.py:572, 644`; `src/rika/bakeoff.py:936-942` |
| Git & Worktree Safety | `_git_argv`, `run_git`, `run_git_async`, `run_single_check_step`, `run_verification_checks`, `diff_tree_status_paths`, `remove_worktree_entry` | `src/rika/worktrees.py:120-202, 559-610, 636-778, 852-919` |
| Swarm Coordinator | `validate_and_commit_worker_diff`, `parse_tier1_failures`, `filter_oos_failures`, `reconcile_swarm_git_recovery`, `prepare_swarm_start`, `prepare_swarm_resume`, `_apply_cancel_to_db`, `_build_task_handoff_context`, `_cancel_and_drain_workers`, `_abort_and_finalize`, `_finalize_interrupted`, `_atomic_merge_under_lock`, `_run_task_pipeline`, `execute_swarm_coordinator` | `src/rika/swarm.py:160-170, 554-737, 797-877, 1148-1254, 1386-1649, 1800-1825, 2821-2888, 2977-3005, 3310-3431, 4177-5224, 5538-5566, 5683-5795` |
| Adapters & SSE | `StreamEvent.delta`, `CliAdapterBase.run_turn`, `_AgyTurnParser.on_stdout_stream_events`, `ui_server.stream_endpoint` | `src/rika/adapters/base.py:120, 542-660`; `src/rika/adapters/agy.py:140-294`; `src/rika/ui_server.py:88, 288-294, 1033-1159` |
| Chibi UI & CSS | `#swarm-filter-redo`, 6 tabs, `.chibi-*`, 13 `@keyframes`, `.hidden`, `resolveActiveStagePhase`, `buildChibiBotSvg`, `evaluateSwarmButton`, `buildSwarmRedoArc`, `renderSwarmTopology`, `appendStreamLine` | `src/rika/static/index.html:352-359, 404-470, 646-824`; `src/rika/static/styles.css:826-1190, 1414-1580, 1872-1952, 2035-2037`; `src/rika/static/app.js:2002-2041, 2182-2394, 3381-3654, 3834-4270, 4776-4966` |
| Packaging & Docs | `version = "0.6.0"`, `__version__ = "0.6.0"`, `7` runtime deps, `SKILL.md` (`76` lines), `README.md`, `ROADMAP.md` | `pyproject.toml:1-38`; `src/rika/__init__.py:1-3`; `uv.lock:304-339`; `src/rika/skills/rika/SKILL.md:1-76`; `README.md:1-184`; `docs/ROADMAP.md:1-67` |

### 1.9 Preserved Contracts Table

| Preserved Contract | Verified Implementation | Location |
|---|---|---|
| Core SQLite Tables | `rooms`, `events`, `decisions`, `agent_sessions`, `swarm_controls` schemas unaltered; `?mode=ro` compatible with v0.4/v0.5 DBs | `src/rika/db.py:21-169, 271-283, 1032-1033, 1061-1073` |
| `collect_room_state()` | Invariant **12-key** payload (`room, quorum, lease_active, brief_md, decisions_md, manifest_md, decisions, agents, rounds, events, artifacts, worktrees`) | `src/rika/queries.py:629-735` |
| `read_swarm_state()` | Invariant **5-key** payload (`run, tasks, controls, attempts, board_md`) | `src/rika/queries.py:880-917` |
| `rika mcp` Read-Only Tools | Preserved **5-tool** list (`rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff`) | `src/rika/mcp_server.py:179-236` |
| UI CSP & Safe DOM | 0 inline `<script>`, 0 inline `on*`/`style=`, 0 `innerHTML`/`eval`/`.style.`, preserved legacy DOM IDs | `tests/test_ui_static.py:21-100` |

---

## 2. Minor / Nits

### Wave 8 Minor / Nits
1. **`RIKA_ARCHITECTURE_SPEC.md:318` (Backtick rejection omitted in `allowed_paths` prose):** Spec enumerates `(rejecting globs, .git/.rika, .., Windows drive letters / reserved names)`, omitting Wave 8's explicit backtick (`` ` ``) rejection in `_normalize_single_rel_path()` (`src/rika/swarm_schemas.py:64`).
2. **`2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md:73` (`_TEST_DIR_SEGMENTS` `"specs"` superset):** Design spec cites `(test/tests/__tests__/spec)` for Channel A nested `conftest` scope anchoring, while `_TEST_DIR_SEGMENTS` (`src/rika/memory.py:29`) is `{"test", "tests", "__tests__", "spec", "specs"}` to match `_is_test_file`. Harmless consistency superset.
3. **`2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md:65` (`upsert_domain_memory` lazy imports):** Design spec notes that `upsert_domain_memory` `validates path_prefixes via one lazy swarm_schemas helper`, whereas `Database.upsert_domain_memory()` (`src/rika/db.py:3726-3727`) also lazily imports `_sanitize_payload` from `rika.compiler` alongside `validate_allowed_paths` from `rika.swarm_schemas` to keep `db.py` import-pure.
4. **`README.md:143, 156` (Summary prose shorthand):** `README.md:143` states Swarm state lives in `4` tables (accurate for Swarm tables, while `domain_memories` documented at line `147` is the 5th additive table), and `README.md:156` summarizes `POST`/`PATCH` CSRF without explicitly listing `PUT`/`DELETE` in `_MUTATING_METHODS` (`src/rika/ui_server.py:88`) or `GET /api/stream` CSWSH `Origin` validation (`src/rika/ui_server.py:288-294`, documented in `RIKA_ARCHITECTURE_SPEC.md:63`).

### Carried-Forward Documentation-Shorthand Nits (Non-Blocking)
5. **`RIKA_ARCHITECTURE_SPEC.md:128` (`RIKA:BRIEF` non-empty check):** Spec prose states `non-empty position and key_choices`, whereas `extract_brief()` (`src/rika/compiler.py:472-477`) treats a `RIKA:BRIEF` block as valid when any of the four brief fields is non-empty.
6. **`RIKA_ARCHITECTURE_SPEC.md:139` (`.worktrees/` gitignore entry):** Spec still mentions `.worktrees/ (guarding custom local worktree_root overrides)`, while `blackboard.py:260-263` rejects in-repo `worktree_root` paths, making `.worktrees/` defense-in-depth.
7. **`RIKA_ARCHITECTURE_SPEC.md:193-197` (DDL prose shorthand):** Prose omits `NOT NULL` on 5 `CHECK`-constrained `swarm_*` columns (`src/rika/db.py:189, 222, 253, 260, 277, 279`) and omits `idx_domain_memories_room_confirmed` (`src/rika/db.py:309-310`).
8. **`src/rika/skills/rika/SKILL.md:48, 50, 53` (CLI quick-reference shorthand):** Quick-reference table omits `[--edit]` on `rika lock`, `[--description TEXT]` / `[--task-key KEY]` on `rika swarm inject`, and the active-swarm `swarm_*` staging log guard on `rika clean [--all]` (`src/rika/cli.py:805-812, 1021-1029`; `src/rika/bakeoff.py:994-1042`).
9. **`docs/designs/ADAPTER_NOTES.md:1-131` (Verified binary baselines):** Verified flag matrices cover `agy 1.5.32`, `codex-cli 0.177.4`, and `claude 2.1.348` cleanly; Wave 8's `_AgyTurnParser` stream delta coalescing (`src/rika/adapters/agy.py:140-294`) builds solely on already-documented `agy --output-format stream-json` envelopes without new CLI flags.

---

## Verdict

**PASS (`v0.6.0` / Wave 8 Clear to Ship)** — **0 🔴 Blockers**, **0 🟡 Majors**, **9 🔵 Minor / Nits** (strictly documentation-shorthand nits, zero code defects or contract drift).
