# 2026-12-15 — Wave 5 Spec-vs-Code Drift Report (`v1.x UI & Agent Ergonomics`)

**Scope:** `c:/Own Projects/Sandboxes/rika` (`wave5-ui-agent-ergonomics` at `b53fa81` over `0fca21f`, `e521618`, and base `b5a5509`: `src/rika/*.py`, `src/rika/adapters/*.py`, `src/rika/static/{index.html,styles.css,app.js}`, `src/rika/skills/rika/SKILL.md`, `tests/*.py`, `.github/workflows/ci.yml`, `pyproject.toml`, `README.md`) audited via strictly read-only inspection (`egm-codebase-details`) against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.3), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), [2026-12-15-wave5-ui-agent-ergonomics-design.md](../superpowers/specs/2026-12-15-wave5-ui-agent-ergonomics-design.md) (§5.1–§5.6, §6), and [2026-12-14_WAVE4_DRIFT_REPORT.md](2026-12-14_WAVE4_DRIFT_REPORT.md).

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:** `3` remaining Wave 5 minor nits + `1` post-fix out-of-scope JS literal nit (`3` original Wave 5 drift nits resolved in consolidated fix commit `0fca21f`) + `11` carried-forward `v0.1.0` / Wave 1–2 / Wave 4 nits (`4` prior Wave 4 / `v0.1.0` items resolved in `475d8c2` + `2` Wave 1–2 items codified in Spec Rev 1.3)
- **Host-Blocked Verification Gap (Carried Forward):** Live authenticated `claude` (`2.1.346`) Turn 1 `OK` and Turn 2 `-r` resume remain `NEEDS_USER_AUTH` ([ADAPTER_NOTES.md](ADAPTER_NOTES.md): `claude auth status` exited `1` with `loggedIn: false`).

---

## 1. Resolution Status of Prior Wave 4 / `v0.2.0` Carried-Forward Items ([2026-12-14_WAVE4_DRIFT_REPORT.md](2026-12-14_WAVE4_DRIFT_REPORT.md))

1. **Resolved in `v0.2.0` (`475d8c2`):**
   - **Minimum `hatchling` build-backend pin (`pyproject.toml:34`):** `[build-system].requires` pins `["hatchling>=1.27.0"]`, and `.github/workflows/ci.yml` validates wheel metadata dynamically via `*.dist-info/METADATA`.
   - **Editor precedence docs (`README.md:87`, `src/rika/cli.py:694`, `src/rika/lock.py:144-146`):** Both `README.md` and `rika lock --edit` help document `$VISUAL` or `$EDITOR` with `notepad`/`vi` fallback.
   - **Duplicate `_validate_agent_name` removal (`src/rika/bakeoff.py`):** Removed from `bakeoff.py`; agent-name validation flows through `AGENT_NAME_RE` in `src/rika/config.py`.
   - **Redundant `tomllib` cleanup in `src/rika/mcp_server.py:549`:** Unused `import tomllib` and `tomllib.TOMLDecodeError` catch removed around `resolve_repo_root()`.
2. **Codified in Spec Rev 1.3 (`docs/designs/RIKA_ARCHITECTURE_SPEC.md`):**
   - **Per-attempt staging & `codex` `-o` file (`RIKA_ARCHITECTURE_SPEC.md:86`, `src/rika/adapters/base.py`, `src/rika/adapters/codex.py`):** Spec Rev 1.3 documents `<staging_root>/r<N>_a<attempt>/<agent>_turn.md` and `-o <raw_file>` cleanup after parsing.
   - **`rooms.status == 'ERROR'` recovery path (`RIKA_ARCHITECTURE_SPEC.md:166`, `src/rika/bakeoff.py`):** Spec Rev 1.3 documents `'ERROR'` gating `bakeoff` while recovering via `council`, `critique`, `retry`, or `lock`.
