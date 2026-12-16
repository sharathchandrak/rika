# 2026-12-16 — Wave 6 Spec-vs-Code Drift Report (`Track A: Cyber-Dojo UI Studio, Telemetry & Model Cache`)

**Scope:** `c:/Own Projects/Sandboxes/rika` (`main` at `3116e61` over base `87f201a`, covering commits `1796baf`, `1be338f`, `3ad6b5a`, `08dd211`, `ae51f11`, and fix commit `3116e61`: `src/rika/*.py`, `src/rika/adapters/*.py`, `src/rika/static/{index.html,styles.css,app.js}`, `src/rika/skills/rika/SKILL.md`, `tests/*.py`, `pyproject.toml`, `README.md`) audited via strictly **read-only** source/spec inspection against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](../superpowers/specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md) (§5.1–§5.6, §6), and [2026-12-15_WAVE5_DRIFT_REPORT.md](2026-12-15_WAVE5_DRIFT_REPORT.md). *(Post-fix `3116e61` offline tests, wheel packaging, and live Chrome DevTools E2E verification are recorded in [CHECKPOINTS.md](../CHECKPOINTS.md).)*

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:** `7` remaining Wave 6 minor nits + `13` unchanged carried-forward `v0.1.0` / Wave 1–2 / Wave 4 / Wave 5 nits (`2` prior Wave 5 / Wave 1–2 carried-forward items resolved in Wave 6: Wave 1/2 Nit #5 starter `# Brief\n\n` rejection and Wave 5 Nit #4 `app.js` `discoveredModels` map literal; `4` mid-wave SDD deferred items from Tasks 2–4 also resolved at/before `3116e61`)
- **Host-Blocked Verification Gap (Carried Forward):** Live authenticated `claude` (`2.1.346`) Turn 1 `OK`, Turn 2 `-r` resume, and `stream-json --verbose` schema remain `NEEDS_USER_AUTH` ([ADAPTER_NOTES.md](ADAPTER_NOTES.md#L108-L120): `claude auth status` exited `1` with `{"loggedIn": false, ...}`).

---

## 1. Resolution Status of Prior Wave 5 Carried-Forward Items ([2026-12-15_WAVE5_DRIFT_REPORT.md](2026-12-15_WAVE5_DRIFT_REPORT.md))

1. **Resolved in Wave 6 (`2` items):**
   - **Wave 1/2 Nit #5 — `rika council` starter `# Brief\n\n` placeholder rejection (Codified in `RIKA_ARCHITECTURE_SPEC.md:95` & Design Doc §5.4):**
     - `src/rika/blackboard.py:17-25, 325` exports `STARTER_BRIEF = "# Brief\n\n"` and `is_placeholder_brief(text: str) -> bool` (stripping UTF-8 BOM and whitespace, matching empty strings or `re.compile(r"#+\s*brief\s*:?", re.IGNORECASE)`), used by `init_blackboard()`.
     - `src/rika/orchestrator.py:179-185, 206-207` (`_prepare_council_plan`) rejects `is_placeholder_brief(task)` and `is_placeholder_brief(brief_md)` with `OrchestrationError` (`tests/test_blackboard.py:368-378`, `tests/test_orchestrator.py:2013-2026`).
     - `src/rika/static/app.js:125-134, 1924-1927, 2837-2852` mirrors `isPlaceholderBrief`, renders `"No brief loaded."` in `renderBrief()`, and awaits `fetchState()` before blocking empty `#council-form` submits when `BRIEF.md` is still a placeholder (`tests/test_ui_server.py:1965-1984`, `tests/test_ui_static.py:2097-2109`). *(Minor CLI wording hint in the error text at `src/rika/orchestrator.py:181` is noted in §3 #1.)*
   - **Wave 5 Nit #4 — JS map literal fallback `discoveredModels = {};` (`src/rika/static/app.js:2461`):** `discoverModels()` now assigns `discoveredModels = Object.create(null);`.

2. **Unchanged Carried-Forward Items (`13` Nits):**
   - **Wave 4 (`3` items):**
     1. Public constant export names (`SAFE_ID_RE`, `MAX_READ_BYTES`, `DEFAULT_SLICE_CHARS`, `MAX_SLICE_CHARS` in `src/rika/queries.py:28-31`; `AGENT_NAME_RE` in `src/rika/config.py:19`) vs. underscore-prefixed names in Wave 4 Design Doc prose (`docs/superpowers/specs/2026-12-14-v1x-interop-bridges-design.md:89-91`).
     2. `ReadOnlyDatabase.connect_read_only()` `"SQLite database not found: ..."` error text (`src/rika/db.py:686`) and `_sql_list_round_agents()` `AND round_no >= 1 AND author != ''` filters (`src/rika/db.py:454-467`).
     3. Preserved legacy writable `Database.get_agent_health()` / `list_agent_health()` auto-resetting semantics for Plan Task 2 compatibility (`src/rika/db.py:1208-1256`) alongside `(sqlite3.Error, OSError)` catch in `src/rika/cli.py:381`, while all production read paths use `ReadOnlyDatabase`.
   - **Wave 1 / Wave 2 (`7` items — `5` core + `2` adapter; original #5 resolved above):**
     4. `Database.log_event(self, round_no: int | None, ...)` omits a default `= None` (`src/rika/db.py:1902-1926`), though callers pass `round_no=None` explicitly as documented in `RIKA_ARCHITECTURE_SPEC.md:178`.
     5. `rika lock --edit` verifies `supersedes_id` DB existence inside `db.lock_decision()` after editor closes (`src/rika/lock.py:240-292`, `src/rika/db.py:1671-1681`).
     6. Orchestrator-cancelled `TIMEOUT` turns (`straggler_grace_sec` / `round_timeout_sec`) record `duration_ms=0` (`src/rika/orchestrator.py:888-912`).
     7. `compiler.py` uses HTML-entity tag escaping (`&lt;`, `src/rika/compiler.py:100-108`) and whole-body non-fenced bullet scanning in fallback (`src/rika/compiler.py:362-364`).
     8. `blackboard.py` honors `$XDG_CACHE_HOME` before `~/.cache` (`src/rika/blackboard.py:80-90`; `README.md:125` documents it while `RIKA_ARCHITECTURE_SPEC.md:85` omits it), inserts `_Locked: <locked_at>_` (`src/rika/blackboard.py:161`), and renders `MANIFEST.md` oldest-first (`src/rika/blackboard.py:292-306`).
     9. `rika doctor --smoke` exits `0` when all enabled adapters are `MISSING` (`src/rika/cli.py:180-184, 299-301, 311-315`).
     10. Carried-forward Wave 1 adapter nits: `ClaudeAdapter.build_turn_argv` omits `--session-id` on Turn 1 and uses `-r` on resume (`src/rika/adapters/claude.py:168-207`), and `AgyAdapter` relies on `exit_code != 0` in `CliAdapterBase.run_turn` for non-`result` top-level `{"error": ...}` envelopes (`src/rika/adapters/agy.py:271, 281-308`).
   - **Wave 5 (`3` items; original #4 resolved above):**
     11. Residual `"room"` prose outside §5.6 compatibility boundary (`pyproject.toml:4`, `src/rika/__init__.py:1`, `src/rika/config.py:55`, `src/rika/db.py:752`, `src/rika/ui_server.py:1177`, `src/rika/queries.py:41, 535, 557, 589`).
     12. SQLite `CREATE TABLE` column declaration order vs. `RIKA_ARCHITECTURE_SPEC.md:170, 172` (`src/rika/db.py:58-87`): `agent_health` declares `updated_at` (`:64`) before `reported_model`/`reported_for_model`/`reported_for_effort` (`:65-67`) and `agent_sessions` declares `archived_at` (`:84`) before `model`/`effort` (`:85-86`) so fresh schemas match `ALTER TABLE ... ADD COLUMN` order on upgraded DBs (neutral because queries access columns by name).
     13. Defensive `assert` & legacy underscore wrapper aliases (`src/rika/settings.py:563` `assert db_path is not None`, `src/rika/queries.py:80` `assert real_rika is not None`, and `src/rika/queries.py:61-64, 103-104` `_is_*` / `_assert_contained_*` wrapper aliases).

---

## 2. Wave 6 Spec Rev 1.4 & Design Doc Alignment (`87f201a..3116e61`)

### In-Scope Alignment Summary (0 Blockers, 0 Majors)

- **§5.1 Per-Model Effort Capabilities & `agy` Model Family Deduplication (`src/rika/adapters/`, `src/rika/config.py`, `src/rika/settings.py`):**
  - `src/rika/adapters/base.py:74-79` extends `ModelOption(BaseModel)` with `supported_efforts: list[str] | None = None`.
  - `src/rika/adapters/agy.py:24-123, 375-409` filters benign `_BENIGN_DISCOVERY_STDERR_RE` progress noise via `_filter_agy_discovery_stderr` on zero-exit discovery, collapses verified 20-to-8 model families via `_parse_agy_model_rows` only when both `-{tier}` suffix and `({tier})` label match `_AGY_EFFORT_ORDER`, assigns `supported_efforts=[]` on orchestrator models and `None` on uncollapsed custom/unlabeled rows, and preserves discovery appearance order.
  - `src/rika/config.py:26, 34-43` adds `extract_agy_model_effort_suffix()` while preserving legacy `.rika/config.toml` read compatibility and existing `AgyAdapter.build_turn_argv()`.
  - `src/rika/settings.py:494-632` enforces `_validate_model_capabilities()` inside `update_agent_settings()` when `model is not _UNSET or effort is not _UNSET` (`:594-609`, honoring SDD ruling preserving `enabled=False` on legacy TOMLs): catalog-first exact ID lookup when fresh cache matches, unconditional `agy` suffix-vs-effort conflict rejection (even with missing/stale cache), unconditional `implied_tier` check against `base_opt.supported_efforts` when fresh cache exists, and lease-verified `save_config()` + `reconcile_agent_config_drift()` (`:615-623`).
  - `CodexAdapter` (`src/rika/adapters/codex.py:274-297`) and `ClaudeAdapter` (`src/rika/adapters/claude.py:209-235`) enrich discovered/alias `ModelOption`s with `get_supported_efforts("codex")` / `get_supported_efforts("claude")`.

- **§5.2 Out-of-Tree Disk Model Discovery Cache & Shared Queries (`src/rika/blackboard.py`, `src/rika/queries.py`, `src/rika/settings.py`, `src/rika/ui_server.py`):**
  - `src/rika/queries.py:378-384, 390, 816` extracts `prepare_domain_config(repo_root: Path)` to share `.rika/` + `state.sqlite` containment and config loading.
  - `src/rika/blackboard.py:80-90` adds `_default_cache_root()` and `get_model_cache_path()` resolving `%LOCALAPPDATA%/rika/model_cache.json` (`$XDG_CACHE_HOME` / `~/.cache/rika/model_cache.json`).
  - `src/rika/settings.py:44-472, 635-738` implements `compute_binary_cache_key`, `compute_discovery_fingerprint`, `_stat_binary_tail`, `_sanitize_supported_efforts` / `_sanitize_model_option` / `_sanitize_discovery_result`, non-creating contained cache reads (`_inspect_model_cache`, `_read_cache_entries`, `read_cached_domain_models`, re-raising `(SymlinkEscapeError, queries.ForbiddenPathError)` at `:269-270, 306-308`), thread+file-locked (`_MODEL_CACHE_LOCK` + `_lock_cache_file` `msvcrt.locking`/`fcntl.flock`) read-merge-write (`_write_model_cache_entries`, persisting only resolved `available=True` entries at `:711`), and binary-deduplicated `discover_domain_models()` (`:639, 732` offloading `prepare_domain_config` and `_write_model_cache_entries`).
  - `src/rika/ui_server.py:741, 1007-1116` tracks per-app `cached_discovery` (`fp, payload, expires_monotonic`), caps promoted disk TTL to `remaining_disk_ttl` via `_promote_disk_cache(..., only_if_stale_or_absent=...)` without evicting live unexpired entries (`:1018-1021`), preserves exact miss JSON `{"cached": False, "discovered_at": None, "agents": None}` (`:1050-1053`), avoids subprocesses on fresh `refresh=False` hits (`:1071-1098`), and guards `refresh=True` / live probes with TOCTOU `fp_before == fp_after` (`:1066-1114`).

- **§5.3 Structured Live Activity Telemetry & Read-Only `is_running` (`src/rika/adapters/`, `src/rika/db.py`, `src/rika/queries.py`, `src/rika/bakeoff.py`, `src/rika/ui_server.py`):**
  - `src/rika/adapters/base.py:93-130, 208-217, 484-648` defines `ActivityState`, `StreamEvent.{activity, detail, sub_activity}` with `_redact_and_bound_telemetry` redacting before `detail[:120]` / `sub_activity[:32]`, `append_stream_event()`, and single-writer `run_turn()` emitting when `activity` is set even on blank text (`:535`) with `on_stdout_events(line, mode=mode)` / 2-tuple `on_stdout_line` fallback (`:548-557`).
  - Verified parser mappings matching [ADAPTER_NOTES.md](ADAPTER_NOTES.md): `_AgyTurnParser` (`src/rika/adapters/agy.py:24-49, 136-279`, fixed at `:221` not to pre-truncate `sub_activity`), `_CodexTurnParser` (`src/rika/adapters/codex.py:32-134`, fixed at `:108` not to pre-truncate `sub_activity`), and `_ClaudeTurnParser` (`src/rika/adapters/claude.py:29-103`).
  - `src/rika/bakeoff.py:717-741, 772-819, 887-1077` invokes `_emit_lifecycle_event` sequentially strictly before/after `run_turn()` (`bootstrap`, `coding`, `diff`, `lint`, `test`, `done`/`error`).
  - `src/rika/db.py:528-538, 652-655` and `src/rika/queries.py:588-615` project liveness-verified `is_running` and `active_command` on `agents[*]` in `collect_room_state()` while leaving `read_room_summary` (`:534-553`, 12 agent keys) and `read_hot_context` (`:556-585`) untouched (`tests/test_queries.py:838-856, 889-938`).
  - `src/rika/ui_server.py:445-597, 846-899` hardens `_is_valid_streams_dir`, wraps `streams_dir.glob("*.ndjson")` in `except OSError:` (`:529-535`), skips `is_link_or_junction(entry)` (`:540`), sorts ascending by `(st.st_mtime, entry.name)` (`:552`), redacts before truncating in `_redact_stream_line` (`:445-494`), and attaches `"replay": True` on connect burst / `once=1` vs `"replay": False` on live tailing.

- **§5.4 Placeholder `BRIEF.md` Guard (`src/rika/blackboard.py`, `src/rika/orchestrator.py`, `src/rika/static/app.js`):**
  - Matches §5.4 and `RIKA_ARCHITECTURE_SPEC.md:95` across `blackboard.py:17-25, 325`, `orchestrator.py:179-185, 206-207`, and `app.js:125-134, 1924-1927, 2837-2852`.

- **§5.5 Stage-First Cyber-Dojo Web Studio (`src/rika/static/{index.html,styles.css,app.js}`):**
  - `src/rika/static/index.html:11-411` implements the Stage-First cockpit: top command bar (`Rika Domain`, `Domain State`, `#motion-toggle-btn` without `aria-pressed`, `#refresh-state-btn`), `#agent-list` roster with `#model-cache-badge` + `#detect-models-btn`, above-the-fold Task Composer & Phase controls, `#cyber-dojo-stage` + collapsed `<details id="sse-console-details">`, 5 accessible ARIA tabs (`Artifacts`, `Bake-Off`, `Decisions`, `History`, `Brief`), persistent `.inspector-card`, and all preserved IDs checked by `tests/test_ui_static.py`.
  - `src/rika/static/styles.css:295, 1035, 1075, 1139-1171, 1201-1244` keeps toggled selectors single-class (`0,1,0`), gates stage animations behind `@media (prefers-reduced-motion: no-preference)` and `body.motion-paused .rika-anim`, adapts `@media (max-width: 640px)` sheet/12px tickers, and places `.hidden { display: none; }` strictly last.
  - `src/rika/static/app.js` implements group precedence `Default, Orchestrator, Claude, Gemini, Codex, Other` (`:6-13, 521-545`), `ANIMATED_WORK_STATES` (`:15-22`), `Object.create(null)` maps (`:36-44, 2461`), legacy suffixed `agy` normalization (`:424-476`), per-model Effort Guard (`:622-736`), `stopPropagation()` before dropdown DOM clear (`:865-893`), SVG+HTML `deriveStageModel` / `renderStage` (`:1574-1643, 1803-1825`), `replay` filtering (`:2252-2277`), and decoupled `swrInFlight` / `discoverySeq` SWR coordination (`:2369-2485`).

- **§5.6 HTTP & SSE API Contract (`src/rika/ui_server.py`):**
  - `_AgentUpdatePayload` / `_DiscoverModelsPayload` (`:662-694`), `GET /api/state`, `GET /api/stream`, `POST /api/models/discover`, `POST /api/agents/{agent_name}`, and phase/inspector routes match §5.6 (`2026-12-16-wave6-cyber-dojo-ui-studio-design.md:269-277`) and `RIKA_ARCHITECTURE_SPEC.md:55-68`.

*(Resolved in fix wave `3116e61` from Tasks 2–4 deferred minors: `ui_server.py:741` 3-tuple annotation, `agy.py:221` & `codex.py:108` removal of pre-redaction `[:32]` slicing covered by `tests/test_adapters.py:1592-1648`, `ui_server.py:529-535, 540` `glob("*.ndjson")` `OSError` guard and redundant `is_symlink()` cleanup covered by `tests/test_ui_server.py:2610-2800`, and `ui_server.py:1018-1021` `_promote_disk_cache` cross-fingerprint eviction guard covered by `tests/test_ui_server.py:2802-2961`.)*

---

## 3. Remaining Wave 6 Minor / Nits (`7` 🔵 Minor / Nit)

1. **Placeholder brief error message references nonexistent `--task` CLI flag (`src/rika/orchestrator.py:181` vs. `src/rika/cli.py:605-611` & `RIKA_ARCHITECTURE_SPEC.md:274`):** `_prepare_council_plan()` raises `"Task brief must not be empty or placeholder '# Brief'. Use '--task' or edit .rika/BRIEF.md."`, whereas `rika council` defines `task` as a positional `typer.Argument` (`rika council "<task>"`), not `--task`.
2. **Synchronous stat/binary checks inside async `discover_domain_models()` (`src/rika/settings.py:640, 648, 650, 712`):** `discover_domain_models()` offloads `prepare_domain_config` (`:639`) and `_write_model_cache_entries` (`:732`) via `asyncio.to_thread`, but still calls `compute_discovery_fingerprint`, `resolve_adapter_binary`, `compute_binary_cache_key`, and `_stat_binary_tail` directly on the event-loop thread.
3. **`discovered_at: None` possible on malformed stale disk hit (`src/rika/settings.py:409-417` vs. Design Doc §5.6 `:275`):** When all matched disk cache entries lack valid `discovered_at` strings, `read_cached_domain_models()` returns `discovered_at: None` rather than a `str` timestamp (`ui_server.py` passes it through and `src/rika/static/app.js:168-172` handles non-string `discovered_at` safely; tested in `tests/test_ui_server.py:2186-2205` and `tests/test_ui_static.py:1838`).
4. **Duplicated `agy` effort tier tuple & empty-prefix fallback label (`src/rika/adapters/agy.py:24, 98-104`, `src/rika/config.py:26`):** `_AGY_EFFORT_ORDER` in `agy.py:24` and `_AGY_SUFFIX_RE` in `config.py:26` duplicate `SUPPORTED_EFFORTS_BY_ADAPTER["agy"]` (`config.py:22`) rather than deriving dynamically; `_parse_agy_model_rows` (`agy.py:98-104`) retains a fallback `target_id` label if an empty-prefix `({tier})` row precedes an unsuffixed row.
5. **Minor frontend state/projection nits (`src/rika/static/app.js:1586-1587, 1809-1813, 1091-1099`):**
   - `deriveStageModel()` (`:1586-1587`) slices `briefPreview` without stripping a leading UTF-8 BOM (`\uFEFF`) before `.slice(0, 72)` (whereas `isPlaceholderBrief` at `:125-134` strips `\uFEFF`);
   - `renderStage()` (`:1809-1813`) computes `agentSignature` with `.join(",")` instead of `JSON.stringify` (benign since `AGENT_NAME_RE` excludes `,`);
   - `updateAgentRow()` (`:1091-1099`) keeps an unnormalized legacy suffixed `agy` `configured_model` in `editorDrafts[name]` if Configure is opened before initial `cache_only` discovery completes (backend save still validates/normalizes cleanly).
6. **Stale `"3-column"` prose & obsolete mock ID (`README.md:70`, `tests/test_ui_static.py:1, 494`):** `README.md:70` (`"...3-column Rika Domain web UI"`) and `tests/test_ui_static.py:1` (`"3-column static Web UI assets"`) retain Wave 5 layout wording after Wave 6 moved to Stage-First Cyber-Dojo Studio, and `tests/test_ui_static.py:494` retains `"manifest-view"` in Node VM Harness #1 (`manifest-view` is absent from `src/rika/static/index.html` and Design Doc §5.5 Preserved DOM IDs).
7. **Sparse edge-case assertions in Wave 6 unit tests:** `tests/test_orchestrator.py:2024-2027` does not assert `.rika/BRIEF.md`/`rounds` remain untouched after placeholder rejection; `tests/test_settings.py:288-323` & `:584-585` omit a standalone all-filtered-efforts -> `None` assertion for `_sanitize_supported_efforts` and rely on the earlier `:574-576` symlink capability skip; `tests/test_adapters.py:1340-1504` and `tests/test_bakeoff.py:1524-1626` leave direct `dict`-content / `_CodexTurnParser.on_stdout_line` calls and bake-off error-branch lifecycle telemetry lighter than happy-path coverage.

---

## 4. [ADAPTER_NOTES.md](ADAPTER_NOTES.md) Audit

- **Aligned (`0` Blockers, `0` Majors):**
  - **`agy` (`1.5.31`, `ADAPTER_NOTES.md:30-70`):** 20-to-8 family matrix, `Fetching available models...` stderr behavior, `--model`/`--effort` conflict & per-family validation messages, and `init`/`step_update`/`result` telemetry schemas match `src/rika/adapters/agy.py` and `src/rika/settings.py`. *(Minor carried-forward doc nit: `ADAPTER_NOTES.md:69` still reads `agy.exe --help (1.5.30)` under the `1.5.31` section.)*
  - **`codex` (`codex-cli 0.177.4`, `ADAPTER_NOTES.md:72-104`):** `thread.started`, `turn.started`, `item.started`, `item.completed`, `turn.completed` JSONL events, `-m` / `model_reasoning_effort` flags, and `reported_model=None` match `src/rika/adapters/codex.py`.
  - **`claude` (`2.1.346`, `ADAPTER_NOTES.md:106-120`):** Unauthenticated host status (`NEEDS_USER_AUTH`), `--model`/`--effort` enums, `sonnet`/`opus`/`fable` aliases, and conservative non-stream `assistant`/`result` mappings match `src/rika/adapters/claude.py`.
  - **Rate-Limit / Auth / Timeout Classification (`ADAPTER_NOTES.md:124-129`):** Matches `src/rika/adapters/base.py`.

---

## 5. Documented Wave 6 SDD Rulings

1. Wave 6 executed directly on `main` from `87f201a` per user instruction (`87f201a..3116e61`).
2. SDD workspace artifacts/briefs generated via UTF-8 Python helpers due to Windows Git Bash sandbox `0xC0000022` errors.
3. Task 2 test token uses `"sk-bad-1234"` (`tests/test_settings.py:294`) rather than relaxing `blackboard._TOKEN_PREFIX_RE` (`sk-[A-Za-z0-9_-]{4,}`).
4. `update_agent_settings()` runs per-model capability and `agy` suffix guards only when `model is not _UNSET or effort is not _UNSET`, preserving `enabled=False` toggles on misconfigured legacy TOMLs (`src/rika/settings.py:594-609`).
5. `tests/test_settings.py:300-319` scopes `resolve_binary` stub to `(agy, agy_bin)` so `load_config()` `_default_agents()` merge semantics stay intact.
