# Design Document — Wave 5: v1.x UI & Agent Ergonomics ("Rika Domain" & Model/Effort Controls)

**Date:** 2026-12-15  
**Status:** Approved (2026-12-15; 0 Blockers — Builder Check & 4-Persona EGM Verified)  
**Target Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.3)  
**Verified CLI Reference:** [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md)

---

## 1. Intent & Why

Following the `v0.1.0` end-to-end walkthrough and the `v0.2.0` interop release, Rika's core Blind Council, Bake-Off, Web UI, and MCP bridges are stable, but day-to-day ergonomics in `rika ui` and the CLI have four clear gaps captured in [ROADMAP.md](../../ROADMAP.md) §2:
1. User-facing copy still refers generically to a "Room" instead of **Rika Domain** (breaking cohesion with the Jujutsu Kaisen *Domain Expansion* metaphor established in the architecture spec).
2. Neither `rika status` nor `rika ui` surfaces what model or thinking depth (`effort`) an agent is running—and users cannot configure or toggle per-agent `model` / `effort` without hand-editing `.rika/config.toml`.
3. `doctor --smoke` hardcodes a `30s` turn timeout (`src/rika/adapters/base.py:315`), whereas live `agy 1.5.31` takes ~19.4s even warm (`ELAPSED_MS=19440`) and routinely exceeds `30s` on cold boots when global MCP servers initialize.
4. `rika ui` enables all phase buttons regardless of current phase (`INIT`, `COUNCIL`, `CRITIQUE`, `LOCKED`, `BAKEOFF`), inviting avoidable `400`/`409` errors during normal workflows, while 1 Hz SSE snapshot refreshes rebuild the Agent Roster DOM and clobber open inputs.

Wave 5 closes these gaps cleanly without disturbing `.rika/` schema stability, existing CLI/MCP contracts, or the 3-column vanilla HTML/CSS/JS UI layout.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
1. **Rika Domain User-Facing Branding:** Rebrand user-facing Web UI titles/labels, CLI output and non-SQLite error prose, MCP instructions/descriptions, `README.md`, and bundled `SKILL.md` from "Room" to **Rika Domain**, while strictly preserving SQLite `rooms`/`room_id` tables, TOML `[room]`, JSON key `"room"`, `"not initialized"` diagnostic substrings, and existing CLI command names for backward compatibility.
2. **Stage 1 — Model & Effort Visibility Across CLI, UI, and MCP:** Surface per-agent `configured_model`, `configured_effort`, and provenance-checked `reported_model` in `queries.py`, `rika ui`, `rika status`, `rika doctor`, and `rika mcp` (`rika_status` / `rika_hot_context`), backed by idempotent SQLite migrations and non-mutating `ReadOnlyDatabase` compatibility.
3. **Stage 2 — Interactive Per-Agent Model & Effort Overrides:** Support optional `model` and `effort` settings in `.rika/config.toml` wired to verified CLI flags (`agy`, `codex`, `claude`), edited interactively in `rika ui` via a lease-fenced `POST /api/agents/{agent_name}` endpoint, with zero-token on-demand `POST /api/models/discover` autocomplete cached in server memory (user-selected Option A / Approach 1).
4. **Session Continuity Safety:** Automatically invalidate/archive active `agent_sessions` whenever an agent's configured `model` or `effort` changes (via either `rika ui` or manual `.rika/config.toml` edits), preventing vendor session resume under mismatched model/effort settings.
5. **Cold-Boot Smoke Resilience & Phase-Aware UI Ergonomics:** Raise default smoke timeout to `room.smoke_timeout_sec = 90` (overridable via `rika doctor --smoke-timeout`), keep the existing 3-column `rika ui` layout, reconcile agent DOM elements in place across 1 Hz SSE refreshes so open drafts and focus survive, and reflect valid next phase actions via disabled/hint states without deadlocking after crashed external CLI runs.

### Non-Goals (Out of Scope for Wave 5)
- Redesigning the 3-column `rika ui` layout or introducing a frontend build pipeline (Node/Vite/React/TypeScript).
- Adding mutating MCP tools (`rika mcp` remains strictly read-only).
- Automatically validating `claude` live OAuth login (`NEEDS_USER_AUTH`) or onboarding SonarQube Cloud (both remain intentionally deferred).
- Preserving manual inline `# comments` inside `.rika/config.toml` when modified via `rika ui` (`tomli_w` deterministic serialization is the accepted single-source-of-truth tradeoff; unchanged no-op UI saves still short-circuit without touching disk).
- Adversarial Relay Mode (`Builder -> Reviewer -> Verifier`, tracked separately in [ROADMAP.md](../../ROADMAP.md) §3).

### Anti-Goals (Failure Modes to Explicitly Prevent)
- **Blocking `GET /api/state` or SSE ticks on CLI subprocesses:** Live model discovery (`agy models`, `codex doctor --json`) must never run implicitly inside `/api/state` or SSE polling.
- **CLI Flag Injection:** Untrusted `model` or `effort` strings (e.g., leading `-`, spaces, quotes, backslashes, `..`, control characters) must be rejected by strict Pydantic validation before TOML persistence or subprocess invocation.
- **Resuming Stale Sessions or Displaying Stale `reported_model`:** Switching `model`/`effort` back to CLI default or changing models (either via UI or manual `.rika/config.toml` edit) must neither resume a prior-model session nor continue displaying an obsolete `reported_model` or stale active-session turn count from an earlier config.
- **Breaking Pre-Existing `v0.1.0` / `v0.2.0` `.rika/` Workspaces:** `ReadOnlyDatabase` must read legacy `.rika/state.sqlite` files lacking new columns without attempting `ALTER TABLE` writes, and `Database` must auto-migrate legacy DBs safely and transactionally inside write transactions without poisoning state on rollback.
- **1 Hz SSE Form/Focus Loss & XSS:** Background SSE snapshots must never detach/destroy an open agent editor or inject unescaped vendor model names/labels via `innerHTML`.

---

## 3. Constraints

- **Runtime & Packaging:** Python `>=3.14` managed by `uv`, prebuilt binary wheels only (`--only-binary :all:`), **zero new runtime dependencies** (stdlib + existing `pydantic`, `tomli-w`, `typer`, `starlette`, `uvicorn`, `psutil`, `anyio`). All updated static/skill assets under `src/rika/` must ship cleanly inside the wheel.
- **Platform Parity:** Windows 11 (`CreateProcess`, Win32 Job Objects, `os.path.normcase` case-insensitive containment checks) and POSIX (Linux/macOS).
- **Zero-Hallucination Adapter Flags:** Every CLI flag (`--model`, `--effort`, `-m`, `--config model_reasoning_effort=...`), parser extraction, and zero-token discovery command (`agy models`, `codex doctor --json`) must match verified `--help` / live outputs in [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).
- **UI Security Invariants:** Retain `127.0.0.1` binding, `Host` verification, single-use `/auth` cookie + bearer auth, `Origin` + `Sec-Fetch-Site: same-origin` CSRF validation on all `POST` endpoints, strict CSP (`default-src 'self'`), symlink containment on `.rika/`, and `textContent`-only DOM rendering.
- **Single-Writer & Lease Fencing:** UI-triggered `.rika/config.toml` and session updates must acquire the SQLite room lease (`leases` table) and verify symlink containment before writing atomically (`temp + fsync + os.replace`).