3. **Unchanged Carried-Forward Items (`11` Nits):**
   - **Wave 4 (`3` items):**
     1. Public constant export names (`SAFE_ID_RE`, `MAX_READ_BYTES`, `DEFAULT_SLICE_CHARS`, `MAX_SLICE_CHARS` in `src/rika/queries.py`; `AGENT_NAME_RE` in `src/rika/config.py`) vs. underscore-prefixed names in Wave 4 Design Doc prose.
     2. `ReadOnlyDatabase.connect_read_only()` `"SQLite database not found: ..."` error text (`src/rika/db.py:668`) and `_sql_list_round_agents()` `round_no >= 1 AND author != ''` filters (`src/rika/db.py:454-467`).
     3. Preserved legacy writable `Database.get_agent_health()` / `list_agent_health()` auto-resetting semantics for Plan Task 2 compatibility (`src/rika/db.py`) alongside `(sqlite3.Error, OSError)` catch in `src/rika/cli.py`, while all production read paths use `ReadOnlyDatabase`.
   - **Wave 1 / Wave 2 (`8` items — `6` core + `2` adapter):**
     4. `Database.log_event(round_no: int | None, ...)` omits a default `= None` (`src/rika/db.py`), though callers pass `round_no=None` explicitly as documented in `RIKA_ARCHITECTURE_SPEC.md`.
     5. `rika council` without `[task]` accepts starter `# Brief\n\n` (`src/rika/blackboard.py`, `src/rika/orchestrator.py`).
     6. `rika lock --edit` verifies `supersedes_id` DB existence inside `db.lock_decision()` after editor closes (`src/rika/lock.py`).
     7. Orchestrator-cancelled `TIMEOUT` turns (`straggler_grace_sec` / `round_timeout_sec`) record `duration_ms=0` (`src/rika/orchestrator.py`).
     8. `compiler.py` uses HTML-entity tag escaping (`&lt;`) and whole-body non-fenced bullet scanning in fallback (`src/rika/compiler.py`).
     9. `blackboard.py` honors `$XDG_CACHE_HOME` before `~/.cache` (`README.md:125` documents it while `RIKA_ARCHITECTURE_SPEC.md` omits it), inserts `_Locked: <locked_at>_`, and renders `MANIFEST.md` oldest-first.
     10. `rika doctor --smoke` exits `0` when all enabled adapters are `MISSING` (`src/rika/cli.py`).
     11. Carried-forward Wave 1 adapter nits: `ClaudeAdapter.build_turn_argv` omits `--session-id` on Turn 1 and uses `-r` on resume, and `AgyAdapter` relies on `exit_code != 0` in `CliAdapterBase.run_turn` for non-`result` top-level `{"error": ...}` envelopes.

---

## 2. Wave 5 Spec Rev 1.3 & Design Doc Alignment (`b5a5509..b53fa81`)

### In-Scope Alignment Summary (0 Blockers, 0 Majors)

- **§5.1 Shared Filesystem Containment, Config Validation & Atomic Persistence (`src/rika/fs_safety.py`, `src/rika/config.py`, `src/rika/blackboard.py`):**
  - `src/rika/fs_safety.py:10-133` consolidates `SymlinkEscapeError(OSError)`, `is_link_or_junction`, `norm_path`, `is_within`, `same_real`, `assert_contained_dir`, `assert_contained_file`, and `atomic_write_text` (`temp + fsync + os.replace`, re-exported by `src/rika/blackboard.py`). Both containment helpers check `is_link_or_junction(target)` and bounds before `missing_is_ok`, blocking dangling symlinks/junctions while preserving original-case `os.path.realpath` returns.
  - `src/rika/config.py` adds `MODEL_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")`, `SUPPORTED_EFFORTS_BY_ADAPTER`, `get_supported_efforts`, `RoomConfig.smoke_timeout_sec = 90`, `AgentProfileConfig.{model, effort}` with pre-strip control-character validation, `save_config()`, and `write_default_config()` delegation while preserving backward-compatible legacy TOML merging.

- **§5.2 SQLite Rollback-Safe Migration, Provenance Tracking & Session Invalidation (`src/rika/db.py`, `src/rika/prompts.py`, `src/rika/orchestrator.py`, `src/rika/bakeoff.py`):**
  - `src/rika/db.py` adds `agent_health.{reported_model, reported_for_model, reported_for_effort}` and `agent_sessions.{model, effort}`, idempotent `_ensure_schema_migrations`, lease-checked pre-yield `_migration_lock` and post-`COMMIT` `_schema_migrated = True` in `_write_tx()`/`init_schema()`, `verify_lease_held()`, `lease_session()`, zero-write `ReadOnlyDatabase` legacy compatibility (`_normalize_health_row`, `_ReadQueryMixin.is_lease_active`), 4-branch provenance-checked `set_agent_health()` (with lazy `redact_secrets` import and normalized `_has_provenance_mismatch` in `0fca21f`), `reconcile_agent_config_drift()`, and `upsert_session(..., model, effort)`.
  - `evaluate_session_resume()` (`src/rika/prompts.py`) invalidates sessions on normalized `(model, effort)` mismatch (`"model/effort config changed"`), and `orchestrator.py` / `bakeoff.py` propagate provenance across `OK`, `RATE_LIMITED`, `TIMEOUT`, and `ERROR` paths.

