# Design Document — Wave 6 (Track A): Cyber-Dojo UI Studio, Structured Live Telemetry & Model Discovery Ergonomics

**Date:** 2026-12-16  
**Status:** Approved — Ready for Wave 6 Execution (0 Blockers — Builder Check & 4-Persona EGM Verified)  
**Target Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4)  
**Verified CLI Reference:** [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md)

---

## 1. Intent & Why

Live browser testing of `rika ui` (`v0.3.0`) on an active project surfaced four concrete UX/correctness issues plus three bugs visible in real screenshots:

1. **Slow `Detect Models` & `agy` Model/Effort Mismatch (`agy.py`, `config.py`, `settings.py`, `ui_server.py`):**
   - Model discovery results live only in per-process memory in `ui_server.py`, so opening `rika ui` requires re-running live CLI probes (`agy models`, `codex doctor --json`).
   - `agy.exe models` prints `Fetching available models...` to `stderr`, which `AgyAdapter` copies verbatim into `AgentDiscoveryResult.detail` and `app.js` renders as `discovery: Fetching available models...` inside the agent card even after discovery succeeds.
   - `agy.exe models` returns 20 effort-suffixed/variant rows (`gemini-4-neon-low`, `gemini-4-neon-xhigh`, `gemini-pro-orchestrator`, etc.). Live CLI verification (`2026-12-16` in `ADAPTER_NOTES.md`) confirmed that passing `--model gemini-4-neon-low --effort high` fails (`conflicts with --effort=high`), `--model gemini-4-neon --effort max` fails (`available: low, medium, high, xhigh`), `--model gemini-4-carbon --effort xhigh` fails (`available: low, medium, high`), and `--model gemini-pro-orchestrator --effort max` fails (`--effort is not supported for model`). Yet Wave 5 exposes a flat `effort_options` tuple per adapter rather than per-model `supported_efforts`.
   - `app.js` renders model choices via `<datalist>`, which Chrome/Windows pops open as an unstyled, oversized OS list across the center of the viewport.
2. **Texty SSE Wall Instead of Live Visual Activity (`adapters/`, `queries.py`, `bakeoff.py`, `ui_server.py`, `static/`):**
   - Adapters already receive structured JSON events (`step_update`, `item.started`, `item.completed`, `result`), and `active_processes` tracks live turns/checks, but `StreamEvent` collapses output into `kind: "stdout"|"stderr"|"status"|"tool"` lines that render as a raw log wall in `LIVE SSE STREAM`.
3. **Buried `Phase Actions` & Empty Starter `# Brief` Trap (`static/index.html`, `blackboard.py`, `orchestrator.py`):**
   - In the 3-column layout, `Phase Actions` (including the `Council -> Task` input) starts below the fold under `Agent Roster`, and `init_blackboard()` seeds `.rika/BRIEF.md` with `# Brief\n\n` — which passes `not brief_md.strip()` in `_prepare_council_plan()`, letting users accidentally launch Round 1 against an empty `# Brief` placeholder.
4. **Dated Card Layout (`static/`):**
   - Users want an expressive, modern **Cyber-Dojo / Domain Expansion** workspace (zero-build vanilla CSS + inline SVG Mecha-Orb agent cards with animated data conduits in a Stage-First Cockpit layout) that keeps the task composer above the fold, animates live agent work states cleanly without shrinking SVG text on mobile, and respects reduced-motion / pause preferences.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
1. **Accurate `agy` Model-Family Deduplication & Per-Model Effort Validation:** Collapse `agy models` effort-suffixed entries into clean model families with exact discovered `supported_efforts`, strip benign `Fetching available models...` stderr noise, keep legacy suffixed `agy` model IDs backward-compatible, and validate per-model effort selections before persisting `.rika/config.toml`.
2. **Out-of-Tree Disk Model Cache (`model_cache.json`):** Persist non-secret model discovery results under `%LOCALAPPDATA%/rika/model_cache.json` (Windows) / `~/.cache/rika/model_cache.json` (POSIX) keyed by adapter and normalized resolved binary path with a 24h freshness TTL so `rika ui` loads discovered models instantly on startup while supporting explicit `Detect Models` refresh and non-blocking Stale-While-Revalidate (SWR).
3. **Structured Live Activity Telemetry & `is_running` Projection:** Extend `StreamEvent` with optional additive fields (`activity`, `detail`, `sub_activity`) derived strictly from CLI schemas verified in `ADAPTER_NOTES.md`, project read-only `is_running` / `active_command` from `active_processes` inside `collect_room_state()`, and isolate historical SSE replay from live stage animations.
4. **Placeholder `BRIEF.md` Guard:** Prevent accidental Round 1 council runs when `.rika/BRIEF.md` still contains only the starter `# Brief` stub and no task text is supplied.
5. **Stage-First Cyber-Dojo Web Studio:** Rebuild `src/rika/static/` with zero build step / zero external CDN calls: compact top command bar + clickable Agent Pills opening anchored searchable Model Picker Popovers (with per-model Effort Guard), above-the-fold Task Composer & Phase Bar, responsive Cyber-Dojo Stage (HTML+SVG Mecha-Orb cards with animated conduits), collapsible Raw SSE Console, Tabbed Workspace (`Artifacts | Bake-Off | Decisions | History | Brief`) paired with a persistent shared Inspector pane, and WCAG 2.2.2 Pause Motion toggle.

### Non-Goals (Out of Scope for Wave 6)
- **Lead Orchestrator & Bounded Swarm Execution Engine (`v0.5.0` / `v2.0`):** Task DAG decomposition, dynamic worker spawning, role assignment, `parent_agent` / `sub_orbs` telemetry schemas, and multi-shard swarm merge remain scoped to Wave 7 in [ROADMAP.md](../../ROADMAP.md) §4 (Wave 6 does not reserve speculative Swarm schemas).
- **Replacing Official CLI Adapters with Vendor Python SDKs:** Rika continues invoking unmodified `agy`, `codex`, and `claude` binaries over safe subprocess arrays; optional BYOK API-key adapters stay deferred (`ROADMAP.md` §5).
- **Frontend Build Pipelines or External Assets:** No Node/Vite/React/Tailwind bundle, no external CDN fonts/scripts/CSS, no Electron/Tauri wrappers.
- **SQLite Schema Changes or Mutating MCP Tools:** `.rika/state.sqlite` tables and `rika mcp` tool schemas/behavior remain unchanged in Wave 6.
- **Packaging Split (`rika[ui]`) or Rust Rewrite:** Tracked under Deferred Future Advancements in `ROADMAP.md` §5.