---

## 4. Approaches Considered & Decision

| Approach | Summary | Tradeoffs | Verdict |
| :--- | :--- | :--- | :--- |
| **Approach 1: Config-First + Observed-Model Provenance + Lease-Fenced UI Config & Discovery** | Add `model`/`effort` to `[agents.*]` and `smoke_timeout_sec` to `[room]` in `.rika/config.toml`; add nullable `agent_health.{reported_model,reported_for_model,reported_for_effort}` + `agent_sessions.{model,effort}` with rollback-safe `ALTER TABLE` and read-only provenance projection; expose lease-fenced `POST /api/agents/{agent_name}` and cached on-demand `POST /api/models/discover` in `rika ui`. | Single config source of truth in `.rika/config.toml`, accurate model & turn visibility across `rika status`/`rika ui`/`rika mcp` even after manual `config.toml` edits, small idempotent DB migration, strips comments on non-noop UI config writes (`tomli_w`). | **Selected** |
| **Approach 2: Config-Only, Zero SQLite Schema Changes** | Same `.rika/config.toml` overrides, UI editor, and discovery endpoint, but omit `reported_model` and session `model`/`effort` columns. | Zero DB migration, but dynamically reported models (e.g., `agy` `init.model`) vanish after the turn and manual `config.toml` model edits cannot trigger session invalidation cleanly. | Rejected |
| **Approach 3: SQLite Override Table Over `.rika/config.toml`** | Store UI edits in a new `agent_overrides` SQLite table layered on top of `.rika/config.toml`. | Preserves comments in `.rika/config.toml`, but introduces split-brain configuration (two sources of truth) and diverges from [ROADMAP.md](../../ROADMAP.md) §2. | Rejected |

---

## 5. Decided Technical Design

### 5.1 Shared Filesystem Containment, Config Validation & Persistence (`src/rika/fs_safety.py`, `src/rika/config.py`)

1. **Shared Leaf Filesystem Safety Utilities (`src/rika/fs_safety.py`):**
   - Consolidate symlink/junction containment and atomic text writing into one stdlib-only leaf module imported by `config.py`, `blackboard.py`, and `queries.py`:
     - `SymlinkEscapeError(OSError)` — raised on symlink/junction or out-of-anchor path escape.
     - `is_link_or_junction(path)`, `norm_path(path)` (`os.path.normcase(os.path.realpath(path))`), `is_within(child_real, anchor_real)`, `same_real(a, b)`, `assert_contained_dir(target, anchor, *, missing_is_ok=False, missing_exc=FileNotFoundError, error_cls=SymlinkEscapeError)`, `assert_contained_file(target, anchor, *, missing_is_ok=False, missing_exc=FileNotFoundError, error_cls=SymlinkEscapeError)`. Both containment helpers check `is_link_or_junction(target)` (blocking dangling symlinks/junctions) **before** evaluating `missing_is_ok=True`; `assert_contained_dir` resolves `anchor` via `realpath` without rejecting a symlinked `repo_root` anchor (matching existing `_assert_contained_rika_dir`), whereas `assert_contained_file` continues rejecting symlinked anchor dirs (`.rika/` / `.rika/artifacts/`).
     - `atomic_write_text(path, content)` (temp file + flush + `os.fsync` + `os.replace`), eliminating duplicate implementations in `config.py` and `blackboard.py` (which re-exports `atomic_write_text`).
   - In `src/rika/queries.py`, `ForbiddenPathError` subclasses `(QueryError, SymlinkEscapeError)` and `queries.py` exports public helpers `assert_contained_rika_dir` and `assert_contained_regular_file` wrapping `fs_safety` with `error_cls=ForbiddenPathError` (preserving `_UNINIT_MSG` when `missing_exc is RoomNotInitializedError` and all existing `QueryError`/`ForbiddenPathError` exception contracts).

2. **`RoomConfig` Update (`src/rika/config.py`):**
   - Add `smoke_timeout_sec: int = Field(default=90, ge=1)`.
   - Keep existing `[room]` defaults (`min_quorum=2`, `round_timeout_sec=300`, `straggler_grace_sec=45`, `default_cooldown_sec=300`, `session_cache_ttl_sec=270`, `max_session_turns=6`) unchanged.