- **§5.3 Adapters, Live Flags, Model Discovery & Smoke Timeout (`src/rika/adapters/`, `src/rika/cli.py`):**
  - `src/rika/adapters/base.py` adds `ModelOption`, `AgentDiscoveryResult`, `AdapterHealth.{configured_model, configured_effort, detected_default_model}`, `TurnResult.reported_model`, `ParsedTurnOutcome.reported_model`, `_validate_discovered_model_id` (redaction check before `MODEL_ID_RE` and `".." not in val`), `_run_probe` (temp `cwd`, `RIKA_NESTED=1`, process-tree timeout cleanup), `check_health(..., smoke_timeout_sec=90)` skipping `detect_default_model` when `profile.model` is set, and redacted `reported_model` across `run_turn()`.
  - `agy.py` (`--model`, `--effort`, `init.model`, `agy models`), `codex.py` (`-m` and `--config model_reasoning_effort="..."` strictly before trailing `"-"` on `exec` and `exec resume`, `reported_model=None`, `codex doctor --json`), and `claude.py` (`--model`, `--effort`, `reported_model=None`, `sonnet`/`opus`/`fable` aliases) match [ADAPTER_NOTES.md](ADAPTER_NOTES.md) (`0fca21f` also ensures whitespace-only `stderr` never masks non-empty `stdout` in `agy.py:202` / `codex.py:196`).
  - `src/rika/cli.py` adds `doctor --smoke-timeout` (`min=1`, defaulting to `cfg.room.smoke_timeout_sec`) and renders `model=`/`(default)`/`effort=` across `FOUND`, `MISSING`, `ERROR`, and `DISABLED` lines.

- **§5.4 Shared Queries & Layer 1 Settings / Discovery Service (`src/rika/queries.py`, `src/rika/settings.py`):**
  - `src/rika/queries.py` exports `ForbiddenPathError(QueryError, SymlinkEscapeError)`, `assert_contained_rika_dir`, and `assert_contained_regular_file`; `_project_agent_summary()` emits uniform `configured_model`, `configured_effort`, zero-write provenance-checked `reported_model`, drift-checked `turns`, `configurable`, and `effort_options` identically across `read_room_summary`, `read_hot_context`, and `collect_room_state`; `collect_room_state()` adds `"lease_active"` and ascending `"rounds"` while keeping `read_room_summary` and `read_hot_context` top-level keys unchanged.
  - `src/rika/settings.py` implements `update_agent_settings` (strict arg validation, containment, `reconcile_startup_recovery` + `lease_session`, no-op disk skip preserving comments while healing SQLite drift, changed-config `verify_lease_held` -> `save_config` -> `reconcile_agent_config_drift`), `compute_discovery_fingerprint`, and concurrent `discover_domain_models`.

- **§5.5 Authenticated Web UI Endpoints & Vanilla Frontend (`src/rika/ui_server.py`, `src/rika/static/*`):**
  - `src/rika/ui_server.py` adds strict (`extra="forbid", strict=True`) `_AgentUpdatePayload` and `_DiscoverModelsPayload`, `POST /api/agents/{agent_name}`, lock-free `cache_only` + TOCTOU-guarded `POST /api/models/discover`, unified 5-tier `_error_status_for_exception` (`409 -> 403 -> 404 -> 400 -> 500` with `__cause__` unwrapping), and single-arg `KeyError` unwrapping.
  - `src/rika/static/{index.html,styles.css,app.js}` deliver Rika Domain copy, `Detect Models`, `.hidden { display: none; }` last after all `display:` rules, silent `{ cache_only: true }` preload + `updateActionAvailability(null)` on `DOMContentLoaded`, phase/lease/quorum-aware `evaluatePhaseAction`, strictly in-place `#agent-list` reconciliation (`li.dataset.agent`), signature-diffed `<datalist>`/`<select>` updates, `textContent`-only XSS safety, and Node VM-safe globals (`0fca21f` additionally clears `savingAgents[name]` before `fetchState()` / re-syncs live rows via `findLiveAgentRow`, uses `Object.create(null)` maps, and clears `openEditors`/`editorDrafts` when `agents` becomes empty).