### Anti-Goals (Failure Modes to Explicitly Prevent)
- **Subprocesses Inside `GET /api/state` or `GET /api/stream`:** Live model discovery or health probes must never execute implicitly during state reads or 1 Hz SSE ticks.
- **Destroying Open Popovers/Drafts During 1 Hz SSE Updates:** Reconciling `#agent-list` pills and stage cards must happen strictly in place without detaching open popovers, search inputs, draft selections, or keyboard focus.
- **Unsafe DOM / CSP Regressions:** Zero `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `eval(`, `new Function`, inline `style=`, inline `on*=` attributes, or `setAttribute("style", ...)`; all dynamic SVG/DOM text uses `textContent`, `classList`, and SVG attributes.
- **Seizure / Motion Accessibility Violations:** No flashing > 3Hz; continuous animations must live inside `@media (prefers-reduced-motion: no-preference)` and pause cleanly via a visible `Pause Motion / Play Motion` button (without `aria-pressed`).
- **Breaking Legacy Configs, NDJSON Logs, or Existing Contract Tests:** Existing `.rika/config.toml` files using suffixed `agy` model IDs (e.g., `gemini-4-neon-low`), legacy NDJSON stream logs lacking `activity`/`detail`/`sub_activity`, `AgyAdapter.build_turn_argv()` tests, and existing `POST /api/models/discover` cache-miss assertions must continue working cleanly.

---

## 3. Constraints

- **Runtime & Dependencies:** Python `>=3.14` managed by `uv`, prebuilt binary wheels only (`--only-binary :all:`), **zero new Python runtime dependencies**. All static assets under `src/rika/static/` must ship cleanly in the built wheel.
- **UI Security & CSP Invariants:** Maintain `127.0.0.1` binding, `Host` header validation, single-use `/auth` cookie + bearer token, `Origin` + `Sec-Fetch-Site: same-origin` CSRF validation, strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on state/auth/SSE responses.
- **Static CSS/HTML/JS Contract Rules (`tests/test_ui_static.py`):**
  - `index.html`: Keep `<title>Rika Domain</title>`, `Rika Domain`, `Domain State`, `detect-models-btn`, `<link rel="stylesheet" href="/static/styles.css" />`, `<script src="/static/app.js" defer></script>`, and zero `style=` / `onclick=` / inline `<script>` / `<style>`.
  - `styles.css`: Keep `.stack-list`, `"grid"`, and `.hidden { display: none; }` as the **final** `display:` declaration in the entire stylesheet (all responsive `@media` `display:` overrides MUST appear strictly *before* `.hidden { display: none; }`).
  - `app.js`: Forbid `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `eval(`, `new Function`, `setAttribute("style"`, `document.write`, `javascript:`, and `element.style.*`; guard optional browser APIs (`document.createElementNS`, `document.body`, `window.matchMedia`, `el.focus`, `el.getBoundingClientRect`, `el.closest`) so lightweight Node `vm` test harnesses run cleanly.
  - Preserve existing DOM element IDs required by contract/Node `vm` tests (see §5.5).
- **Cache Containment:** Read/write `model_cache.json` strictly through `fs_safety.assert_contained_dir`, `fs_safety.assert_contained_file`, `queries.read_contained_text`, and `fs_safety.atomic_write_text` under the out-of-tree Rika cache directory (never creating directories on read-only paths, and never swallowing `SymlinkEscapeError` under broad `OSError` handlers).
- **Motion & Popover Standards (Modern Web Guidance):** Compositor-only animations (`transform`, `opacity`), reduced-motion opt-in (`@media (prefers-reduced-motion: no-preference)`), visible Pause/Play button, and anchored popovers with keyboard `Escape` + outside-click dismissal + focus restoration (using zero external CDN scripts/polyfills to uphold `default-src 'self'`).

---

## 4. Approaches Considered & Decision

| Approach | Summary | Tradeoffs | Verdict |
| :--- | :--- | :--- | :--- |
| **Approach 1: Structured Activity Telemetry + Out-of-Tree Disk Model Cache + Stage-First Cyber-Dojo Studio** | Deduplicate `agy` model families & capture per-model `supported_efforts` in `AgyAdapter`/`settings.py`; persist redacted model cache in `%LOCALAPPDATA%/rika/model_cache.json` (`~/.cache/rika/model_cache.json`); add optional `activity`/`detail`/`sub_activity` to `StreamEvent` + `is_running` projection in `queries.py`; add placeholder `BRIEF.md` guard; rebuild `src/rika/static/` into Stage-First Cyber-Dojo (`Option A` / `Style A` / `Layout 1`). | Cleanly fixes slow discovery, `agy` effort errors, texty SSE, buried task composer, and UI polish while preserving SQLite schema, CLI/MCP APIs, and zero-build packaging. | **Selected** |
| **Approach 2: Frontend-Only Skin (JS Log Scraping & Client-Side Dedup)** | Keep backend unchanged; infer activities via regex in `app.js` and parse `agy` model suffixes in JS only. | Smaller Python diff, but brittle string scraping, zero disk cache persistence across restarts, and API saves still allow invalid `agy` model+effort combinations. | Rejected |
| **Approach 3: Per-Repo SQLite Telemetry Table + Startup CLI Auto-Probe** | Persist discovered model catalogs inside each repo's `.rika/state.sqlite` and spawn discovery subprocesses automatically when `rika ui` boots. | Pollutes per-repo domain DBs with global CLI catalogs and triggers slow surprise CLI spawns on every `rika ui` launch. | Rejected |

---

## 5. Decided Technical Design

### 5.1 Per-Model Effort Capabilities & `agy` Model Family Deduplication (`adapters/`, `config.py`, `settings.py`)

1. **`ModelOption` Extension (`src/rika/adapters/base.py`):**
   - Extend `ModelOption(BaseModel)` with one additive optional field:
     - `supported_efforts: list[str] | None = None`
       - `None`: model capability unknown / use adapter-level default enum (`get_supported_efforts(adapter)`).
       - `[]`: model explicitly rejects `--effort` overrides (`auto only`).
       - non-empty `list[str]`: exact supported reasoning tiers in canonical order.
   - Keeping `ModelOption(id, label)` defaulting `supported_efforts=None` preserves equality with existing adapter tests on unlabeled rows (e.g., `tests/test_adapters.py:1016`). UI grouping pills (`Default`, `Gemini`, `Claude`, `Orchestrator`, `Codex`, `Other`) are derived in `app.js` from `id`/`label` rather than adding presentation fields to Pydantic.

2. **`AgyAdapter` Model Family Parsing & Noise Filtering (`src/rika/adapters/agy.py`):**
   - **Stderr Noise Filter:** When `out.exit_code == 0 and not out.timed_out`, split `out.stderr` across `\r` and `\n` and drop benign progress lines matching `(?i)^fetching available models(?:\.{1,3}|…)?$` before populating `AgentDiscoveryResult.detail`. Non-zero exits preserve redacted `stderr`.
   - **Canonical Family Collapse:**
     - Define `_AGY_EFFORT_ORDER = ("none", "low", "medium", "high", "xhigh", "max")`.
     - For each valid `(raw_id, raw_label)` line:
       - Check if `raw_id` ends with `-{tier}` (for `tier in _AGY_EFFORT_ORDER`) **and** `raw_label` ends with `({tier})` case-insensitively (e.g., `gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)` -> `base_id = "gemini-4-neon"`, `base_label = "Gemini 4 Neon"`, `tier = "xhigh"`).
       - Rows not matching *both* ID suffix and label `(Tier)` remain uncollapsed (`gemini-pro-orchestrator-neon` / `Orchestrator (Neon)` and `gemini-pro-orchestrator-argon` / `Orchestrator (Argon)` stay distinct models; unlabeled rows like `gemini-4-carbon-low\tFirst Label` stay untouched with `supported_efforts=None`).
       - When collapsed rows exist under `base_id` (including if `agy models` also outputs an unsuffixed `base_id` row), merge into one `ModelOption` keeping the first seen `base_label` and sorting collected tiers by `_AGY_EFFORT_ORDER`.
       - For uncollapsed rows: if `"orchestrator"` appears in `id.lower()` or `label.lower()`, set `supported_efforts=[]`; otherwise leave `supported_efforts=None` so unknown/custom models are not falsely locked out of `--effort`.
       - Preserve discovery appearance order across families.

3. **Legacy Suffixed `agy` Model Compatibility & Save Validation (`src/rika/config.py`, `src/rika/settings.py`, `src/rika/adapters/agy.py`):**
   - Add helper `extract_agy_model_effort_suffix(model: str) -> tuple[str, str] | None` in `src/rika/config.py`: matches `^(.+)-(none|low|medium|high|xhigh|max)$` (case-insensitive on tier) and returns `(base_id, tier.lower())`.
   - **Preserve `AgentProfileConfig` & `AgyAdapter.build_turn_argv()` Backward Compatibility:**
     - Do **not** alter `AgyAdapter.build_turn_argv()` (verified in `ADAPTER_NOTES.md:48` and `tests/test_adapters.py:889` that matching `--model gemini-4-carbon-low --effort low` works cleanly).
     - Do **not** reject existing Wave 5 `.rika/config.toml` files inside `load_config()`; enforce the conflict and capability guards inside `settings.update_agent_settings()` so users can always open `rika status` / `rika ui` and fix legacy configs.
   - **Pre-Save Per-Model Validation in `settings.update_agent_settings()`:**
     - After Pydantic `AgentProfileConfig` validation, inspect `read_cached_domain_models()` **without spawning any subprocess** to look up any **fresh** (non-stale, matching binary metadata) catalog entry for `(updated_profile.adapter, resolved_prefix)` (`fresh_catalog = None` when missing, empty, or stale):
       1. **Catalog-First Exact Lookup (when `fresh_catalog` is present):** Check `opt.id == updated_profile.model`. If found (so legitimate future models ending in `-max` are never misread as suffixed aliases):
          - If `updated_profile.effort` is non-empty and `opt.supported_efforts is not None`:
            - Reject `opt.supported_efforts == []` (`ValueError`: does not support `--effort`).
            - Reject `updated_profile.effort not in opt.supported_efforts` (`ValueError` listing exact allowed options).
       2. **Else if `updated_profile.adapter.strip().lower() == "agy"` (runs EVEN when `model_cache.json` is missing, empty, or stale):** Check `suffix_info = extract_agy_model_effort_suffix(updated_profile.model)`:
          - If `suffix_info` is present (`(base_id, implied_tier)`):
            - **Unconditional Conflict Check:** If `updated_profile.effort` is non-empty and `updated_profile.effort != implied_tier`, raise `ValueError` explaining the suffix conflict and recommending `base_id` + chosen tier — regardless of whether `model_cache.json` exists or is stale.
            - **Fresh Capability Check:** If `fresh_catalog` contains `base_opt` matching `base_id` with `base_opt.supported_efforts is not None`, validate `implied_tier` against `base_opt.supported_efforts` **unconditionally (even when `updated_profile.effort == ""`!)** — preventing invalid legacy variants like `gemini-4-carbon-xhigh` or `gemini-pro-orchestrator-low` from passing with blank effort.
       3. **Custom / Uncached Models:** When no fresh catalog entry resolves a model-specific capability, adapter-level `get_supported_efforts(adapter)` remains the fallback validation rule (alongside the unconditional `agy` suffix conflict check above).
     - *(Adaptive Runtime Learning)*: When `AgyAdapter` fails with `--effort is not supported for model` or `has no "<tier>" effort (available: ...)`, `orchestrator.py`/`bakeoff.py` can optionally keep surfacing the redacted CLI error cleanly while Wave 6 pre-seeds known capabilities from `agy models` discovery.

4. **Codex & Claude `ModelOption` Enrichment (`codex.py`, `claude.py`):**
   - `CodexAdapter`: `supported_efforts=list(get_supported_efforts("codex"))` on discovered `ModelOption`s.
   - `ClaudeAdapter`: `supported_efforts=list(get_supported_efforts("claude"))` on its verified alias `ModelOption`s (`sonnet`, `opus`, `fable`).

---

### 5.2 Out-of-Tree Disk Model Discovery Cache & Shared Queries (`blackboard.py`, `queries.py`, `settings.py`, `ui_server.py`)

1. **Shared Domain Config Helper (`src/rika/queries.py`):**
   - Extract `prepare_domain_config(repo_root: Path) -> tuple[Path, Path, Path, Path, RikaConfig]` (validating `.rika/`, `state.sqlite`, and loading `load_optional_config`) so `settings.py`, `ui_server.py`, and `queries.py` share one containment pipeline instead of repeating 4 copies.

2. **Cache Path, Keying & Safe Persistence (`src/rika/blackboard.py`, `src/rika/settings.py`):**
   - Add `get_model_cache_path() -> Path` in `src/rika/blackboard.py`:
     - Anchor directory: `cache_dir = _default_cache_root() / "rika"`
     - Target file: `cache_dir / "model_cache.json"`
   - **Unified Fingerprint (`compute_discovery_fingerprint` in `src/rika/settings.py`):**
     - Return `tuple((name, prof.adapter, prof.binary, tuple(resolve_adapter_binary(prof) or ())) for name, prof in cfg.agents.items())` (using `adapters.base.resolve_adapter_binary` to honor test monkeypatches while staying invariant under `enabled`/`model`/`effort` changes and detecting CLI installs/removals on `PATH`).
   - **Collision-Free Entry Key & Binary Freshness:**
     - `compute_binary_cache_key(adapter: str, prefix: list[str]) -> str`: SHA-256 hex digest of canonical JSON `[adapter.strip().lower(), [os.path.normcase(os.path.realpath(tok)) for tok in prefix]]` (eliminating `|` or space delimiter collisions).
     - Record executable `(binary_mtime_ns, binary_size)` for `prefix[-1]` when stat-able so in-place CLI upgrades automatically mark stale.
     - Persist entries **only** when `prefix` is resolved and `result.available is True` (transient errors or missing binaries are never persisted to disk).
   - **Disk Schema (`version = 1`):**
     ```json
     {
       "version": 1,
       "entries": {
         "<sha256_hex>": {
           "adapter": "agy",
           "binary_mtime_ns": 1734300000000000000,
           "binary_size": 12345678,
           "discovered_at": "2026-12-16T00:00:00Z",
           "result": {
             "adapter": "agy",
             "available": true,
             "default_model": null,
             "models": [{ "id": "gemini-4-neon", "label": "Gemini 4 Neon", "supported_efforts": ["low", "medium", "high", "xhigh"] }],
             "detail": ""
           }
         }
       }
     }
     ```
     - On load, re-validate every model via `_validate_discovered_model_id()`, filter `supported_efforts` against `get_supported_efforts(adapter)` (normalizing to `None` if filtering a **non-empty** list reduces it to `[]`, while preserving explicit `[]` such as `gemini-pro-orchestrator`), redact all strings via `redact_secrets()`, and inject the repo's `agent_name` when constructing `AgentDiscoveryResult`.
   - **Containment, Concurrency & Corrupt-File Rules:**
     - `_MODEL_CACHE_TTL_SEC = 86400` (24h; unparseable/future timestamps treated as stale).
     - **Read Path (`read_cached_domain_models`, `update_agent_settings`):** Never creates directories! Calls `fs_safety.assert_contained_dir(cache_dir, cache_root, missing_is_ok=True)` first -> if `None`, returns empty cache; otherwise calls `queries.read_contained_text(cache_file, real_cache_dir, missing_is_ok=True, redact=False)`. Always re-raises `SymlinkEscapeError` / `ForbiddenPathError` **before** fail-open `except (OSError, ValueError, json.JSONDecodeError, ValidationError, InvalidQueryParamError)`.
     - **Write Path (under `_MODEL_CACHE_LOCK` + sibling file lock `.model_cache.lock` via `msvcrt`/`fcntl` with bounded Windows retry on sharing violations):** Calls `assert_contained_dir(cache_dir, cache_root, missing_is_ok=True)` -> `cache_dir.mkdir(parents=True, exist_ok=True)` -> `assert_contained_dir(cache_dir, cache_root, missing_is_ok=False)` -> validate `assert_contained_file(lock_file, cache_dir, missing_is_ok=True)` and `assert_contained_file(cache_file, cache_dir, missing_is_ok=True)` -> acquire byte-range lock (`>= 1` byte, e.g., byte `0` via `msvcrt.locking` on Windows / `fcntl.flock` on POSIX) -> read-merge-write by `entry_key` (keeping newer `discovered_at`) -> `atomic_write_text`.

3. **`discover_domain_models()` & `POST /api/models/discover` Semantics (`settings.py`, `ui_server.py`):**
   - Deduplicate concurrent CLI probes in `discover_domain_models()` when multiple configured agent profiles share the same `(adapter, binary_cache_key)`, then fan results back out under each repo `agent_name` and persist `available=True` entries to `model_cache.json`.
   - Maintain per-`create_ui_app` immutable `cached_discovery = (fp, payload, expires_monotonic)` in `ui_server.py`: live `discover_domain_models()` probes set `expires_monotonic = time.monotonic() + _MODEL_CACHE_TTL_SEC` (preserving mocked `discovered_at` strings in `tests/test_ui_server.py`), whereas disk-cache promotions cap TTL via `expires_monotonic = time.monotonic() + min(float(_MODEL_CACHE_TTL_SEC), remaining_disk_ttl)` (computing `remaining_disk_ttl` from the oldest cached enabled agent entry, falling back to matched entries only if zero agents are enabled) so disk entries never outlive their original 24h TTL in memory.
   - **`cache_only=True`:**
     - Check session memory cache first (lock-free, if `fp` matches and `time.monotonic() < expires_monotonic`) -> returns `{**payload, "cached": True, "stale": False}`.
     - Else run `settings.read_cached_domain_models(resolved_repo)` via `anyio.to_thread.run_sync`:
       - **Full miss** (`0` cached entries match): return exact `{"cached": False, "discovered_at": None, "agents": None}` (preserving strict backward compatibility with `tests/test_ui_server.py:1692, 1832`!).
       - **Disk hit (full or partial):** return `{"cached": True, "stale": bool, "discovered_at": oldest_ts, "agents": matched_agents_dict}` (omitting uncached agents from `agents` instead of synthesizing fake `available: False` errors; `stale = True` if any cached enabled agent entry is older than `86400s` or its binary metadata changed, OR if any enabled agent **with an installed binary on host** (`rika.adapters.base.resolve_adapter_binary(prof) is not None` — preserving Windows `agy.exe` auto-discovery while preventing uninstalled CLIs from looping startup SWR probes) is uncached).
   - **`refresh=False`:**
     - Under `discovery_lock`: if fresh session memory cache hits (`fp` matches and `time.monotonic() < expires_monotonic`), return `{**payload, "cached": True, "stale": False}`; else check disk cache (`read_cached_domain_models`) — if `cached` and `not stale`, populate memory cache (with `expires_monotonic` capped by `remaining_disk_ttl`) and return `{**disk_payload, "cached": True, "stale": False}` (0 subprocesses!); else probe live via `discover_domain_models()`, update memory (with TOCTOU `fp_before == fp_after` check), and return `{**fresh_payload, "cached": False, "stale": False}`.
   - **`refresh=True`:**
     - Under `discovery_lock`: force `discover_domain_models()`, update memory (with TOCTOU check), and return `{**fresh_payload, "cached": False, "stale": False}`.

---

### 5.3 Structured Live Activity Telemetry & Read-Only `is_running` (`adapters/`, `queries.py`, `bakeoff.py`, `ui_server.py`)

1. **Additive `StreamEvent` Contract (`src/rika/adapters/base.py`):**
   - `ActivityState = Literal["idle", "thinking", "reading", "coding", "testing", "validating", "waiting", "retrying", "cooldown", "done", "error"]`
   - Extend `StreamEvent(BaseModel)` with optional fields validated & redacted **before** truncation in a Pydantic validator (`detail[:120]`, `sub_activity[:32]`):
     - `activity: ActivityState | None = None`
     - `detail: str | None = None`
     - `sub_activity: str | None = None`
   - **Single-Writer Stream Guarantee & Parser Backward Compatibility:**
     - Keep `CliAdapterBase.run_turn()` as the **sole** writer to `<staging_dir>/streams/<run>_<agent>.ndjson` during active turns (no concurrent dual-writer appends from `orchestrator.py`!).
     - Keep `TurnOutputParser.on_stdout_line()` returning legacy 2-tuples `(kind, text)` for existing fake/contract parsers, and allow adapters to expose optional `on_stdout_events(line, *, mode=...) -> list[tuple[kind, text, activity, detail, sub_activity]]` (wrapped by `CliAdapterBase` with fallback to `on_stdout_line()`).

2. **Strictly Verified Adapter Telemetry Mappings (Documented in `ADAPTER_NOTES.md`):**
   - **`AgyAdapter` (`src/rika/adapters/agy.py`):**
     - `init` -> `activity="thinking"`, `detail="Session initialized"`, `sub_activity="init"`
     - `step_update` with `step_type == "tool"`: inspect `tool_name` (`su.get("tool_name")`):
       - `read_file`, `view_file`, `list_dir`, `grep_search`, `find_by_name`, `read_url_content` -> `activity="reading"`, `sub_activity=tool_name`
       - `write_file`, `write_to_file`, `edit_file`, `replace_file_content`, `multi_replace_file_content` -> `activity="coding"`, `sub_activity="edit"`
       - `run_command`, `command_status`, `send_command_input` -> `activity="testing"`, `sub_activity="cmd"`
       - any other tool name -> `activity="thinking"`, `sub_activity=tool_name[:32]`
     - `step_update` with `step_type == "agent_response"` (`text_delta`) -> `activity="coding"` if `mode == "WORKTREE_WRITE"` else `"thinking"`, `detail="Drafting output"`
     - `result` (`status="SUCCESS"` vs error) -> `"done"` / `"error"`
   - **`CodexAdapter` (`src/rika/adapters/codex.py`):**
     - `thread.started` / `turn.started` -> `activity="thinking"`, `detail="Turn started"`
     - `item.started` / `item.completed`:
       - `item.type == "agent_message"` -> `activity="coding"` if `mode == "WORKTREE_WRITE"` else `"thinking"`
       - `item.type == "command_execution"` -> `activity="reading"` if `mode == "READ_ONLY"` else `"testing"`, `sub_activity="exec"` (zero fragile regex parsing on command text!)
       - any other `item.type` -> `activity="reading"`, `sub_activity=item.type[:32]`
     - `turn.completed` -> `activity="done"`
     - `error` / `turn.failed` -> `activity="error"`
   - **`ClaudeAdapter` (`src/rika/adapters/claude.py`):**
     - Because `ClaudeAdapter` uses non-streaming `--output-format json` (`NEEDS_USER_AUTH`), keep mappings strictly to verified `assistant` text (`"thinking"`) and `result` (`"done"` / `"error"`) without guessing `tool_use` blocks until live `stream-json --verbose` is verified.
   - **Sequential Bake-Off Lifecycle Events (`src/rika/bakeoff.py` + `adapters/base.py`):**
     - Extract one small `append_stream_event(stream_log_path, event, on_event=None)` helper in `adapters/base.py`.
     - `bakeoff.py` invokes it sequentially strictly *before* `run_turn()` (`bootstrap_cmd` -> `validating` / `error`; authoring start -> `coding`) and *after* `run_turn()` finishes (`diff` -> `validating`; `lint_cmd` -> `validating`; `test_cmd` -> `testing`; final -> `done` / `error`).

3. **Read-Only `is_running` Projection (`queries.py`) & Replay-Safe SSE (`ui_server.py`):**
   - **`collect_room_state()` (`src/rika/queries.py`):** Query `active_processes` (`SELECT pid, process_create_time, agent_name, command, started_at FROM active_processes WHERE room_id = ? ORDER BY started_at DESC, pid DESC`) inside the existing `ReadOnlyDatabase.snapshot()`, verifying live PIDs via `db._is_process_alive(int(pid), process_create_time)` before treating a row as running, to attach additive `is_running: bool` and `active_command: str | None` onto each `agents[*]` item (zero SQLite schema changes; `read_room_summary` and `read_hot_context` remain completely unchanged).
   - **`ui_server.py` Stream Hardening & Replay Tagging:**
     - In `_read_new_stream_lines()`, if `is_link_or_junction(streams_dir)` is `True` or `streams_dir` resolves outside staging via `os.path.normcase` containment, clear tracked offsets/partials and return `[]` safely without crashing the SSE generator.
     - Enumerate `streams_dir/*.ndjson` skipping any `is_link_or_junction(p)` / symlink entries, wrapping `p.stat()` in `try/except OSError: continue`, and sorting ascending by `(st_mtime, name)` (avoiding alphabetical out-of-order replay across `bakeoff_*`/`council_*`/`critique_*`).
     - In `_redact_stream_line()`, verify `isinstance(val, str)` for `activity`/`detail`/`sub_activity`, redact **before** truncating (`detail[:120]`, `sub_activity[:32]`), and always emit explicit `"replay": bool` (`True` on initial backlog reads during `flush_partials=once_mode` connect burst, `False` on live tailing lines).

---

### 5.4 Placeholder `BRIEF.md` Guard (`blackboard.py`, `orchestrator.py`, `static/app.js`)

- Export `STARTER_BRIEF = "# Brief\n\n"` and `is_placeholder_brief(text: str) -> bool` in `src/rika/blackboard.py`:
  - `init_blackboard()` uses `STARTER_BRIEF`.
  - `is_placeholder_brief(text)` strips UTF-8 BOM (`text.lstrip("\ufeff").strip()`) and returns `True` if empty or matching `re.fullmatch(r"#+\s*brief\s*:?", cleaned, re.IGNORECASE)`.
- `orchestrator._prepare_council_plan()` rejects `is_placeholder_brief(task)` (when `task is not None`) and `is_placeholder_brief(brief_md)` (when `task is None`) with `OrchestrationError`.
- `app.js` updates `renderBrief()` to display `"No brief loaded."` when `is_placeholder_brief(brief_md)` is true, labels `#council-task` clearly (`Task prompt` instead of `(optional)`), and before posting `/api/council` with empty `#council-task` when `lastSnapshot` is null or placeholder, awaits a `fetchState()` re-check so external edits to `BRIEF.md` within the `<1s` SSE poll window are respected while still blocking empty submissions cleanly!

---

### 5.5 Stage-First Cyber-Dojo Web Studio (`src/rika/static/index.html`, `styles.css`, `app.js`)

1. **Layout 1 — Stage-First Cockpit Structure (`index.html`, `styles.css`):**
   - **Top Command Bar:** `<h1 class="topbar-title">Rika Domain</h1>`, `#room-name-badge`, compact **Domain State** strip (`<h2>Domain State</h2>` + `#room-phase`, `#room-status`, `#room-round`, `#room-decisions-rev`, `#room-quorum`), `#sse-badge`, `#heartbeat-meta`, `<button id="motion-toggle-btn" type="button">Pause Motion</button>` (no `aria-pressed`), and `<button id="refresh-state-btn" type="button">Refresh</button>`.
   - **Agent Pill Strip (`#agent-list`) & Anchored Searchable Model Picker Popover:**
     - Header: `Agent Roster` + `#detect-models-btn` + cache freshness pill (displaying discovered age/stale state — never hardcoded latency).
     - `#agent-list` wraps cleanly (`flex-wrap: wrap; overflow: visible;`). All toggled `display:` rules (`.agent-popover`, `.tab-panel`, `.decisions-md-view` / `.code-block` — never an `#decisions-md-view` ID selector!) stay at single-class specificity (`0,1,0`) placed strictly **before** `.hidden { display: none; }` in `styles.css`. Clicking **Configure** on any agent pill (hidden when `agent.configurable === false`) opens an anchored `.agent-popover` beneath that pill (applying `.popover-align-end` via bounded `getBoundingClientRect` check when near the right viewport edge, and centered modal sheet under `@media (max-width: 640px)` placed **before** `.hidden { display: none; }`):
       - `Enabled` checkbox
       - **Anchored Searchable Model Picker:** trigger button opening a compact nested dropdown with instant text search input, grouped model options resolved in exact precedence order (`Default`, `Orchestrator`, `Claude`, `Gemini`, `Codex`, `Other` — so e.g. `gemini-pro-orchestrator` lands under `Orchestrator`, not `Gemini`), per-model effort capability badge (`effort ok` vs `auto only`), and `"Use custom model: ..."` option. Option click/selection handlers call `event.stopPropagation()` **before** clearing/re-rendering dropdown DOM nodes so detached option targets never trigger the document outside-click handler and close the Configure popover.
       - **Effort Guard (`<select>`):** Populated from selected model's `supported_efforts` (falling back to `agent.effort_options` when `null`/`undefined`). Switching to a model with `supported_efforts: []` immediately resets `effortSelect.value = ""` and `draft.effort = ""` and disables `<select>` with `"CLI auto only"`; switching to a model whose non-empty `supported_efforts` omits the current draft effort keeps `<select>` enabled and resets `effortSelect.value = ""` and `draft.effort = ""` so Save never sends a stale invalid effort (`400`). Normalizes legacy suffixed `agy` `configured_model` entries matching a collapsed family in the editor UI.
       - `Save` and `Cancel` buttons: `Escape` closes the model picker dropdown first (returning focus to its trigger), then `Escape` closes the Configure popover; outside-click is ignored while `savingAgents[name]` is `true`.
   - **Above-the-Fold Task Composer & Phase Command Strip:**
     - Sits immediately above the Cyber-Dojo Stage so `#council-form` / `#council-task` and all phase action controls (`#critique-form`, `#retry-form`, `#bakeoff-form`, `#clean-form`) are immediately visible on desktop without scrolling.
   - **Hero Style A Cyber-Dojo Stage (`#cyber-dojo-stage`) + Collapsible Raw SSE Console:**
     - Built via a `deriveStageModel(snapshot, liveActivity)` projection function into an **adaptive HTML+SVG layout** (guaranteeing `>=12px` readable text on `390×844` mobile viewports and cleanly wrapping `N` custom agents):
       - `Task Brief` card -> subtle desktop energy conduit connectors -> responsive CSS Grid of **Agent Cyber-Dojo Cards** -> `Delta / Gate` card.
       - Each Agent Card contains an individual `<svg class="mecha-orb-svg" viewBox="0 0 120 120">` with static outer positioning `<g>` and inner animated `<g class="rika-anim ...">` (`transform-box: fill-box; transform-origin: center;`) plus crisp HTML `textContent` header, **live Activity Ticker (`>=12px`)**, and `sub_activity` badge.
       - Animations activate strictly inside `@media (prefers-reduced-motion: no-preference)` on active work states (`thinking`, `reading`, `coding`, `testing`, `validating`, `retrying`) and pause smoothly in place under `body.motion-paused .rika-anim { animation-play-state: paused; }`.
     - **Collapsible Raw SSE Console (`<details id="sse-console-details">`):** Collapsed by default underneath the stage; contains `#sse-stream-feed` and `#clear-stream-btn`.
   - **Tabbed Workspace + Persistent Shared Inspector:**
     - Accessible ARIA tablist (`role="tablist"`, `role="tab"`, `role="tabpanel"` with `.hidden` toggling — never detaching nodes!) for **Artifacts** (`#artifacts-list`), **Bake-Off** (`#worktrees-list`), **Decisions** (`#decisions-list`, `#decisions-md-view`, `#toggle-decisions-view-btn`, `#lock-form`), **History** (`#rounds-list`, `#events-list`), and **Brief** (`#brief-content`).
     - Shared **Inspector** (`#inspector-title`, `#inspector-output`, `#inspector-clear-btn`) stays **persistently visible** beside/below the tablist so clicking artifacts or bake-off diffs updates `#inspector-output` without hiding or yanking the active tab.

2. **Preserved DOM IDs (`tests/test_ui_static.py`):**
   - Preserve every ID expected by existing tests: `action-feedback`, `sse-badge`, `room-name-badge`, `room-phase`, `room-status`, `room-round`, `room-decisions-rev`, `room-quorum`, `agent-list`, `decisions-list`, `decisions-md-view`, `rounds-list`, `brief-content`, `artifacts-list`, `worktrees-list`, `events-list`, `sse-stream-feed`, `heartbeat-meta`, `inspector-title`, `inspector-output`, `detect-models-btn`, `refresh-state-btn`, `toggle-decisions-view-btn`, `clear-stream-btn`, `inspector-clear-btn`, `council-form`, `council-task`, `council-allow-partial`, `critique-form`, `critique-fresh`, `critique-allow-partial`, `retry-form`, `retry-force`, `bakeoff-form`, `bakeoff-spec`, `bakeoff-allow-dirty`, `clean-form`, `clean-all`, `lock-form`, `lock-title`, `lock-body`, `lock-supersedes`, `lock-submit-btn`.

3. **In-Place SSE Reconciliation & SWR (`app.js`):**
   - Preserve `openEditors`, `editorDrafts`, `savingAgents`, open model dropdown, and search input across 1 Hz `snapshot` events.
   - Track `swrInFlight` and a monotonic `discoverySeq` counter separately from manual `discoverInFlight` (`#detect-models-btn` stays clickable during silent background SWR, and an interactive `refresh: true` request always supersedes earlier SWR responses via `discoverySeq`). On `DOMContentLoaded`, fire `{cache_only: true}`; if `data.cached && data.stale`, fire one non-blocking `{refresh: false}` background SWR call.
   - Ignore `"replay": true` stream events for active animations when `!isAgentActive(agent, state)`. While `agent.is_running === true` (falling back to `room.status === "RUNNING"` when `is_running === undefined`), 1 Hz snapshots update coarse phase metadata without downgrading active `stream` animations (`thinking`/`reading`/`coding`/`testing`/`validating`/`retrying`/`waiting`) back to `idle`; when `agent.is_running === false` or `room.status !== "RUNNING"`, snapshots deterministically settle orbs to `done` / `error` / `cooldown` / `idle` (no lingering `waiting`/`retrying` animations once idle).

---

### 5.6 HTTP & SSE API Contract Reference (`src/rika/ui_server.py`)

| Endpoint | Request | Response (`200` unless noted) |
| :--- | :--- | :--- |
| `GET /api/state` | — | `{"room": {...}, "quorum": {"min_quorum", "effective_quorum"}, "lease_active": bool, "brief_md": str, "decisions_md": str, "manifest_md": str, "decisions": [...], "agents": [{"name", "adapter", "enabled", "status", "turns", "cooldown_until", "last_error", "configured_model", "configured_effort", "reported_model", "configurable", "effort_options", "is_running", "active_command"}], "rounds": [...], "events": [...], "artifacts": [...], "worktrees": [...]}` |
| `GET /api/stream` | `?once=1` optional | `text/event-stream`: `event: snapshot` (initial + 1 Hz diffs), `event: stream` (`StreamEvent` JSON + `"replay": bool`), `event: heartbeat`, `event: error`. |
| `POST /api/models/discover` | `{"refresh": bool = false, "cache_only": bool = false}` (`both=true` -> `400`) | Full miss: `{"cached": false, "discovered_at": null, "agents": null}`. Hit/Live: `{"cached": bool, "stale": bool, "discovered_at": str, "agents": {agent_name: AgentDiscoveryResult}}`. `403` symlink escape, `404` uninitialized. |
| `POST /api/agents/{agent_name}` | At least one of `enabled: bool`, `model: str\|null`, `effort: str\|null` | `{"agent_name": str, "adapter": str, "enabled": bool, "configured_model": str\|null, "configured_effort": str\|null, "session_archived": bool}`. `400` validation/capability error, `403` symlink escape, `404` unknown agent/uninit, `409` `LeaseError`. |
| Phase & Inspector Actions | Existing `POST /api/{council,critique,retry,lock,bakeoff,clean}`, `GET /api/artifacts/{round}/{agent}`, `GET /api/worktrees/{id}/diff` | Unchanged Wave 2/3/5 contracts; mutating `POST` routes acquire the SQLite domain lease (`409` on `LeaseError`). |

---

## 6. What's Left to the Builder

- Exact Cyber-Dojo dark studio CSS palette variables, shadows, SVG geometry inside `<svg viewBox="0 0 120 120">`, conduit divider polish, and spacing tokens in `src/rika/static/styles.css` and `index.html`.
- Exact internal Python helper function decomposition and test fixture organization inside `tests/`.

---

## 7. Verification & Test Strategy

1. **Adapter & Config Tests (`tests/test_config.py`, `tests/test_adapters.py`):**
   - Preserve `tests/test_adapters.py:889` (`build_turn_argv` keeps `--effort`) and `:1016` (`ModelOption(id="gemini-4-carbon-low", label="First Label")` keeps `supported_efforts=None`).
   - New tests for `extract_agy_model_effort_suffix`, `AgyAdapter` 20-to-8 family collapsing (`supported_efforts=[]` on orchestrator, sorted tiers on Gemini/Claude families), `\r`/`…` stderr noise stripping on exit `0`, and verified `StreamEvent` `activity`/`detail`/`sub_activity` parsing across `AgyAdapter`, `CodexAdapter`, `ClaudeAdapter`, and legacy 2-tuple parser compatibility.
2. **Disk Model Cache & Settings Tests (`tests/test_blackboard.py`, `tests/test_settings.py`, `tests/test_ui_server.py`):**
   - Isolate `LOCALAPPDATA`/`XDG_CACHE_HOME` in `tests/test_settings.py` and `tests/test_ui_server.py` for hermetic cache runs.
   - Test `get_model_cache_path()` containment (`SymlinkEscapeError` -> `403`, zero `mkdir` on read paths), corrupt JSON fail-open, TTL & binary-mtime staleness, non-persistence of `available=False`, secret redaction/re-validation on load, probe deduplication on shared `(adapter, binary)`, and per-model `supported_efforts` + `agy` suffix validation in `update_agent_settings()` (including empty-effort invalid variants like `gemini-4-carbon-xhigh` and catalog-first `*-max` exemption).
   - Preserve `tests/test_ui_server.py:1667, 1692, 1738, 1832` assertions while adding tests for server-restart `model_cache.json` hits (`0` subprocesses) and SWR stale-cache responses.
3. **Orchestrator, Bakeoff, Queries & Replay Tests (`tests/test_queries.py`, `tests/test_orchestrator.py`, `tests/test_bakeoff.py`, `tests/test_ui_server.py`):**
   - `is_placeholder_brief()` BOM/heading checks rejecting `# Brief\n\n` in `run_council()` and `POST /api/council`.
   - `collect_room_state()` projecting `is_running` / `active_command` from `active_processes` (gated by `db._is_process_alive(int(pid), process_create_time)` so stale/dead PIDs return `is_running=False`), **plus updating `tests/test_queries.py` (`lines 838–854`)** so `read_room_summary()` and `read_hot_context()` keep asserting the unchanged 12 `expected_agent_keys` while `collect_room_state()` asserts `expected_agent_keys | {"is_running", "active_command"}`.
   - Sequential `bakeoff.py` lifecycle telemetry, `_redact_stream_line()` redact-before-truncate + type guards, mtime-ordered backlog `"replay": True` / live `"replay": False` tagging, and `streams_dir` junction check.
4. **Static UI, Security & Node VM Tests (`tests/test_ui_static.py`):**
   - All CSP, no-`innerHTML`, no-`element.style.*`, `.hidden` ordering, and `inspectorSeq` tests pass.
   - **Planned Test Harness & Migration Updates:** Expand `_NODE_MAKE_ELEMENT_JS`, `document`, and `window` mocks across **all three** Node VM harnesses in `tests/test_ui_static.py` (`lines 131–365`, `738–864`, and `1161–1352` — tracking `parentNode` in `appendChild`/`removeChild`, defaulting `stopPropagation() {}` and `target: el` in `dispatchEvent`, and adding `createElementNS`, `body`, `contains`, `removeAttribute`, `focus`, `getBoundingClientRect`, `closest`, `window.matchMedia`, `.list-item-meta` and button queries alongside existing `.stack-list` / `"grid"` assertions), and migrate the two Wave 5 `<datalist>`/`.agent-editor` Node VM tests (`lines 763–864`, `1191–1352`) to test the anchored searchable Model Picker Popover (including `event.stopPropagation()` inside-popover stability), per-model Effort Guard auto-reset, Pause Motion toggle, placeholder brief guard, replay-safe SSE activity rendering, `swrInFlight`/`discoverySeq` separation, and 1 Hz draft preservation.
5. **Packaging & Live Browser E2E Gate:**
   - `uv lock --check`, `uv build --wheel`, `uv run pytest -v -W error` (`0` warnings).
   - Live Chrome DevTools `browser` E2E on `rika ui` at desktop (`1280×800`) and mobile (`390×844`) verifying above-the-fold Task Composer, readable `>=12px` Stage text, anchored Model Picker Popover + `gemini-pro-orchestrator` effort lock, Pause Motion, persistent Inspector across tabs, `0` console/CSP errors, followed by `/egm:egm-drift-report`, `sonarqube` MCP, and `superpowers:requesting-code-review`.