3. **`AgentProfileConfig` Update & Input Validation (`src/rika/config.py`):**
   - Add `model: str = ""` and `effort: str = ""`.
   - Export verified validation constants and helpers:
     - `MODEL_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")` — `/` is intentionally permitted inside model IDs (for provider-prefixed IDs such as `anthropic/claude-opus-4-6`); additionally reject `".." in model`, leading `/`, backslashes `\`, whitespace, quotes, leading `-`, control characters, and lengths `> 128`.
     - `SUPPORTED_EFFORTS_BY_ADAPTER: dict[str, tuple[str, ...]]`:
       - `"agy": ("none", "low", "medium", "high", "xhigh", "max")`
       - `"codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max")`
       - `"claude": ("low", "medium", "high", "xhigh", "max")`
     - `get_supported_efforts(adapter: str) -> tuple[str, ...]`: returns `SUPPORTED_EFFORTS_BY_ADAPTER.get(adapter.strip().lower(), ())` (empty tuple for unknown/blank adapters).
   - Normalize and validate via `@model_validator(mode="after")` on `AgentProfileConfig`:
     - `self.model = self.model.strip()` — if non-empty, require `MODEL_ID_RE.fullmatch(self.model)` and `".." not in self.model` (else `ValueError`).
     - `self.effort = self.effort.strip().lower()` — if non-empty, require `self.effort in get_supported_efforts(self.adapter)` (else `ValueError`, rejecting unknown adapters and unsupported effort levels). Unknown adapters with `effort == ""` remain permitted so existing binary-discovery fallback tests continue working cleanly.

4. **Symlink-Safe Atomic Config Writer (`save_config`) & Backward-Compatible Loading:**
   - Add `save_config(rika_dir: Path, cfg: RikaConfig) -> Path`:
     - Verify `rika_dir` via `fs_safety.assert_contained_dir(rika_dir, rika_dir.parent, missing_is_ok=True)` (permitting fresh creation via `write_default_config`, while rejecting symlinked/junction `.rika` dirs and parent escapes) and `rika_dir / "config.toml"` via `fs_safety.assert_contained_file(..., missing_is_ok=True)` (raising `SymlinkEscapeError` on symlink/junction or Windows-normalized `realpath` escape).
     - Serialize `tomli_w.dumps(cfg.model_dump())` and write atomically via `fs_safety.atomic_write_text`.
   - Delegate `write_default_config(rika_dir)` to `save_config(rika_dir, RikaConfig())`.
   - Preserve `load_config(rika_dir)` deep-merge behavior so legacy `.rika/config.toml` files without `smoke_timeout_sec`, `model`, or `effort` load cleanly with `90`, `""`, and `""`.

---

### 5.2 SQLite Migration, Provenance-Checked `reported_model` & Session Invalidation (`src/rika/db.py`, `src/rika/prompts.py`, `src/rika/orchestrator.py`, `src/rika/bakeoff.py`)

1. **Additive Schema Columns & Rollback-Safe Migration (`src/rika/db.py`):**
   - Update `_SCHEMA_STATEMENTS`:
     - `agent_health`: add `reported_model TEXT`, `reported_for_model TEXT`, `reported_for_effort TEXT`.
     - `agent_sessions`: add `model TEXT`, `effort TEXT`.
   - Add `_ensure_schema_migrations(conn: sqlite3.Connection) -> bool`: inspects `PRAGMA table_info(agent_health)` and `PRAGMA table_info(agent_sessions)` when each table exists, idempotently executes `ALTER TABLE ... ADD COLUMN ...` for any missing Wave 5 columns, and returns `True` only when both tables exist and contain all Wave 5 columns. (All queries access columns by name via `sqlite3.Row`.)
   - Invoke `_ensure_schema_migrations(conn)` in `init_schema()` (setting `self._schema_migrated = True` once `COMMIT` finishes) and lazily inside `Database._write_tx()`:
     - Inside `_write_tx()`, run `self.assert_lease_held(conn, lease_token, room_id=room_id)` **before** checking `self._schema_migrated` / calling `_ensure_schema_migrations(conn)`.
     - Acquire `self._migration_lock = threading.Lock()` solely around the `_schema_migrated` flag read/migration step (releasing the lock before `yield conn` so caller work never deadlocks).
     - Set `self._schema_migrated = True` **only after `conn.execute("COMMIT")` succeeds** in the `else:` branch and only when `_ensure_schema_migrations(conn)` returned `True` — so a rolled-back `LeaseError`/`PhaseTransitionError`/`LookupError` or pre-init tx never poisons `self._schema_migrated`. *(Note: `reconcile_startup_recovery()` opens `_write_tx()`, so it inherits migration automatically.)*
   - Add `Database.verify_lease_held(self, lease_token: str, room_id: str = "default") -> None` (read-only `with self.connect() as conn: self.assert_lease_held(conn, lease_token, room_id=room_id)`, matching `lock.py`/`orchestrator.py`/`bakeoff.py` without initiating a write tx) and `Database.lease_session(...)` context manager (which suppresses `LeaseError` when calling `release_lease` inside `finally:` so body exceptions are never masked).

2. **Strict Read-Only Compatibility (`ReadOnlyDatabase` & `Database` Reads):**
   - `ReadOnlyDatabase` **never** issues `ALTER TABLE` or writes.
   - Share `_normalize_health_row(row)` between `ReadOnlyDatabase` and `Database.get_agent_health()` / `list_agent_health()` (alongside `_default_agent_health()`), calling `setdefault` to ensure `"reported_model": None`, `"reported_for_model": None`, and `"reported_for_effort": None` exist even on unmigrated `v0.1.0`/`v0.2.0` DBs.
   - Add `_ReadQueryMixin.is_lease_active(self, room_id: str = "default", now_utc: datetime | None = None) -> bool` reusing `db._is_lease_row_live` (including `STATUS_ZOMBIE` verification) for zero-write lease liveness checks.
   - `_sql_get_active_session()` returns `sqlite3.Row` dicts where missing `model`/`effort` columns resolve safely via `.get("model") or ""`.

3. **Atomic Provenance-Tracked `reported_model` Lifecycle (`db.py`, `orchestrator.py`, `bakeoff.py`, `queries.py`):**
   - Extend `Database.set_agent_health(self, agent_name: str, status: str, cooldown_until: str | None = None, last_error: str | None = None, lease_token: str | None = None, room_id: str = "default", *, reported_model: str | None = None, configured_model: str = "", configured_effort: str = "", clear_reported_model: bool = False, clear_on_provenance_mismatch: bool = False)`:
     - Normalize `reported_model` via `isinstance(..., str)` + `.strip()` + `redact_secrets()`, converting empty `""` to `None`; normalize `configured_model = configured_model.strip()` and `configured_effort = configured_effort.strip().lower()`.
     - Execute inside `self._write_tx(lease_token=lease_token, room_id=room_id)` without any extra un-leased read:
       - If `clear_reported_model=True`: explicitly write `reported_model = NULL, reported_for_model = NULL, reported_for_effort = NULL`.
       - Else if `reported_model` is non-empty: write `reported_model`, `reported_for_model = configured_model`, `reported_for_effort = configured_effort`.
       - Else if `clear_on_provenance_mismatch=True`: inspect existing `(reported_for_model, reported_for_effort)` inside the same `_write_tx` (`SELECT`); if either is non-`None` and differs from `(configured_model, configured_effort)`, clear `reported_model = NULL, reported_for_model = NULL, reported_for_effort = NULL`; otherwise preserve existing columns.
       - Else: omit `reported_model` and `reported_for_*` from `ON CONFLICT DO UPDATE` so existing values stay preserved (and `NULL` on initial insert).
   - `_reset_expired_health_rows()` and `clear_cooldown()` leave `reported_model` and `reported_for_*` unchanged.
   - Add `Database.reconcile_agent_config_drift(self, agent_name: str, *, configured_model: str, configured_effort: str, lease_token: str, room_id: str = "default") -> bool` (inside one lease-fenced `_write_tx`: archives any active `agent_sessions` row whose normalized `(model, effort)` mismatches `(configured_model, configured_effort)`, and clears `agent_health.reported_model`/`reported_for_*` if its non-`None` provenance mismatches; returns `True` if an active session was archived).
   - Turn outcome persistence in `orchestrator.py` and `bakeoff.py`:
     - Pass `configured_model` and `configured_effort` directly into `db.set_agent_health`:
       - On `OK`: `reported_model=res.reported_model, configured_model=configured_model, configured_effort=configured_effort, clear_reported_model=(not res.reported_model)`.
       - On `RATE_LIMITED` / `TIMEOUT` / `ERROR`: `reported_model=res.reported_model, configured_model=configured_model, configured_effort=configured_effort, clear_on_provenance_mismatch=True`.
   - Read-only provenance projection in `queries._build_summary_components()`:
     - When `reported_model` is present and `profile is not None`: if `(row.get("reported_for_model") is not None and row.get("reported_for_model") != profile.model) or (row.get("reported_for_effort") is not None and row.get("reported_for_effort") != profile.effort)`, project `reported_model = None` in memory with **zero SQLite writes**.
     - Similarly, if an active `session` exists and `profile is not None` and `(str(session.get("model") or "").strip(), str(session.get("effort") or "").strip().lower()) != (profile.model, profile.effort)`, project `turns = 0` in memory (matching `evaluate_session_resume` reset behavior).

4. **Session Invalidation on `model` / `effort` Change (`prompts.py`, `orchestrator.py`):**
   - Extend `Database.upsert_session(..., model: str = "", effort: str = "")` to store normalized `model` and `effort`.
   - Extend `evaluate_session_resume(..., current_model: str = "", current_effort: str = "") -> SessionDecision`:
     - Normalize stored and current `model` (`.strip()`) and `effort` (`.strip().lower()`). If either differs, return `_fresh_decision("model/effort config changed")`.
   - Add `configured_model: str` and `configured_effort: str` to `_PreparedTurn` (`orchestrator.py`) so turn preparation passes `profile.model`/`profile.effort`, `_record_turn_ok_updates` persists turn-start settings to `upsert_session`, and `_prepare_agent_turns` calls `db.reconcile_agent_config_drift(name, configured_model=profile.model, configured_effort=profile.effort, lease_token=lease_token)` whenever config drifted (regardless of `force_fresh`).

---

### 5.3 Adapters, Live Flag Wiring, Model Discovery & Smoke Timeout (`src/rika/adapters/`, `src/rika/cli.py`)

1. **Adapter Models & Protocols (`src/rika/adapters/base.py`):**
   - `AdapterHealth`: add `configured_model: str | None = None`, `configured_effort: str | None = None`, `detected_default_model: str | None = None`.
   - `TurnResult`: add `reported_model: str | None = None`.
   - `ParsedTurnOutcome`: add `reported_model: str | None = None`.
   - `ModelOption(BaseModel)`: `id: str`, `label: str`.
   - `AgentDiscoveryResult(BaseModel)`: `agent_name: str`, `adapter: str`, `available: bool`, `default_model: str | None = None`, `models: list[ModelOption] = Field(default_factory=list)`, `detail: str = ""`.
   - `BaseAdapter`: update `async def check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth` and add `async def discover_models(self) -> AgentDiscoveryResult`.

2. **`CliAdapterBase` Updates (`src/rika/adapters/base.py`):**
   - Shared `_run_probe(self, argv: list[str], *, timeout_sec: float = 15.0) -> RunOutput`: creates a temporary `cwd` via `tempfile.TemporaryDirectory(prefix="rika_probe_")` (never inheriting ambient `Path.cwd()`) and invokes `run_subprocess(argv, stdin_text="", cwd=probe_dir, timeout_sec=timeout_sec, env={"RIKA_NESTED": "1"})` — which merges `{**os.environ, "RIKA_NESTED": "1"}` and enforces Win32 Job Object / POSIX process-group cleanup on timeout without writing to `state.sqlite`.
   - Add `async def detect_default_model(self, prefix: list[str]) -> str | None` hook (default returns `None`).
   - Template method `async def discover_models(self) -> AgentDiscoveryResult`: resolves `prefix = resolve_adapter_binary(self.profile)` once; if `None`, returns `AgentDiscoveryResult(agent_name=self.agent_name, adapter=self.profile.adapter, available=False, detail=f"Executable not found for adapter '{self.profile.adapter}'")`; otherwise delegates to `await self._discover_models_with_prefix(prefix)`.
   - `check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90)`:
     - Replace hardcoded `timeout_sec=30` with `timeout_sec=max(1, int(smoke_timeout_sec))` and run `--version` and auth probes via `_run_probe` unconditionally (ensuring isolated temp `cwd`, `RIKA_NESTED=1`, and process-tree timeout cleanup).
     - Only when `not self.profile.model`, call `await self.detect_default_model(prefix)`.
     - Populate `configured_model = self.profile.model or None`, `configured_effort = self.profile.effort or None`, `detected_default_model`.
   - `run_turn(...)`: guard `isinstance(parsed.reported_model, str)` before `.strip()` and `redact_secrets(...)`, setting `TurnResult.reported_model` on all return paths (`OK`, `TIMEOUT`, `RATE_LIMITED`, `ERROR`).

3. **Verified Per-Adapter Argv, Parsing & Discovery (`agy.py`, `codex.py`, `claude.py`):**
   - Helper `_validate_discovered_model_id(raw: Any) -> str | None`: requires `isinstance(raw, str)`, strips whitespace, runs `redact_secrets()`, and accepts only if the redacted string is unchanged and matches `MODEL_ID_RE.fullmatch(...)` and `".." not in value` (dropping leaked tokens before regex matching).
   - **`AgyAdapter` (`src/rika/adapters/agy.py`):**
     - `build_turn_argv`: when `self.profile.model` is non-empty, append `["--model", self.profile.model]`; when `self.profile.effort` is non-empty, append `["--effort", self.profile.effort]`.
     - `_AgyTurnParser`: on `event == "init"`, guard `init_obj = obj.get("init")`; if `isinstance(init_obj, dict)` and `isinstance(init_obj.get("model"), str)` and `init_obj["model"].strip()`, capture `reported_model`.
     - `_discover_models_with_prefix(prefix)`: run `await self._run_probe([*prefix, "models"])`; parse only lines containing `"\t"` (`model_id, _, label = line.partition("\t")`), validate `model_id` via `_validate_discovered_model_id`, redact/truncate (`<= 200` chars) `label` and `detail`; return `available=(not out.timed_out and out.exit_code == 0)` (never raising on `OSError`, timeout, or nonzero exit).
   - **`CodexAdapter` (`src/rika/adapters/codex.py`):**
     - `build_turn_argv`: **insert before the trailing `"-"` stdin sentinel** on both `exec` and `exec resume`: `["-m", self.profile.model]` when `self.profile.model` is non-empty, and `["--config", f'model_reasoning_effort="{self.profile.effort}"']` when `self.profile.effort` is non-empty.
     - `_CodexTurnParser`: leaves `reported_model=None` (verified in [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md) that `codex exec --json` omits `model`).
     - Shared `_probe_codex_default_model(prefix) -> tuple[bool, str | None, str]`: runs `await self._run_probe([*prefix, "doctor", "--json"])`, safely traverses `checks -> config.load -> details -> model` with `isinstance(..., dict)` guards, validates `model` via `_validate_discovered_model_id`, and redacts/bounds (`<= 200` chars) `detail`. `detect_default_model(prefix)` returns only the model ID; `_discover_models_with_prefix(prefix)` calls the same helper and returns `available`, `default_model`, `models=[ModelOption(id=default_model, label=f"{default_model} (CLI default)")]` (if found), and `detail`.
   - **`ClaudeAdapter` (`src/rika/adapters/claude.py`):**
     - `build_turn_argv`: append `["--model", self.profile.model]` when `self.profile.model` is non-empty, and `["--effort", self.profile.effort]` when `self.profile.effort` is non-empty.
     - `_ClaudeTurnParser`: leaves `reported_model=None` until live authenticated `claude` turns are verified post-login and recorded in [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).
     - `_discover_models_with_prefix(prefix)`: returns all three `--help`-verified aliases (`sonnet`, `opus`, `fable`) as `ModelOption` items with `available=True` without spawning unauthenticated turns.

4. **`rika doctor` CLI Option & Output (`src/rika/cli.py`):**
   - Add `--smoke-timeout` option (`int | None`, `min=1`, defaulting to `cfg.room.smoke_timeout_sec`).
   - Standardize `adapter.check_health(smoke=smoke, smoke_timeout_sec=smoke_timeout_sec)` across `BaseAdapter` and test fakes in `tests/test_cli.py`.
   - Format model/effort consistently on all `rika doctor` agent lines:
     - Enabled & found: append `model={configured_model}` (or `model={detected_default_model}(default)` if `configured_model` is unset and `detected_default_model` is present) and `effort={configured_effort}` when non-empty.
     - Enabled & missing/error, and disabled profiles: append `model={profile.model}` and `effort={profile.effort}` whenever non-empty.

---

### 5.4 Shared Queries & Layer 1 Agent Settings / Discovery Service (`src/rika/queries.py`, `src/rika/settings.py`)

1. **Uniform Agent Schema & Live-Lease Flag in `src/rika/queries.py`:**
   - `_build_summary_components()` uniformly attaches these additive fields to **every** item in `agents` (identical shape across `read_room_summary`, `read_hot_context`, and `collect_room_state`):
     - `"configured_model": profile.model if profile is not None and profile.model else None`
     - `"configured_effort": profile.effort if profile is not None and profile.effort else None`
     - `"reported_model": <provenance-checked redacted str | None>`
     - `"turns": <provenance-checked active session turn_count or 0>`
     - `"configurable": profile is not None`
     - `"effort_options": list(get_supported_efforts(profile.adapter if profile is not None else ""))` (always `[]` when `profile is None`)
   - `collect_room_state()` additionally emits top-level `"lease_active": ro_db.is_lease_active()` inside the same `ReadOnlyDatabase.snapshot()` and returns `"rounds"` sorted ascending by `round_no` matching `db.list_rounds()` (zero SQLite writes; `read_room_summary` and `read_hot_context` retain their exact existing top-level keys).

2. **Layer 1 Agent Settings & Discovery Service (`src/rika/settings.py`):**
   - Sentinel `_UNSET: Any = object()`.
   - `update_agent_settings(repo_root: Path, agent_name: str, *, enabled: bool | Any = _UNSET, model: str | None | Any = _UNSET, effort: str | None | Any = _UNSET) -> dict[str, Any]`:
     1. Validate explicit arguments: at least one parameter must not be `_UNSET`, and if `enabled is not _UNSET`, `isinstance(enabled, bool)` must hold (`None` or non-bool raises `ValueError`); if `model`/`effort` is not `_UNSET`, it must be `str | None` (`None` clears to `""`).
     2. Validate `.rika/` and `state.sqlite` containment via `queries.assert_contained_rika_dir` and `queries.assert_contained_regular_file`.
     3. Reconcile startup recovery (`db.reconcile_startup_recovery(reap_process_tree)`) and acquire the room lease via `with db.lease_session("ui_agent_config", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60) as lease_token:`:
        - Reload `cfg = queries.load_optional_config(rika_dir, real_rika=real_rika)`.
        - Require `agent_name in cfg.agents` (else raise `KeyError(f"Unknown agent '{agent_name}' in configuration")`).
        - Construct & Pydantic-validate `updated_profile = AgentProfileConfig(...)` (`ValidationError` -> `400`). (Individual agents may be toggled `enabled=False` in any order; execution commands enforce `>= 1` enabled agent and `rika ui` disables execution buttons when `effective_quorum === 0`.)
        - If `updated_profile == existing_profile`: **skip `save_config()`** (preserving any TOML comments), and call `session_archived = db.reconcile_agent_config_drift(agent_name, configured_model=updated_profile.model, configured_effort=updated_profile.effort, lease_token=lease_token)` so any un-archived prior SQLite drift is healed cleanly.
        - Otherwise (config changed): call `db.verify_lease_held(lease_token)` (read-only lease check before disk write), write `.rika/config.toml` atomically via `save_config(rika_dir, updated_cfg)` **before** modifying SQLite (so `SymlinkEscapeError`/`OSError` leaves SQLite untouched, while any post-write SQLite failure fails closed via `evaluate_session_resume` + `reported_for_*` provenance), then call `session_archived = db.reconcile_agent_config_drift(agent_name, configured_model=updated_profile.model, configured_effort=updated_profile.effort, lease_token=lease_token)`.
        - Return `{"agent_name": agent_name, "adapter": updated_profile.adapter, "enabled": updated_profile.enabled, "configured_model": updated_profile.model or None, "configured_effort": updated_profile.effort or None, "session_archived": session_archived}`.
   - Helper `compute_discovery_fingerprint(cfg: RikaConfig) -> tuple[tuple[str, str, str], ...]`: returns `tuple((name, prof.adapter, prof.binary) for name, prof in cfg.agents.items())` (invariant under `model`, `effort`, and `enabled` changes!).
   - `async def discover_domain_models(repo_root: Path) -> tuple[tuple[tuple[str, str, str], ...], dict[str, Any]]`:
     - Validate `.rika/`, `.rika/state.sqlite`, and optional `.rika/config.toml` containment, and load `cfg = queries.load_optional_config(rika_dir, real_rika=real_rika)`.
     - Compute `fingerprint = compute_discovery_fingerprint(cfg)`.
     - Run per-agent discovery concurrently via `asyncio.gather` across all `cfg.agents` (constructing `get_adapter` inside each task's `try ... except (ValueError, OSError)` so unknown/invalid adapter names degrade to `available=False` with redacted/bounded `detail` instead of raising `500`).
     - Return `(fingerprint, {"discovered_at": utc_now_iso(), "agents": {name: res.model_dump() for name, res in results.items()}})`.

---

### 5.5 Authenticated Web UI Endpoints & Frontend (`src/rika/ui_server.py`, `src/rika/static/*`)

1. **New HTTP Routes & Unified Error Mapping (`src/rika/ui_server.py`):**
   - Both routes enforce `_SecurityMiddleware` (`Host == 127.0.0.1:<bound_port>`, Session Cookie or Bearer token, `Origin` + `Sec-Fetch-Site: same-origin` for cookie `POST`, and `_has_path_traversal`).
   - Strict Pydantic request schemas (`ConfigDict(extra="forbid", strict=True)`):
     - `_AgentUpdatePayload`: `enabled: bool | None = None`, `model: str | None = None`, `effort: str | None = None` — using `model_fields_set` to pass only supplied fields (and rejecting empty `{}` or explicit `"enabled": null` with `400`).
     - `_DiscoverModelsPayload`: `refresh: bool = False`, `cache_only: bool = False` (rejecting `refresh=True` with `cache_only=True` as `400`).
   - **`POST /api/agents/{agent_name}`:**
     - Validate `agent_name` with `AGENT_NAME_RE.fullmatch` (else `400`).
     - Delegate via `anyio.to_thread.run_sync` to `settings.update_agent_settings(...)`.
     - `200` JSON response: `{"agent_name": str, "adapter": str, "enabled": bool, "configured_model": str | None, "configured_effort": str | None, "session_archived": bool}`.
   - **`POST /api/models/discover`:**
     - Always validate `.rika/`, `.rika/state.sqlite`, and optional `.rika/config.toml` containment upfront (`404`/`403` even on `cache_only=True`).
     - Maintain per-`create_ui_app` immutable state: `cached_discovery: tuple[tuple[tuple[str, str, str], ...], dict[str, Any]] | None`.
     - Helper `_current_discovery_fingerprint()` validates `.rika/`, `state.sqlite`, and optional `config.toml` containment, loads `load_optional_config(...)` (`400` if invalid TOML), and returns `compute_discovery_fingerprint(cfg)`.
     - **`cache_only=True` path (lock-free, never blocks behind active probes):** compute `current_fp = await anyio.to_thread.run_sync(_current_discovery_fingerprint)`, read immutable `entry = cached_discovery`, and if `entry is not None and entry[0] == current_fp`, return `{**entry[1], "cached": True}`; else return `{"cached": False, "discovered_at": None, "agents": None}` without spawning subprocesses.
     - **`refresh` / normal path (under `async with discovery_lock:`):**
       - Compute `fp_before = await anyio.to_thread.run_sync(_current_discovery_fingerprint)`.
       - If `not refresh` and `cached_discovery is not None and cached_discovery[0] == fp_before`: return `{**cached_discovery[1], "cached": True}`.
       - Run `fp_probed, fresh_payload = await settings.discover_domain_models(resolved_repo)`.
       - Re-compute `fp_after = await anyio.to_thread.run_sync(_current_discovery_fingerprint)`: only store `cached_discovery = (fp_probed, fresh_payload)` if `fp_probed == fp_after` (preventing TOCTOU stale caching).
       - Return `{**fresh_payload, "cached": False}`.
     - Never invoked automatically during `GET /api/state` or `GET /api/stream`.
   - **Unified Error Mapping (`_error_status_for_exception`):**
     Check precedence in strict order across `POST /api/*` (both sync `_run_post_action` and async `POST /api/models/discover` sharing the same unified catch tuple & status mapper), `GET /api/state`, and plain-text queries (unwrapping `exc.__cause__` where noted):
     1. `isinstance(exc, LeaseError) or isinstance(exc.__cause__, LeaseError)` -> `409` *(strictly BEFORE `OrchestrationError`/`LockError`/`BakeoffError`!)*
     2. `isinstance(exc, (ForbiddenPathError, SymlinkEscapeError))` or `isinstance(exc.__cause__, (ForbiddenPathError, SymlinkEscapeError))` -> `403` *(strictly BEFORE `OSError`!)*
     3. `isinstance(exc, (RoomNotInitializedError, ArtifactNotFoundError, FileNotFoundError, KeyError))` -> `404` *(strictly BEFORE `OSError` and `LookupError`!)*
     4. `isinstance(exc, (ValidationError, InvalidQueryParamError, RepoScopeError, ValueError, tomllib.TOMLDecodeError, LookupError, LockError, OrchestrationError, BakeoffError, CleanlinessError, PhaseTransitionError))` -> `400`
     5. `isinstance(exc, (sqlite3.Error, OSError))` -> `500`
     - Unwrap single-arg string `KeyError` messages (`exc.args[0]` when `isinstance(exc, KeyError) and len(exc.args) == 1 and isinstance(exc.args[0], str)`) so JSON `{"error": ...}` never wraps messages in extra repr quotes, returning `JSONResponse({"error": msg}, status_code=...)` (while `/api/artifacts/*` and `/api/worktrees/*/diff` keep `PlainTextResponse`).

2. **Frontend Updates (`src/rika/static/index.html`, `styles.css`, `app.js`):**
   - Keep the existing 3-column `.workspace-grid` layout, dark theme tokens, strict CSP (`script-src 'self'; style-src 'self'`), and `textContent`-only DOM construction (`innerHTML` remains forbidden).
   - **Rika Domain Branding:** `<title>Rika Domain</title>`, topbar `<h1 class="topbar-title">Rika Domain</h1>`, `#room-name-badge` fallback `"default"`, left card title `Domain State`, section `aria-label="Domain Controls and Agents"`.
   - **In-Place SSE Reconciliation & Draft-Preserving Inline Editor (`app.js`):**
     - Header row: `Agent Roster` + `<button id="detect-models-btn" type="button" class="btn btn-small btn-secondary">Detect Models</button>`.
     - On `DOMContentLoaded`: call `updateActionAvailability(null)` immediately (keeping all `button[data-action]` safely disabled until the initial snapshot arrives), and fire a background `POST /api/models/discover` with `{ cache_only: true }` (0 subprocesses!): update `discoveredModels` only when `data && data.cached && data.agents` (re-rendering `lastSnapshot.agents` in place if already loaded) and silently ignore background preload errors without flashing `#action-feedback`.
     - Clicking `#detect-models-btn` sets `discoverInFlight = true` (disabling `#detect-models-btn` independently — never locking `Phase Actions`!), sends `{ refresh: true }`, updates `discoveredModels`, and refreshes agent rows in place.
     - Reconcile `<li data-agent="...">` rows in `#agent-list` **strictly in place** (iterating `list.children` and reading `li.dataset.agent` — never CSS selector interpolation!) whenever the ordered list of agent names matches the existing DOM nodes (rebuilding only when the ordered name list changes). In-place updates modify header badges, model/effort/turns text, fixed `.hidden`-toggled discovery/error slots, `Configure`/`Close` label, and `<datalist>` / `<select>` options (diffed against cached option signatures `renderedDatalistKeys[name]` / `renderedEffortKeys[name]` so unchanged 1 Hz SSE ticks never dismiss open browser dropdowns!) without detaching existing `<li>` elements—preserving open `.agent-editor` inputs and keyboard focus seamlessly.
     - Meta line formatting (via `textContent`):
       - Both `configured_model` and `reported_model` and they differ: `model: <configured_model> (reported: <reported_model>)`
       - `configured_model` only (or equal): `model: <configured_model>`
       - `!configured_model` and `reported_model`: `model: CLI default (reported: <reported_model>)`
       - Neither: `model: CLI default` (appending ` (detected: <default_model>)` when `discoveredModels[name]?.default_model` is present).
       - Append ` | effort: <configured_effort>` when `configured_effort` is set, plus ` | turns: <N>` and optional `cooldown_until`.
       - When `discoveredModels[name]` exists with `available === false` or non-empty `detail`, toggle the fixed discovery-detail slot and render via `textContent`.
     - Inside `.agent-editor` (toggled by `Configure`/`Close`, hidden when `agent.configurable === false`):
       - `Enabled` checkbox (`input[type="checkbox"]`)
       - `Model` `<input type="text">` backed by `<datalist>` (populated via `document.createElement("option")`, `textContent` + `value`)
       - `Effort` `<select>` (`<option value="">CLI default</option>` + `agent.effort_options`)
       - `Save` and `Cancel` buttons. Clicking `Close` or `Cancel` closes `openEditors[name]` and clears `editorDrafts[name]`. Clicking `Save` locks that row's `Save` button (`savingAgents[name]`), calls `POST /api/agents/<encodeURIComponent(name)>`, closes editor + clears draft on `200`, and refreshes state (`fetchState()`). On **any** non-2xx or network failure, keep `openEditors[name]` and `editorDrafts[name]` intact and display the error in `#action-feedback`.
   - **Phase-Aware Phase Actions (`app.js`):**
     - Replace `setActionsDisabled(disabled)`'s blind button re-enable with `actionInFlight = disabled; updateActionAvailability(lastSnapshot);`.
     - Exact `/api/state` field paths read by `updateActionAvailability(state)`:
       - `room = state.room || {}` -> `phase = room.phase`, `roomStatus = room.status`, `currentRound = Number(room.current_round || 0)`
       - `quorum = state.quorum || {}` -> `effectiveQuorum = Number(quorum.effective_quorum || 0)`
       - `rounds = Array.isArray(state.rounds) ? state.rounds : []` -> `latestStatus = rounds.length > 0 ? rounds[rounds.length - 1].status : null` (guaranteed latest round since `collect_room_state()` / `/api/state` returns `rounds` ordered by `round_no ASC`)
       - `leaseActive = Boolean(state.lease_active)`
     - When `!state || actionInFlight || leaseActive`, disable all `button[data-action]`. Otherwise evaluate:
       - `council`: `phase === "INIT" && currentRound === 0 && latestStatus !== "QUORUM_NOT_MET" && effectiveQuorum >= 1`
       - `critique`: `(phase === "COUNCIL" || phase === "CRITIQUE" || phase === "LOCKED") && latestStatus !== "QUORUM_NOT_MET" && effectiveQuorum >= 1`
       - `retry`: `(latestStatus === "PARTIAL_OK" || latestStatus === "QUORUM_NOT_MET") && phase !== "BAKEOFF" && !(phase === "LOCKED" && latestStatus === "PARTIAL_OK") && effectiveQuorum >= 1`
       - `lock`: `phase !== "INIT"`
       - `bakeoff`: `(phase === "LOCKED" || phase === "BAKEOFF") && roomStatus !== "ERROR" && effectiveQuorum >= 1`
       - `clean`: `true`
     - Disabled buttons receive clear `title` tooltip hints (e.g., `"Enable at least one agent"`, `"Domain lease active"`, `"Bake-off requires LOCKED or BAKEOFF phase and non-ERROR status"`).