- **§5.6 Branding Boundary, CLI Display & Doc Sync (`src/rika/cli.py`, `src/rika/mcp_server.py`, `orchestrator.py`, `bakeoff.py`, `lock.py`, `README.md`, `SKILL.md`):**
  - Rebrands user-facing copy to **Rika Domain** / `.rika domain` while preserving SQLite `rooms`/`room_id`, TOML `[room]`, JSON `"room"`, `"not initialized"` substrings, CLI subcommand names, and MCP tool names/schemas.
  - `rika status` matches Design Doc §5.6 formatting verbatim; `tests/test_packaging.py` verifies updated docs, `SKILL.md`, `fs_safety.py`, and `settings.py` packaging.

*(Resolved in consolidated fix wave `0fca21f`: `db.py:328-331` `_has_provenance_mismatch` normalization, `README.md:124` session continuity `model`/`effort` note, `src/rika/config.py:30-33` PEP 8 blank line, `agy.py:202`/`codex.py:196` `stderr.strip()` order, `app.js` `savingAgents`/`findLiveAgentRow` & `Object.create(null)` fixes, and expanded test coverage across 10 test modules. Additionally resolved in `b53fa81` after live Chrome DevTools E2E caught transient Windows `[WinError 32]` on `agy models` temp-dir exit: `TemporaryDirectory(..., ignore_cleanup_errors=True)` in `_run_probe` and smoke check at `src/rika/adapters/base.py:308-311, 389-391` + `tests/test_adapters.py:1182-1251`.)*

---

## 3. Remaining Wave 5 Minor / Nits (`4` 🔵 Minor / Nit)

1. **Residual `"room"` prose outside §5.6 compatibility boundary (`pyproject.toml:4`, `src/rika/__init__.py:1`, `src/rika/config.py:40`, `src/rika/db.py:734`, `src/rika/ui_server.py:1019`, `src/rika/queries.py:41, 130, 527, 549, 581`):** Package metadata `description`, module/class docstrings, and `queries.py` docstrings retain `"room"` prose (compatibility identifiers `rooms`/`room_id`, `[room]`, `"room"` JSON keys, and `"not initialized"` remain intentionally unchanged).
2. **SQLite `CREATE TABLE` column declaration order vs. `RIKA_ARCHITECTURE_SPEC.md:169, 171` (`src/rika/db.py:58-87`):** `agent_health` declares `reported_*` after `updated_at` and `agent_sessions` declares `model`, `effort` after `archived_at` so fresh schemas match `ALTER TABLE ... ADD COLUMN` order on upgraded DBs (neutral because queries read by column name).
3. **Defensive `assert` & legacy underscore wrapper aliases (`src/rika/settings.py:61`, `src/rika/queries.py:61-64, 80, 103-104`):** `settings.py:61` (`assert db_path is not None`) and `queries.py:80` (`assert real_rika is not None`) remain for type narrowing; `queries.py` retains `_assert_contained_*` / `_is_*` wrapper aliases for backward compatibility.
4. **Minor JS map literal (`src/rika/static/app.js:1321`):** `discoverModels` falls back to `discoveredModels = {};` when `data.agents` is absent/non-object instead of `Object.create(null)` (harmless because `discoveredModels` keys are not iterated via raw prototype lookups without `Object.prototype.hasOwnProperty` or guarded checks, and `discoveredModels[name]` only reads validated `cfg.agents` keys).

---

## 4. [ADAPTER_NOTES.md](ADAPTER_NOTES.md) Audit

- **Aligned (`0` Blockers, `0` Majors):**
  - **`agy` (`1.5.31`, `ADAPTER_NOTES.md:30-65`):** `--model`, `--effort` (`none|low|medium|high|xhigh|max`), `init.model` extraction, tab-separated `agy models` discovery, and `19.4s` warm smoke latency motivating `room.smoke_timeout_sec = 90` all match the implementation. *(Minor doc nit: `ADAPTER_NOTES.md:63` retains the `agy.exe --help (1.5.30)` label under the `1.5.31` header.)*
  - **`codex` (`codex-cli 0.177.4`, `ADAPTER_NOTES.md:66-97`):** `-m` and `--config model_reasoning_effort="..."` placed strictly before trailing `"-"` on `exec` and `exec resume`, `reported_model=None`, and `codex doctor --json` extraction match live verification.
  - **`claude` (`2.1.346`, `ADAPTER_NOTES.md:98-113`):** Re-verified unauthenticated host status (`loggedIn: false` -> `NEEDS_USER_AUTH`, carried forward), `--model` / `--effort` (`low|medium|high|xhigh|max`), aliases (`sonnet`, `opus`, `fable`), and `reported_model=None` all match.
  - **Rate-Limit / Auth / Timeout Classification (`ADAPTER_NOTES.md:116-121`):** Matches `src/rika/adapters/base.py`.