---

### 5.6 "Rika Domain" Branding Boundary, CLI Display & Doc Sync

| Surface | Updated to "Rika Domain" / Wave 5 Ergonomics | Preserved Unchanged (Compatibility) |
| :--- | :--- | :--- |
| **CLI (`src/rika/cli.py`)** | App help (`"Rika — Deterministic multi-agent orchestration domain."`), `init` (`"Initialized Rika domain at ..."` / `"Failed to initialize Rika domain: ..."`), `status` (`"Domain: phase=..."`, `"Domain state error: ..."`), `clear-cooldown` busy lease text, `doctor`/`status` docstrings, and `--smoke-timeout`. | Subcommand names, existing flags, and `"not initialized"` substrings. |
| **Layer 1 & Web UI (`queries.py`, `ui_server.py`, `orchestrator.py`, `bakeoff.py`, `lock.py`, `static/*`)** | Page `<title>Rika Domain</title>`, topbar `"Rika Domain"`, `"Domain State"`, aria labels, and user-facing error prose (`"Rika domain is not initialized..."`, `"Cannot run ... while domain is in phase ..."`, `"Domain lease lost..."`). | `/api/state` JSON schema (`"room": {...}`), CSS layout structure, all existing API paths, and `"not initialized"` diagnostic substrings. |
| **MCP (`src/rika/mcp_server.py`)** | `_NORMAL_INSTRUCTIONS` and tool descriptions referencing "Rika domain" + surfacing additive `configured_model`/`configured_effort`/`reported_model`/`configurable`/`effort_options` in `rika_status` / `rika_hot_context`. | All 5 tool names (`rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff`), arg schemas, and JSON keys (`"room": {...}`). |
| **SQLite & Config (`db.py`, `config.py`)** | Config docstrings and error messages where appropriate. | SQLite tables/columns/internal errors (`rooms`, `room_id`, `"Room '...' is already leased"`, `"Room not found"`), TOML `[room]`. |
| **Docs (`README.md`, `SKILL.md`, `RIKA_ARCHITECTURE_SPEC.md`)** | Update "discussion room" / "room" user-facing prose to **Rika Domain** (including `SKILL.md` frontmatter trigger `.rika domain`), and document `--smoke-timeout`, `smoke_timeout_sec = 90`, `model`/`effort` config & status output, and `rika ui` agent controls. | Exact `.rika/` paths, `[room]` TOML config key, MCP tool names, and JSON schema keys. |

- **Exact `rika status` Agent Line Format (`src/rika/cli.py`):**
  - `  {agent['name']}: {agent['status']} turns={agent['turns']}` + ` model=<...>` + (if `configured_effort`: ` effort={configured_effort}`) + (if `not enabled`: ` (disabled)`) + (if `cooldown_until`: ` cooldown_until={cooldown_until}`) + (if `last_error`: ` last_error={last_error}`)
  - Model token formatting:
    - Both `configured_model` and `reported_model` and they differ: `model={configured_model} (reported={reported_model})`
    - `configured_model` only (or equal): `model={configured_model}`
    - `reported_model` only: `model={reported_model} (reported)`
    - Neither: `model=default`

---

## 6. Verification & Browser E2E Expectations

1. **Filesystem Safety & Config Validation Tests (`tests/test_config.py`):**
   - `MODEL_ID_RE` (`\A...\Z`) permits `/` inside provider-prefixed IDs (`anthropic/claude-opus-4-6`), while rejecting leading `/`, `\`, `..` substrings, leading `-`, whitespace, trailing `\n`, quotes, and `>128` chars.
   - Per-adapter `effort` validation (`minimal` accepted for `codex`, rejected for `agy` and `claude`; `none` rejected for `claude`; uppercase normalized; unknown adapter with non-empty `effort` rejected while `effort=""` stays valid).
   - `room.smoke_timeout_sec` default `90` and `ge=1` validation; legacy `config.toml` loading without new fields.
   - `save_config()` atomic write + fresh `.rika/` dir creation (`missing_is_ok=True`) + Windows-case-insensitive containment + `SymlinkEscapeError` on symlink/junction.

2. **SQLite Migration, Read-Only Safety & Session Tests (`tests/test_db.py`, `tests/test_prompts.py`):**
   - Legacy `v0.2.0` SQLite DB without `reported_model`/`reported_for_*`/`model`/`effort`:
     - `ReadOnlyDatabase.list_agent_health()`, `is_lease_active()`, and `get_active_session()` succeed with zero writes (`state.sqlite` mtime unchanged), returning `reported_model=None`.
     - `Database._write_tx()` rollback safety: if `LeaseError` or caller error rolls back the first `_write_tx()`, `self._schema_migrated` stays `False` and a subsequent valid write migrates cleanly without `no such column`; pre-init `_write_tx` does not prematurely mark `_schema_migrated = True`.
   - `set_agent_health` clears `reported_model` & `reported_for_*` on `clear_reported_model=True` (no `COALESCE` bug!), updates provenance on `OK`/model-emitting failures, clears on provenance mismatch (`clear_on_provenance_mismatch=True`), and `queries._build_summary_components()` projects both `reported_model = None` and `turns = 0` on manual `config.toml` mismatch without touching SQLite.
   - `evaluate_session_resume` normalizes and invalidates (`"model/effort config changed"`) on manual `config.toml` `model`/`effort` changes.

3. **Adapter Contract & Discovery Tests (`tests/test_adapters.py`):**
   - `AgyAdapter`, `CodexAdapter` (args placed strictly before trailing `"-"` on both `exec` and `exec resume`), and `ClaudeAdapter` wire `model` and `effort` flags only when non-empty.
   - `AgyAdapter` parses `init.model` (ignoring `init: null` cleanly); `CodexAdapter` and `ClaudeAdapter` leave `reported_model=None`.
   - `discover_models()` via `CliAdapterBase` template + `_run_probe` parses `agy models` (ignoring tab-less status lines, rejecting leaked secret tokens via `redact_secrets` pre-check, redacting/truncating labels), `codex doctor --json` (isolated `cwd`, defensive dict checks; updating `fake_codex` stubs in `tests/test_adapters.py`), and `claude` aliases (`sonnet`, `opus`, `fable`), degrading cleanly on missing/failing binaries.
   - `check_health(smoke=True, smoke_timeout_sec=...)` forwards timeout to `run_turn()` and invokes `detect_default_model` only when `not profile.model`.

4. **Layer 1 Settings, Query, CLI & UI ASGI Tests (`tests/test_queries.py`, `tests/test_cli.py`, `tests/test_ui_server.py`):**
   - `queries.py` uniform `agents[*]` fields (`configured_model`, `configured_effort`, `reported_model`, `turns`, `configurable`, `effort_options`) + read-only `lease_active` (updating `tests/test_queries.py:627` for `"lease_active"` while keeping `read_room_summary` and `read_hot_context` keys unchanged).
   - `POST /api/agents/{agent_name}` enforces auth, `Host`, CSRF, strict schema (rejects `{}` and `"enabled": null` `400`), `403` symlink escape, `404` unknown agent, `409` lease busy (and preserves existing `409` on wrapped `LeaseError` across `/api/council`, `/api/lock`, `/api/bakeoff`, etc.), no-op short-circuit preserving TOML comments while healing SQLite drift, `200` persistence + session archive + `reported_model` clear, and `save_config` failure safety.
   - `POST /api/models/discover` enforces auth + CSRF + `.rika/state.sqlite` containment (`404`/`403`), supports lock-free `cache_only: true` (0 subprocesses!), caches keyed on `(name, adapter, binary)` fingerprint (surviving `model`/`effort`/`enabled` `Save` writes across reloads!), and refreshes cleanly under `discovery_lock` with TOCTOU guard.
   - Update `tests/test_cli.py` (`_patch_fake_health` `smoke_timeout_sec` parameter and line 336 `"domain state error"`) + `tests/test_ui_static.py` (Node VM DOM/fetch stubs for in-place reconciliation and `DOMContentLoaded` `cache_only` probe) + add tests for Domain branding, `doctor --smoke-timeout`, and `status` `model=`/`effort=` rendering.

5. **Live Chrome DevTools `browser` E2E on `rika ui`:**
   - Launch `rika ui` in an isolated initialized git repo (with sample rounds/artifacts) and drive live Chromium via the `browser` subagent:
     - Verify `<title>Rika Domain</title>`, `Rika Domain` header, `Domain State` card, `SSE: Connected`, 3-column layout with `0` console/CSP errors.
     - Click `Detect Models` (`POST /api/models/discover` with `refresh: true`), open `Configure`, verify `<datalist>` suggestions and `Effort` `<select>`, keep editor input focused across `>1.5s` SSE snapshot verifying draft & focus remain intact, save `model` + `effort` and verify persistence across reload **and** cached reload hit (`cache_only: true` returning `cached: true`).
     - Verify phase-aware disabled states on `Phase Actions` buttons and literal XSS escaping (`0` `<img>` / `<script>` nodes).

---

## 7. What's Left to the Builder

- Exact CSS spacing, responsive wrapping, and subtle badge/input visual styling for `.agent-editor` and `#detect-models-btn` within the existing `:root` theme variables in [styles.css](../../../src/rika/static/styles.css).
- Internal helper decomposition and fake-CLI test fixture organization inside `tests/`.
