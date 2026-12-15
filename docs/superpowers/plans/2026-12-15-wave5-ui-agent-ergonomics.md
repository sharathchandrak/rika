# Wave 5 — v1.x UI & Agent Ergonomics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Wave 5 ergonomics across Rika: "Rika Domain" user-facing branding, config-first + interactive UI per-agent `model` and `effort` controls backed by rollback-safe SQLite provenance and zero-token CLI model discovery, live-verified adapter flags, cold-boot `smoke_timeout_sec = 90`, and in-place 1 Hz SSE DOM reconciliation with phase/lease/quorum-aware `rika ui` controls.

**Architecture:** Extract a shared stdlib-only leaf `src/rika/fs_safety.py` for symlink/junction containment and atomic writes; extend `.rika/config.toml` (`room.smoke_timeout_sec`, `agents.*.model`, `agents.*.effort`) and SQLite (`agent_health.reported_*`, `agent_sessions.{model,effort}`) with rollback-safe migrations and non-mutating `ReadOnlyDatabase` provenance projection; expose Layer 1 `src/rika/settings.py` behind lease-fenced `POST /api/agents/{agent_name}` and server-cached `POST /api/models/discover`; and reconcile `rika ui` agent rows in place while keeping `rooms`/`room_id`, `[room]`, `"room"` JSON keys, and CLI/MCP names backward-compatible.

**Tech Stack:** Python `>=3.14` (`uv`), stdlib (`sqlite3`, `tempfile`, `asyncio`, `re`, `os`, `json`), `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `typer>=0.29.3`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `psutil>=7.2.2`, `anyio>=4.16.0`, `pytest>=9.2.0`, `httpx>=0.29.0`. Zero new runtime dependencies.

**Spec:** [2026-12-15-wave5-ui-agent-ergonomics-design.md](../specs/2026-12-15-wave5-ui-agent-ergonomics-design.md), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.3), and [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).

---

## Global Constraints

1. **Zero new runtime dependencies:** Python `>=3.14` managed by `uv`, prebuilt binary wheels only (`--only-binary :all:`); `uv lock --check --offline` and `uv build --wheel --offline --out-dir <scratch>` must pass cleanly, and all updated assets under `src/rika/` must ship inside the wheel.
2. **Platform parity:** Windows 11 (`PowerShell 5.1`, `CreateProcess`, Win32 Job Objects, `os.path.normcase` containment checks) and POSIX (Linux/macOS).
3. **Zero-hallucination CLI flags:** Every adapter flag (`agy --model`/`--effort`, `codex -m`/`--config model_reasoning_effort=...` strictly before trailing `"-"`, `claude --model`/`--effort`) and zero-token discovery command (`agy models`, `codex doctor --json`) must match verified `--help` / live outputs in `docs/designs/ADAPTER_NOTES.md`; `_CodexTurnParser` and `_ClaudeTurnParser` leave `reported_model = None`.
4. **UI security invariants:** Retain `127.0.0.1` binding, `Host` verification, single-use `/auth` cookie + bearer auth, `Origin` + `Sec-Fetch-Site: same-origin` CSRF validation on all `POST` endpoints, strict CSP (`default-src 'self'`), symlink containment on `.rika/`, `textContent`-only DOM rendering (never `innerHTML`), and keep `.hidden { display: none; }` last after all `display:` rules in `styles.css`.
5. **Single-writer, lease fencing & read-only guarantees:** UI-triggered `.rika/config.toml` and SQLite updates must hold the advisory room lease and verify symlink containment before writing atomically (`temp + fsync + os.replace`); `ReadOnlyDatabase` opens `?mode=ro`, `PRAGMA query_only=ON`, and never writes or runs `ALTER TABLE`.
6. **Rika Domain branding boundary:** Rebrand user-facing CLI, Web UI, MCP prose, orchestrator/bakeoff/lock error messages, `README.md`, and `SKILL.md` to **Rika Domain**, while strictly preserving SQLite `rooms`/`room_id`/internal DB strings, TOML `[room]`, JSON `"room"` key, `"not initialized"` substrings, CLI subcommand names, and MCP tool names/schemas.
7. **Governance & test execution rules:** Do NOT initialize `ai-wrap` (`.ai-context/`); pass external scratch paths to `pytest --basetemp` and `uv build --wheel --out-dir`; run `uv run --offline pytest -v -W error`; use `httpx.AsyncClient(transport=httpx.ASGITransport(...))` in ASGI tests; use `_strip_ansi` in Typer `--help` assertions.

## Review Focus

1. **Dangling symlink / junction on `.rika` or `.rika/config.toml` with `missing_is_ok=True`:** `save_config()` and `POST /api/agents/{agent_name}` must reject dangling symlinks/junctions before creating or replacing files (`SymlinkEscapeError` -> `403`), even across Windows case differences -> pinned in Task 1 (`tests/test_config.py::test_save_config_rejects_dangling_symlink_and_symlink_dir`) and Task 5 (`tests/test_ui_server.py::test_update_agent_rejects_symlinked_config_with_403`).
2. **Rollback on first `_write_tx()` against legacy `v0.2.0` SQLite DB:** If the first write transaction on an unmigrated DB rolls back (`LeaseError` or caller exception), `self._schema_migrated` stays `False` so the next valid write migrates cleanly without `no such column`, while `ReadOnlyDatabase` reads unmigrated DBs with zero writes -> pinned in Task 2 (`tests/test_db.py::test_legacy_migration_rollback_does_not_poison_migrated_flag`).
3. **Manual `.rika/config.toml` drift across `ReadOnlyDatabase`, `set_agent_health`, and `evaluate_session_resume`:** Manually editing or clearing `model`/`effort` in `.rika/config.toml` must immediately project `reported_model=None` and `turns=0` in `queries.py` without SQLite writes, invalidate active sessions in `evaluate_session_resume`, and clear `reported_model` on `OK` turns where the CLI omits `model` -> pinned in Task 2 (`tests/test_db.py::test_set_agent_health_provenance_and_drift`, `tests/test_prompts.py::test_evaluate_session_resume_invalidates_on_model_or_effort_change`) and Task 4 (`tests/test_queries.py::test_queries_project_none_reported_model_and_zero_turns_on_config_drift`).
4. **Discovery cache survival across `Save`, lock-free `cache_only: true`, and TOCTOU guard:** `POST /api/agents/{agent_name}` changing `model`/`effort`/`enabled` must NOT invalidate the `(name, adapter, binary)` discovery cache, `POST /api/models/discover` with `cache_only: true` must never wait on `discovery_lock` or spawn subprocesses, and concurrent `config.toml` adapter/binary mutation during a probe must not populate stale cache -> pinned in Task 5 (`tests/test_ui_server.py::test_discover_models_cache_survives_agent_save_and_cache_only_is_lock_free`).
5. **1 Hz SSE DOM reconciliation, dropdown stability, and phase/lease/quorum action locking in `app.js`:** Repeated `snapshot` SSE events must reconcile `<li data-agent="...">` strictly in place without detaching nodes, losing open `.agent-editor` inputs/drafts, or rewriting unchanged `<datalist>`/`<select>` options, while `updateActionAvailability` disables `Phase Actions` on `lease_active: true` or `effective_quorum === 0` -> pinned in Task 6 (`tests/test_ui_static.py::test_app_js_agent_reconciliation_preserves_drafts_and_enforces_phase_actions`).

---

### Task 1: Shared Filesystem Safety (`fs_safety.py`) & Config Validation / `save_config`

**Files:**
- Create: `src/rika/fs_safety.py`
- Modify: `src/rika/config.py:1-165`
- Modify: `src/rika/blackboard.py:1-95`
- Modify: `src/rika/queries.py:1-130,205-220,735-759`
- Test: `tests/test_config.py`, `tests/test_queries.py`

**Interfaces:**
- Consumes: existing `RoomConfig`, `AgentProfileConfig`, `RikaConfig`, `load_config`, `QueryError`, `RoomNotInitializedError`
- Produces:
  - `rika.fs_safety`: `SymlinkEscapeError(OSError)`, `is_link_or_junction(path: Path) -> bool`, `norm_path(path: Path) -> Path`, `is_within(child_real: Path, anchor_real: Path) -> bool`, `same_real(a: Path, b: Path) -> bool`, `assert_contained_dir(target: Path, anchor: Path, *, missing_is_ok: bool = False, missing_exc: type[Exception] = FileNotFoundError, missing_msg: str | None = None, error_cls: type[Exception] = SymlinkEscapeError) -> Path | None`, `assert_contained_file(target: Path, anchor: Path, *, missing_is_ok: bool = False, missing_exc: type[Exception] = FileNotFoundError, missing_msg: str | None = None, error_cls: type[Exception] = SymlinkEscapeError) -> Path | None`, `atomic_write_text(path: Path, content: str) -> None`
  - `rika.blackboard`: re-exports `atomic_write_text` imported from `rika.fs_safety`
  - `rika.queries`: `ForbiddenPathError(QueryError, SymlinkEscapeError)`, `_UNINIT_MSG = "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."`, public `assert_contained_rika_dir(repo_root: Path) -> tuple[Path, Path]` and `assert_contained_regular_file(path: Path, real_anchor: Path, *, missing_is_ok: bool = False, missing_exc: type[QueryError] = RoomNotInitializedError) -> Path | None` exported in `__all__` (preserving `_assert_contained_rika_dir` / `_assert_contained_regular_file` aliases)
  - `rika.config`: `MODEL_ID_RE`, `SUPPORTED_EFFORTS_BY_ADAPTER`, `get_supported_efforts(adapter: str) -> tuple[str, ...]`, `RoomConfig.smoke_timeout_sec: int = Field(default=90, ge=1)`, `AgentProfileConfig.model: str = ""`, `AgentProfileConfig.effort: str = ""`, `save_config(rika_dir: Path, cfg: RikaConfig) -> Path`

- [ ] **Step 1: Write failing tests in `tests/test_config.py` and `tests/test_queries.py`**

```python
# tests/test_config.py
def test_wave5_config_defaults_and_model_effort_validation(tmp_path: Path) -> None:
    cfg = RikaConfig()
    assert cfg.room.smoke_timeout_sec == 90
    with pytest.raises(ValidationError):
        RikaConfig(room={"smoke_timeout_sec": 0})

    ok_agent = AgentProfileConfig(
        adapter="claude",
        model="  anthropic/claude-opus-4-6  ",
        effort="  HIGH ",
    )
    assert ok_agent.model == "anthropic/claude-opus-4-6"
    assert ok_agent.effort == "high"
    assert AgentProfileConfig(adapter="codex", effort="minimal").effort == "minimal"
    assert AgentProfileConfig(adapter="unknown_cli", effort="").effort == ""

    for bad_model in ("/abs/model", "bad\\model", "a..b", "-flag", "has space", "line\n", "a" * 129):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter="agy", model=bad_model)

    for bad_adapter, bad_effort in (("agy", "minimal"), ("claude", "minimal"), ("claude", "none"), ("unknown_cli", "low")):
        with pytest.raises(ValidationError):
            AgentProfileConfig(adapter=bad_adapter, effort=bad_effort)

    # Legacy config without Wave 5 fields still loads cleanly with defaults.
    legacy_dir = tmp_path / ".rika"
    legacy_dir.mkdir()
    (legacy_dir / "config.toml").write_text("[room]\nmin_quorum = 3\n", encoding="utf-8")
    loaded = load_config(legacy_dir)
    assert loaded.room.min_quorum == 3
    assert loaded.room.smoke_timeout_sec == 90
    assert loaded.agents["agy"].model == "" and loaded.agents["agy"].effort == ""


def test_save_config_rejects_dangling_symlink_and_symlink_dir(tmp_path: Path) -> None:
    from rika.config import save_config
    from rika.fs_safety import SymlinkEscapeError

    fresh_dir = tmp_path / "fresh" / ".rika"
    written = save_config(fresh_dir, RikaConfig())
    assert written == fresh_dir / "config.toml" and written.is_file()

    # Dangling symlink at config.toml rejected even before file creation.
    dangling_dir = tmp_path / "dangling" / ".rika"
    dangling_dir.mkdir(parents=True)
    try:
        os.symlink(tmp_path / "outside.toml", dangling_dir / "config.toml")
    except OSError:
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises(SymlinkEscapeError):
        save_config(dangling_dir, RikaConfig())

    sym_dir = tmp_path / "sym" / ".rika"
    sym_dir.parent.mkdir(parents=True)
    os.symlink(dangling_dir, sym_dir, target_is_directory=True)
    with pytest.raises(SymlinkEscapeError):
        save_config(sym_dir, RikaConfig())
```

Add to `tests/test_queries.py`:
```python
def test_forbidden_path_error_subclasses_symlink_escape_error() -> None:
    from rika.fs_safety import SymlinkEscapeError
    from rika.queries import ForbiddenPathError, assert_contained_regular_file, assert_contained_rika_dir

    assert issubclass(ForbiddenPathError, QueryError)
    assert issubclass(ForbiddenPathError, SymlinkEscapeError)
    assert callable(assert_contained_rika_dir) and callable(assert_contained_regular_file)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --offline pytest tests/test_config.py tests/test_queries.py -k "wave5_config or dangling_symlink or forbidden_path_error" -v --basetemp C:\Temp\rika-pytest-t1`
Expected: FAIL with `ModuleNotFoundError: No module named 'rika.fs_safety'` or validation not enforced.

- [ ] **Step 3: Create `src/rika/fs_safety.py` (stdlib-only leaf)**

Implement:
- `SymlinkEscapeError(OSError)`
- `is_link_or_junction(path: Path) -> bool` checking `path.is_symlink()` and `os.path.isjunction(path)` when present
- `norm_path(path: Path) -> Path`, `is_within(child_real: Path, anchor_real: Path) -> bool`, `same_real(a: Path, b: Path) -> bool`
- `assert_contained_dir(target, anchor, *, missing_is_ok=False, missing_exc=FileNotFoundError, missing_msg=None, error_cls=SymlinkEscapeError) -> Path | None`: check `is_link_or_junction(target)` BEFORE `missing_is_ok`; resolve `real_anchor = Path(os.path.realpath(anchor))` (without rejecting symlinked `anchor`) and `real_target = Path(os.path.realpath(target))`; check `same_real(real_target, real_anchor) or not is_within(real_target, real_anchor)` BEFORE `if not real_target.exists():`; if missing, return `None` when `missing_is_ok` else raise `missing_exc`; verify `real_target.is_dir()` and return canonical `real_target` (preserving original case, not `norm_path`)
- `assert_contained_file(target, anchor, *, missing_is_ok=False, missing_exc=FileNotFoundError, missing_msg=None, error_cls=SymlinkEscapeError) -> Path | None`: check `is_link_or_junction(anchor)` AND `is_link_or_junction(target)` BEFORE `missing_is_ok`; resolve `real_path = Path(os.path.realpath(target))`; reject if `same_real(real_path, anchor_real) or not is_within(real_path, anchor_real)`; if not `real_path.exists()`, return `None` when `missing_is_ok` else raise `missing_exc(missing_msg or f"File not found: {target}")`; reject non-regular files and return canonical `real_path` (preserving original case)
- `atomic_write_text(path: Path, content: str) -> None`: coerce `path = Path(path)`, call `path.parent.mkdir(parents=True, exist_ok=True)`, write UTF-8 LF via temp file in `path.parent`, flush, `os.fsync`, `os.replace`, and cleanup on error

- [ ] **Step 4: Update `src/rika/config.py`, `src/rika/blackboard.py`, and `src/rika/queries.py`**

In `src/rika/config.py`:
- Import `model_validator` from `pydantic` and `atomic_write_text, assert_contained_dir, assert_contained_file` from `rika.fs_safety`.
- Add `MODEL_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}\Z")` and `SUPPORTED_EFFORTS_BY_ADAPTER: dict[str, tuple[str, ...]] = {"agy": ("none", "low", "medium", "high", "xhigh", "max"), "codex": ("none", "minimal", "low", "medium", "high", "xhigh", "max"), "claude": ("low", "medium", "high", "xhigh", "max")}`, plus `get_supported_efforts(adapter: str) -> tuple[str, ...]`.
- Add `RoomConfig.smoke_timeout_sec: int = Field(default=90, ge=1)`.
- Add `model: str = ""` and `effort: str = ""` to `AgentProfileConfig` with `@model_validator(mode="after")` rejecting control characters (`any(ord(ch) < 32 or ord(ch) == 127 for ch in raw)`) on raw `self.model` and `self.effort` **before** calling `.strip()`, then trimming whitespace / lowercasing `effort`, and enforcing `".." not in self.model`, `MODEL_ID_RE.fullmatch(self.model)` when non-empty, and `self.effort in get_supported_efforts(self.adapter)` when `self.effort` is non-empty (unknown adapter allowed when `effort == ""`).
- Replace duplicate `_atomic_write_text` with `atomic_write_text` from `fs_safety`; implement `save_config(rika_dir: Path, cfg: RikaConfig) -> Path` validating `rika_dir` (`missing_is_ok=True`) and `rika_dir / "config.toml"` (`missing_is_ok=True`) before `atomic_write_text(config_path, tomli_w.dumps(cfg.model_dump()))`; delegate `write_default_config(rika_dir)` to `save_config(rika_dir, RikaConfig())`.

In `src/rika/blackboard.py`:
- Replace the duplicate `atomic_write_text` definition with `from rika.fs_safety import atomic_write_text` (keep it exported/available to all callers).

In `src/rika/queries.py`:
- Update `_UNINIT_MSG = "Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."`, and update the two `"Rika room is not initialized..."` strings in `resolve_repo_root` (`src/rika/queries.py:208,213`) to `"Rika domain is not initialized..."`.
- Subclass `class ForbiddenPathError(QueryError, SymlinkEscapeError):`.
- Implement public `assert_contained_rika_dir` and `assert_contained_regular_file` wrapping `fs_safety.assert_contained_dir` and `fs_safety.assert_contained_file` with `error_cls=ForbiddenPathError` and preserving `_assert_contained_rika_dir` / `_assert_contained_regular_file` aliases plus `is_within` (`_is_within`), `same_real` (`_same_real`), `is_link_or_junction` (`_is_link_or_junction`), `norm_path` (`_norm_path`) delegation and `__all__` exports.

- [ ] **Step 5: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_config.py tests/test_queries.py tests/test_blackboard.py -v -W error --basetemp C:\Temp\rika-pytest-t1`
Expected: PASS

```powershell
git add src/rika/fs_safety.py src/rika/config.py src/rika/blackboard.py src/rika/queries.py tests/test_config.py tests/test_queries.py
git commit -m "feat: add fs_safety leaf, model/effort config validation, and smoke_timeout_sec"
```

---

### Task 2: Rollback-Safe SQLite Migration, Provenance `reported_model` & Session Config-Drift Invalidation

**Files:**
- Modify: `src/rika/db.py:1-100,225-285,444-460,556-730,854-1105`
- Modify: `src/rika/prompts.py:90-165`
- Modify: `src/rika/orchestrator.py:90-105,549-645,927-1095,1212-1225,1334-1356`
- Modify: `src/rika/bakeoff.py:517-585`
- Test: `tests/test_db.py`, `tests/test_prompts.py`, `tests/test_orchestrator.py`, `tests/test_bakeoff.py`

**Interfaces:**
- Consumes: `rika.config.RikaConfig`, `rika.blackboard.redact_secrets` (NOTE: `blackboard.py` imports `Database` from `rika.db` at top level, so `db.py` MUST import `redact_secrets` lazily inside `_normalize_reported_model()` — never at `db.py` module top level!)
- Produces:
  - `rika.db.Database`: `verify_lease_held(self, lease_token: str, room_id: str = "default") -> None`, `lease_session(self, command: str, owner_pid: int, owner_create_time: float | None, *, ttl_sec: int = 60, room_id: str = "default") -> Iterator[str]`, `reconcile_agent_config_drift(self, agent_name: str, *, configured_model: str, configured_effort: str, lease_token: str, room_id: str = "default") -> bool`, updated `set_agent_health(..., *, reported_model: str | None = None, configured_model: str = "", configured_effort: str = "", clear_reported_model: bool = False, clear_on_provenance_mismatch: bool = False)`, updated `upsert_session(..., model: str = "", effort: str = "")`
  - `rika.db._ReadQueryMixin.is_lease_active(self, room_id: str = "default", now_utc: datetime | None = None) -> bool`
  - `rika.prompts.evaluate_session_resume(..., current_model: str = "", current_effort: str = "") -> SessionDecision`

- [ ] **Step 1: Write failing tests in `tests/test_db.py`, `tests/test_prompts.py`, `tests/test_orchestrator.py`, `tests/test_bakeoff.py`**

```python
# tests/test_db.py
def test_legacy_migration_rollback_does_not_poison_migrated_flag(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(db_path)
    # Minimal v0.2.0 schema omitting reported_model, reported_for_*, model, effort:
    conn.executescript("""
        CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL);
        CREATE TABLE active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL);
        CREATE TABLE agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (room_id, agent_name));
        CREATE TABLE agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT);
        INSERT INTO rooms VALUES ('default', 'default', 'INIT', 'IDLE', 0, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO agent_health VALUES ('default', 'agy', 'READY', NULL, NULL, '2026-01-01T00:00:00Z');
    """)
    conn.commit()
    conn.close()

    mtime_before = db_path.stat().st_mtime_ns
    ro = ReadOnlyDatabase(db_path)
    assert ro.is_lease_active() is False
    health = ro.list_agent_health()
    assert health[0]["reported_model"] is None and health[0]["reported_for_model"] is None
    assert ro.get_active_session("agy") is None
    assert db_path.stat().st_mtime_ns == mtime_before

    db = Database(db_path)
    # 1) Uninitialized DB instance failing via caller error inside first _write_tx must NOT set _schema_migrated=True.
    with pytest.raises(RuntimeError, match="abort"):
        with db._write_tx():
            raise RuntimeError("abort")
    assert db._schema_migrated is False

    # 2) Valid write succeeds and completes ALTER TABLE migration cleanly.
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
    assert db._schema_migrated is True
    assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"


def test_set_agent_health_provenance_and_drift(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        # clear_reported_model=True must clear all three reported_* columns (no COALESCE bug).
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model=None, configured_model="", configured_effort="", clear_reported_model=True,
        )
        h = db.get_agent_health("agy")
        assert h["reported_model"] is None and h["reported_for_model"] is None and h["reported_for_effort"] is None

        # Non-OK failure preserves matching provenance, clears mismatched provenance, and re-sets expired cooldowns without dropping reported_model.
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        db.set_agent_health(
            "agy", "RATE_LIMITED", cooldown_until="2000-01-01T00:00:00Z", last_error="429", lease_token=tok,
            reported_model=None, configured_model="gemini-4-carbon-low", configured_effort="low", clear_on_provenance_mismatch=True,
        )
        assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"
        db.set_agent_health(
            "agy", "ERROR", last_error="err", lease_token=tok,
            reported_model=None, configured_model="other-model", configured_effort="low", clear_on_provenance_mismatch=True,
        )
        assert db.get_agent_health("agy")["reported_model"] is None

        db.upsert_session("agy", "sess-1", 1, 1, 0, str(tmp_path), "OK", "2026-12-15T00:00:00Z", lease_token=tok, model="gemini-4-carbon-low", effort="low")
        assert db.reconcile_agent_config_drift("agy", configured_model="", configured_effort="low", lease_token=tok) is True
        assert db.get_active_session("agy") is None
```

Add to `tests/test_prompts.py`:
```python
def test_evaluate_session_resume_invalidates_on_model_or_effort_change(tmp_path: Path) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    sess = {
        "cli_session_id": "sid-1", "last_turn_status": "OK", "decisions_rev": 0,
        "turn_count": 1, "cwd": str(tmp_path), "last_turn_at": "2026-12-15T11:59:00Z",
        "last_seen_seq": 1, "model": "gemini-4-carbon-low", "effort": "low",
    }
    assert evaluate_session_resume(sess, room_decisions_rev=0, current_cwd=tmp_path, session_cache_ttl_sec=270, max_session_turns=6, now_utc=now, current_model=" gemini-4-carbon-low ", current_effort="LOW").use_resume is True
    dec = evaluate_session_resume(sess, room_decisions_rev=0, current_cwd=tmp_path, session_cache_ttl_sec=270, max_session_turns=6, now_utc=now, current_model="", current_effort="low")
    assert dec.use_resume is False and "model/effort" in dec.reason
```

Also add targeted assertions in `tests/test_orchestrator.py` (config drift archives prior session, forces fresh `build_discussion_prompt`, persists `reported_model` + session `model`/`effort`, clears stale `reported_model` when next `OK` turn omits `model`) and `tests/test_bakeoff.py` (`_record_turn_outcome` passes `reported_model`/`configured_model`/`configured_effort`).

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_db.py tests/test_prompts.py -k "legacy_migration_rollback or provenance_and_drift or invalidates_on_model_or_effort" -v --basetemp C:\Temp\rika-pytest-t2`
Expected: FAIL (`AttributeError` / missing parameters).

- [ ] **Step 3: Implement SQLite migration, provenance tracking, lease helpers & `is_lease_active` in `src/rika/db.py`**

Implement cleanly in `src/rika/db.py`:
- Add `reported_model TEXT`, `reported_for_model TEXT`, `reported_for_effort TEXT` to `agent_health` and `model TEXT`, `effort TEXT` to `agent_sessions` in `_SCHEMA_STATEMENTS`.
- Update `_default_agent_health()` and add `_normalize_health_row(row)` calling `setdefault` for `"reported_model": None`, `"reported_for_model": None`, `"reported_for_effort": None`; call `_normalize_health_row` from `_project_health_row`, `Database.get_agent_health`, and `Database.list_agent_health` so unmigrated `v0.1.0`/`v0.2.0` DBs read safely with zero writes.
- Add `_ensure_schema_migrations(conn: sqlite3.Connection) -> bool`: check `PRAGMA table_info(agent_health)` and `PRAGMA table_info(agent_sessions)`; if either table does not exist yet (0 rows from `PRAGMA table_info`), alter only whichever table exists and return `False`; add missing columns via `ALTER TABLE ... ADD COLUMN ... TEXT`; return `True` only when both tables exist with all 5 Wave 5 columns.
- In `Database.__init__`: set `self._schema_migrated = False` and `self._migration_lock = threading.Lock()`.
- In `Database._write_tx()`: run `self.assert_lease_held(conn, lease_token, room_id=room_id)` FIRST; then acquire `self._migration_lock` strictly around checking `if not self._schema_migrated: migrated_now = _ensure_schema_migrations(conn)` and release `self._migration_lock` before `yield conn`; in the `else:` branch after `conn.execute("COMMIT")`, set `if migrated_now:` under `self._migration_lock` `self._schema_migrated = True`. In `init_schema()`: after executing `_SCHEMA_STATEMENTS` inside `with self._write_tx() as conn:`, capture `migrated = _ensure_schema_migrations(conn)` (handles both fresh and upgraded DBs cleanly), then **after** exiting the `with` block (post-commit), set `if migrated:` under `self._migration_lock` `self._schema_migrated = True`.
- Add `verify_lease_held`, `lease_session` (`@contextmanager`, suppressing `LeaseError` in `finally:` on `release_lease`), and `_ReadQueryMixin.is_lease_active` reusing `_is_lease_row_live`.
- Extend `set_agent_health` with lazy `from rika.blackboard import redact_secrets` in `_normalize_reported_model()`, normalizing `configured_model = configured_model.strip()` and `configured_effort = configured_effort.strip().lower()`, and implementing the exact 4 atomic branches (`clear_reported_model=True` sets all 3 `reported_*` columns to `NULL`; non-empty `reported_model` writes `reported_model`, `reported_for_model = configured_model`, `reported_for_effort = configured_effort` as strings — `""` when default CLI, never `NULL`; `clear_on_provenance_mismatch=True` checks existing provenance via in-tx `SELECT`; else preserve).
- Implement `reconcile_agent_config_drift` and extend `upsert_session(..., model: str = "", effort: str = "")`.

- [ ] **Step 4: Wire `prompts.py`, `orchestrator.py`, and `bakeoff.py`**

- In `src/rika/prompts.py`: extend `evaluate_session_resume(..., current_model: str = "", current_effort: str = "")`, normalize stored vs current `model` (`.strip()`) and `effort` (`.strip().lower()`), returning `_fresh_decision("model/effort config changed")` on mismatch.
- In `src/rika/orchestrator.py`: add `configured_model: str = ""` and `configured_effort: str = ""` with defaults on `_PreparedTurn` (`src/rika/orchestrator.py:92-101`) so direct construction in existing tests remains valid; in `_prepare_agent_turns`, after evaluating `decision = evaluate_session_resume(active_session, ..., current_model=profile.model, current_effort=profile.effort)`, call `archived_drift = db.reconcile_agent_config_drift(name, configured_model=profile.model, configured_effort=profile.effort, lease_token=lease_token)` unconditionally for each active agent (cleaning mismatched session OR health provenance even when `force_fresh=True`), then if `active_session is not None and not decision.use_resume and not archived_drift`, call `db.archive_session(name, lease_token=lease_token)`; in `_record_turn_ok_updates`, pass `reported_model=res.reported_model, configured_model=turn.configured_model, configured_effort=turn.configured_effort, clear_reported_model=(not res.reported_model)` into `db.set_agent_health` and `model=turn.configured_model, effort=turn.configured_effort` into `db.upsert_session`; in `_persist_non_ok_outcomes`, add optional `turns_by_agent: dict[str, _PreparedTurn] | None = None` (falling back to `cfg.agents.get(name)` when `turns_by_agent` is `None` or missing `name`) and pass `reported_model=res.reported_model, configured_model=..., configured_effort=..., clear_on_provenance_mismatch=True` into `db.set_agent_health`.
- In `src/rika/bakeoff.py`: pass `reported_model`, `configured_model`, `configured_effort`, and `clear_reported_model` / `clear_on_provenance_mismatch` in `_record_turn_outcome`.

- [ ] **Step 5: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_db.py tests/test_prompts.py tests/test_orchestrator.py tests/test_bakeoff.py -v -W error --basetemp C:\Temp\rika-pytest-t2`
Expected: PASS

```powershell
git add src/rika/db.py src/rika/prompts.py src/rika/orchestrator.py src/rika/bakeoff.py tests/test_db.py tests/test_prompts.py tests/test_orchestrator.py tests/test_bakeoff.py
git commit -m "feat: add rollback-safe sqlite migrations, reported_model provenance, and session drift reset"
```

---

### Task 3: Adapter Model/Effort Flags, `init.model`, `_run_probe`, `discover_models()` & Smoke Timeout

**Files:**
- Modify: `src/rika/adapters/base.py:55-120,230-481`
- Modify: `src/rika/adapters/agy.py:14-176`
- Modify: `src/rika/adapters/codex.py:14-172`
- Modify: `src/rika/adapters/claude.py:14-172`
- Modify: `src/rika/adapters/__init__.py:1-50`
- Test: `tests/test_adapters.py:180-210,824-855` (update `fake_codex` stubs for `["doctor", "--json"]` + add Wave 5 tests)

**Interfaces:**
- Consumes: `rika.config.MODEL_ID_RE`, `AgentProfileConfig.{model, effort}`, `resolve_binary`, `rika.blackboard.redact_secrets`, `rika.proc.run_subprocess`
- Produces:
  - `rika.adapters.base` & `rika.adapters`: `ModelOption(BaseModel)`, `AgentDiscoveryResult(BaseModel)`, extended `AdapterHealth` (`configured_model`, `configured_effort`, `detected_default_model`), `TurnResult` (`reported_model`), `ParsedTurnOutcome` (`reported_model`)
  - `BaseAdapter` & `CliAdapterBase`: `check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth`, `discover_models(self) -> AgentDiscoveryResult`, `_run_probe(self, argv: list[str], *, timeout_sec: float = 15.0) -> RunOutput`, `detect_default_model(self, prefix: list[str]) -> str | None`

- [ ] **Step 1: Update `tests/test_adapters.py` `fake_codex` stubs & write failing Wave 5 adapter tests**

First update existing `fake_codex` scripts at `tests/test_adapters.py:180` and `tests/test_adapters.py:827` to handle `args == ["doctor", "--json"]` (printing `'{"checks":{"config.load":{"details":{"model":"gpt-6.3-astra"}}}}'` and exiting `0`) because `check_health()` now calls `detect_default_model(prefix)` when `not self.profile.model`.

Add failing tests in `tests/test_adapters.py`:
```python
def test_adapters_wire_model_and_effort_flags_matching_adapter_notes(tmp_path: Path) -> None:
    agy = AgyAdapter("agy", AgentProfileConfig(adapter="agy", model="gemini-4-carbon-low", effort="low"))
    agy_argv = agy.build_turn_argv(["agy"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    assert agy_argv[-4:] == ["--model", "gemini-4-carbon-low", "--effort", "low"]

    codex = CodexAdapter("codex", AgentProfileConfig(adapter="codex", model="gpt-6.3-astra", effort="minimal"))
    fresh_argv = codex.build_turn_argv(["codex"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    resume_argv = codex.build_turn_argv(["codex"], "READ_ONLY", tmp_path, tmp_path, "tid-1", 90)
    for argv in (fresh_argv, resume_argv):
        assert argv[-1] == "-"
        assert argv.index("-m") < len(argv) - 1 and argv[argv.index("-m") + 1] == "gpt-6.3-astra"
        assert 'model_reasoning_effort="minimal"' in argv and argv.index("--config") < len(argv) - 1

    claude = ClaudeAdapter("claude", AgentProfileConfig(adapter="claude", model="opus", effort="xhigh"))
    claude_argv = claude.build_turn_argv(["claude"], "READ_ONLY", tmp_path, tmp_path, None, 90)
    assert claude_argv[-4:] == ["--model", "opus", "--effort", "xhigh"]


def test_agy_parser_captures_init_model_and_codex_claude_leave_reported_none(tmp_path: Path) -> None:
    p = _AgyTurnParser()
    p.on_stdout_line(json.dumps({"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-carbon-low"}}))
    assert p.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model == "gemini-4-carbon-low"

    p_null = _AgyTurnParser()
    p_null.on_stdout_line(json.dumps({"event": "init", "conversation_id": "c2", "init": None}))
    assert p_null.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None

    cp = _CodexTurnParser(tmp_path / "codex_raw.md")
    cp.on_stdout_line(json.dumps({"type": "thread.started", "thread_id": "t1", "model": "ignored"}))
    assert cp.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None

    clp = _ClaudeTurnParser()
    clp.on_stdout_line(json.dumps({"type": "result", "session_id": "s1", "result": "ok", "model": "ignored"}))
    assert clp.finalize(RunOutput(exit_code=0, stdout="", stderr="", timed_out=False, duration_ms=10, pid=1, pgid=None)).reported_model is None


def test_discover_models_and_smoke_timeout_forwarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_agy = _write_fake_cli(
        tmp_path, "agy",
        "import sys\n"
        "if sys.argv[1:] == ['models']: print('Fetching available models...'); print('gemini-4-carbon-low\\tGemini 4 Carbon'); print('sk-leaktoken1234\\tLeaked'); sys.exit(0)\n"
    )
    fake_codex = _write_fake_cli(
        tmp_path, "codex",
        "import json, sys\n"
        "if sys.argv[1:] == ['doctor', '--json']: print(json.dumps({'checks': {'config.load': {'details': {'model': 'gpt-6.3-astra'}}}})); sys.exit(0)\n"
    )
    fake_claude = _write_fake_cli(tmp_path, "claude", "import sys; sys.exit(0)\n")
    _patch_fake_binary(monkeypatch, {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude})

    agy_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert agy_res.available is True and [m.id for m in agy_res.models] == ["gemini-4-carbon-low"]

    codex_res = asyncio.run(CodexAdapter("codex", AgentProfileConfig(adapter="codex")).discover_models())
    assert codex_res.available is True and codex_res.default_model == "gpt-6.3-astra"

    claude_res = asyncio.run(ClaudeAdapter("claude", AgentProfileConfig(adapter="claude")).discover_models())
    assert [m.id for m in claude_res.models] == ["sonnet", "opus", "fable"]

    # check_health skips detect_default_model when profile.model is set & forwards smoke_timeout_sec
    seen_timeouts: list[int] = []
    adapter = AgyAdapter("agy", AgentProfileConfig(adapter="agy", model="gemini-4-carbon-low"))
    async def _fake_turn(*args, **kwargs):
        seen_timeouts.append(kwargs["timeout_sec"])
        return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
    monkeypatch.setattr(adapter, "run_turn", _fake_turn)
    monkeypatch.setattr(adapter, "_run_probe", lambda *a, **k: asyncio.sleep(0, result=RunOutput(exit_code=0, stdout="1.5.31", stderr="", timed_out=False, duration_ms=1, pid=1, pgid=None)))
    health = asyncio.run(adapter.check_health(smoke=True, smoke_timeout_sec=120))
    assert seen_timeouts == [120] and health.configured_model == "gemini-4-carbon-low" and health.detected_default_model is None
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_adapters.py -k "wire_model_and_effort or init_model or discover_models_and_smoke" -v --basetemp C:\Temp\rika-pytest-t3`
Expected: FAIL (`AttributeError` / missing models/flags).

- [ ] **Step 3: Update `src/rika/adapters/base.py` and `src/rika/adapters/__init__.py`**

In `src/rika/adapters/base.py`:
- Add `configured_model: str | None = None`, `configured_effort: str | None = None`, `detected_default_model: str | None = None` to `AdapterHealth`.
- Add `reported_model: str | None = None` to `TurnResult` and `ParsedTurnOutcome`.
- Add `ModelOption(BaseModel)` (`id: str`, `label: str`) and `AgentDiscoveryResult(BaseModel)` (`agent_name: str`, `adapter: str`, `available: bool`, `default_model: str | None = None`, `models: list[ModelOption] = Field(default_factory=list)`, `detail: str = ""`).
- Add `_validate_discovered_model_id(raw: Any) -> str | None` (check `isinstance(raw, str)`, strip, run `redact_secrets()`, accept only if unchanged AND `MODEL_ID_RE.fullmatch(val)` AND `".." not in val`).
- Update `BaseAdapter.check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90)` and add `discover_models(self) -> AgentDiscoveryResult`.
- In `CliAdapterBase`: add `_run_probe` using `tempfile.TemporaryDirectory(prefix="rika_probe_")` and `env={"RIKA_NESTED": "1"}` via `run_subprocess`; use `_run_probe` unconditionally in `check_health` for `--version` and auth; call `await self.detect_default_model(prefix)` ONLY when `not self.profile.model`; pass `timeout_sec=max(1, int(smoke_timeout_sec))` into `run_turn`; add `discover_models` template calling `_discover_models_with_prefix(prefix)`; set redacted `reported_model` (if `isinstance(parsed.reported_model, str)`) on all `TurnResult` return paths in `run_turn()`.
- Export `ModelOption` and `AgentDiscoveryResult` in `src/rika/adapters/__init__.py`.

- [ ] **Step 4: Update `agy.py`, `codex.py`, and `claude.py`**

- `agy.py`: append `["--model", self.profile.model]` / `["--effort", self.profile.effort]`; parse `init.model` in `_AgyTurnParser`; implement `_discover_models_with_prefix` wrapping `await self._run_probe([*prefix, "models"])` in `try ... except OSError as exc:` (degrading to `available=False`, `detail=redact_secrets(str(exc))[:200]`), skipping blank/tab-less lines, deduplicating repeated model IDs (preserving first occurrence), validating IDs via `_validate_discovered_model_id`, and redacting/bounding (`<= 200` chars) `label`/`detail`.
- `codex.py`: insert `["-m", self.profile.model]` and `["--config", f'model_reasoning_effort="{self.profile.effort}"']` strictly before trailing `"-"` on both `exec` and `exec resume`; leave `reported_model=None`; implement shared `_probe_codex_default_model(prefix)` wrapping `await self._run_probe([*prefix, "doctor", "--json"])` in `try ... except OSError as exc:` (returning `(False, None, redact_secrets(str(exc))[:200])`), using defensive `isinstance(..., dict)` checks for both `detect_default_model` and `_discover_models_with_prefix`.
- `claude.py`: append `["--model", self.profile.model]` / `["--effort", self.profile.effort]`; leave `reported_model=None`; implement `_discover_models_with_prefix` returning `[ModelOption(id="sonnet", label="sonnet (Claude alias)"), ModelOption(id="opus", label="opus (Claude alias)"), ModelOption(id="fable", label="fable (Claude alias)")]` with `available=True`.

- [ ] **Step 5: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_adapters.py -v -W error --basetemp C:\Temp\rika-pytest-t3`
Expected: PASS

```powershell
git add src/rika/adapters/__init__.py src/rika/adapters/base.py src/rika/adapters/agy.py src/rika/adapters/codex.py src/rika/adapters/claude.py tests/test_adapters.py
git commit -m "feat: wire verified model/effort flags, model discovery, and smoke timeout in adapters"
```

---

### Task 4: Uniform Queries (`queries.py`) & Layer 1 Settings / Discovery (`settings.py`)

**Files:**
- Modify: `src/rika/queries.py:408-605`
- Create: `src/rika/settings.py`
- Modify / Create Tests: `tests/test_queries.py:627-640` (update exact keys to include `"lease_active"`), `tests/test_settings.py`

**Interfaces:**
- Consumes: `fs_safety`, `config.{AGENT_NAME_RE, AgentProfileConfig, RikaConfig, get_supported_efforts, save_config}`, `db.{Database, LeaseError, ReadOnlyDatabase}`, `adapters.get_adapter`, `blackboard.redact_secrets`, `proc.{get_process_create_time, reap_process_tree}`
- Produces:
  - `rika.queries._build_summary_components()` adding `configured_model`, `configured_effort`, `reported_model`, `turns`, `configurable`, `effort_options` per agent
  - `rika.queries.collect_room_state()` adding `"lease_active": ro_db.is_lease_active()` and ensuring `"rounds"` sorted ascending by `round_no`
  - `rika.settings`: `_UNSET`, `update_agent_settings(repo_root: Path, agent_name: str, *, enabled: bool | Any = _UNSET, model: str | None | Any = _UNSET, effort: str | None | Any = _UNSET) -> dict[str, Any]`, `compute_discovery_fingerprint(cfg: RikaConfig) -> tuple[tuple[str, str, str], ...]`, `async def discover_domain_models(repo_root: Path) -> tuple[tuple[tuple[str, str, str], ...], dict[str, Any]]`

- [ ] **Step 1: Update `tests/test_queries.py:627` for `"lease_active"` & write failing query/settings tests**

In `tests/test_queries.py`, add `"lease_active"` to line 627's expected `set(state)` keys, and add:
```python
def test_queries_project_none_reported_model_and_zero_turns_on_config_drift(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("test", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy", "READY", lease_token=tok,
            reported_model="gemini-4-carbon-low", configured_model="gemini-4-carbon-low", configured_effort="low",
        )
        db.upsert_session("agy", "s1", 1, 3, 0, str(repo), "OK", "2026-12-15T00:00:00Z", lease_token=tok, model="gemini-4-carbon-low", effort="low")
    # Simulate manual config.toml change without touching SQLite (updating existing [agents.agy] table, never duplicating it)
    import tomllib
    import tomli_w

    cfg_raw = tomllib.loads((repo / ".rika" / "config.toml").read_text(encoding="utf-8"))
    cfg_raw["agents"]["agy"]["model"] = "other"
    cfg_raw["agents"]["agy"]["effort"] = "high"
    (repo / ".rika" / "config.toml").write_text(tomli_w.dumps(cfg_raw), encoding="utf-8")
    mtime_before = (repo / ".rika" / "state.sqlite").stat().st_mtime_ns
    summary = read_room_summary(repo)
    agy = next(a for a in summary["agents"] if a["name"] == "agy")
    assert agy["configured_model"] == "other" and agy["configured_effort"] == "high"
    assert agy["reported_model"] is None and agy["turns"] == 0
    assert agy["configurable"] is True and "minimal" not in agy["effort_options"]
    state = collect_room_state(repo)
    assert state["lease_active"] is False
    assert (repo / ".rika" / "state.sqlite").stat().st_mtime_ns == mtime_before
```

Create `tests/test_settings.py` (with standard imports `asyncio`, `os`, `Path`, `pytest`, `init_blackboard`, `AgentProfileConfig`, `load_config`, `save_config`, `Database`):
```python
def test_update_agent_settings_noop_preserves_comments_and_change_heals_state(tmp_path: Path) -> None:
    from rika.settings import compute_discovery_fingerprint, discover_domain_models, update_agent_settings

    repo = tmp_path / "repo"
    init_blackboard(repo)
    cfg_path = repo / ".rika" / "config.toml"
    cfg_path.write_text("# user comment\n" + cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("seed", os.getpid(), None) as tok:
        db.set_agent_health("agy", "READY", lease_token=tok, reported_model="m1", configured_model="other", configured_effort="")
        db.upsert_session("agy", "s1", 1, 2, 0, str(repo), "OK", "2026-12-15T00:00:00Z", lease_token=tok, model="other", effort="")

    # No-op save keeps TOML comments while still healing mismatched SQLite provenance/session.
    res_noop = update_agent_settings(repo, "agy", model=None)
    assert "# user comment" in cfg_path.read_text(encoding="utf-8") and res_noop["session_archived"] is True
    assert db.get_agent_health("agy")["reported_model"] is None

    # Fingerprint invariant across model/effort/enabled edits; sensitive to adapter/binary changes.
    fp_before = compute_discovery_fingerprint(load_config(repo / ".rika"))
    update_agent_settings(repo, "agy", enabled=False, model="gemini-4-carbon-low", effort="low")
    assert compute_discovery_fingerprint(load_config(repo / ".rika")) == fp_before
    update_agent_settings(repo, "codex", enabled=False)
    update_agent_settings(repo, "claude", enabled=False)
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", enabled=None)
    with pytest.raises(KeyError):
        update_agent_settings(repo, "missing", enabled=False)

    # Unknown adapter in discover_domain_models degrades to available=False instead of raising.
    cfg = load_config(repo / ".rika")
    cfg.agents["broken"] = AgentProfileConfig(adapter="nonexistent")
    save_config(repo / ".rika", cfg)
    _, payload = asyncio.run(discover_domain_models(repo))
    assert payload["agents"]["broken"]["available"] is False and payload["agents"]["broken"]["detail"]
```
Also include a leased-room conflict test (`LeaseError`) and `save_config` failure test verifying SQLite remains untouched in `tests/test_settings.py`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_queries.py tests/test_settings.py -v --basetemp C:\Temp\rika-pytest-t4`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.settings'` and missing agent keys).

- [ ] **Step 3: Update `src/rika/queries.py` and create `src/rika/settings.py`**

In `src/rika/queries.py`:
- Import `get_supported_efforts` from `rika.config`.
- Inside `_build_summary_components`: compute `reported_model` (redacted, projected to `None` when `profile is not None` and non-`None` `reported_for_model != profile.model` or `reported_for_effort != profile.effort`) and `turns` (projected to `0` when `profile is not None` and normalized `(session.get("model"), session.get("effort")) != (profile.model, profile.effort)`), plus `configured_model`, `configured_effort`, `configurable`, `effort_options` identically for every agent in `agents`.
- Inside `collect_room_state`: read `lease_active = ro_db.is_lease_active()` inside `with ReadOnlyDatabase(db_path).snapshot() as ro_db:` and return `"lease_active": lease_active` at top level (`rounds` already sorted by `round_no ASC` in `ro_db.list_rounds()`). Keep `read_room_summary` and `read_hot_context` top-level keys unchanged.

In `src/rika/settings.py`:
- Implement `_UNSET`, `update_agent_settings`, `compute_discovery_fingerprint`, and `discover_domain_models` exactly matching Design Doc §5.4 (`asyncio.gather`, catching `(ValueError, OSError)` per agent and capping redacted `detail` at `<= 200` chars).

- [ ] **Step 4: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_queries.py tests/test_settings.py -v -W error --basetemp C:\Temp\rika-pytest-t4`
Expected: PASS

```powershell
git add src/rika/queries.py src/rika/settings.py tests/test_queries.py tests/test_settings.py
git commit -m "feat: expose uniform model/effort/lease queries and Layer 1 settings service"
```

---

### Task 5: Web UI Endpoints (`POST /api/agents/{agent_name}`, `POST /api/models/discover`) & Unified Error Mapping

**Files:**
- Modify: `src/rika/ui_server.py:1-100,340-395,555-605,760-905`
- Test: `tests/test_ui_server.py`

**Interfaces:**
- Consumes: `rika.config.AGENT_NAME_RE`, `rika.fs_safety.SymlinkEscapeError`, `rika.queries.{assert_contained_regular_file, assert_contained_rika_dir, ForbiddenPathError, RoomNotInitializedError, ...}`, `rika.settings.{compute_discovery_fingerprint, discover_domain_models, update_agent_settings}`, `pydantic.{BaseModel, ConfigDict, ValidationError}`
- Produces:
  - Authenticated `POST /api/agents/{agent_name}` -> `200` JSON `{"agent_name", "adapter", "enabled", "configured_model", "configured_effort", "session_archived"}`
  - Authenticated `POST /api/models/discover` -> `200` JSON with `"cached": bool`
  - Unified `_error_status_for_exception(exc: Exception) -> int` and `_error_message_for_exception(exc: Exception) -> str`

- [ ] **Step 1: Write failing ASGI tests in `tests/test_ui_server.py`**

Add tests covering:
- `test_update_agent_endpoint_validation_auth_csrf_lease_and_persistence`: rejects unauth `401`, cross-origin `403`, `{}` `400`, `"enabled": null` `400`, bad agent name `400`, unknown agent `404` (unquoted message), held lease `409` (plus verify existing wrapped `LeaseError` -> `409` still passes), `200` save archives session + clears `reported_model` + persists TOML, no-op save preserves comments in `.rika/config.toml`.
- `test_update_agent_rejects_symlinked_config_with_403`: dangling symlink `.rika/config.toml` -> `403`.
- `test_discover_models_cache_survives_agent_save_and_cache_only_is_lock_free`:
  - `POST /api/models/discover` `{"refresh": true, "cache_only": true}` -> `400`.
  - Uninitialized / symlinked `.rika` returns `404` / `403` even for `{"cache_only": true}`.
  - Initial `cache_only: true` returns `{"cached": false, "discovered_at": null, "agents": null}` with 0 subprocess probes.
  - `refresh: true` populates cache (`cached: false`), then saving `model`/`effort`/`enabled` via `POST /api/agents/agy` keeps `(name, adapter, binary)` fingerprint unchanged so subsequent `cache_only: true` returns `cached: true`!
  - While a `refresh: true` probe is suspended at an `anyio.Event`, a concurrent `cache_only: true` completes immediately without blocking behind `discovery_lock`, and mutating `binary` during an active probe triggers the `fp_before != fp_after` TOCTOU guard so stale discovery is NOT cached.
- `test_serve_ui_domain_uninit_message`: verifies `"Rika domain is not initialized"` (retaining `"not initialized"`).

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_ui_server.py -v --basetemp C:\Temp\rika-pytest-t5`
Expected: FAIL (`404`/`405` on new routes).

- [ ] **Step 3: Implement endpoints & unified error mapper in `src/rika/ui_server.py`**

- Define `_AgentUpdatePayload(BaseModel)` and `_DiscoverModelsPayload(BaseModel)` with `ConfigDict(extra="forbid", strict=True)` (`model_fields_set` check in `@model_validator(mode="after")` rejecting empty `{}` and explicit `"enabled": null`; `DiscoverModelsPayload` rejecting `refresh and cache_only`).
- Implement `_error_status_for_exception(exc)` and `_error_message_for_exception(exc)` enforcing the exact precedence from Design Doc §5.5 (1. `LeaseError`/`__cause__` -> `409`; 2. `ForbiddenPathError`/`SymlinkEscapeError`/`__cause__` -> `403`; 3. `RoomNotInitializedError`/`ArtifactNotFoundError`/`FileNotFoundError`/`KeyError` -> `404`, unwrapping single-arg string `KeyError.args[0]`; 4. `ValidationError`/domain/`ValueError`/`TOMLDecodeError`/`LookupError` -> `400`; 5. `sqlite3.Error`/`OSError` -> `500`), shared by `_run_post_action`, `discover_models_endpoint`, `state_endpoint`, and `_run_plain_text_query`. *(Include `ValidationError`, `QueryError`, `SymlinkEscapeError`, `tomllib.TOMLDecodeError`, `sqlite3.Error`, `OSError` in the caught tuple for `_run_post_action` and `discover_models_endpoint`, and include `KeyError` in `_TEXT_QUERY_ERRORS` for alignment!)*
- Wire `POST /api/agents/{agent_name}` and `POST /api/models/discover` using `discovery_lock = anyio.Lock()` and immutable `cached_discovery` tuple as specified in Design Doc §5.5.
- Update `serve_ui` error strings to `"Rika domain is not initialized (missing .rika/state.sqlite). Run 'rika init' first."` and `"Failed to prepare Rika domain state: {exc}"`.

- [ ] **Step 4: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_ui_server.py -v -W error --basetemp C:\Temp\rika-pytest-t5`
Expected: PASS

```powershell
git add src/rika/ui_server.py tests/test_ui_server.py
git commit -m "feat: add lease-fenced /api/agents and cached /api/models/discover endpoints"
```

---

### Task 6: Web UI Frontend (`index.html`, `styles.css`, `app.js`) & Node VM Static Tests

**Files:**
- Modify: `src/rika/static/index.html:1-60`
- Modify: `src/rika/static/styles.css:200-443`
- Modify: `src/rika/static/app.js:1-200,560-787`
- Test: `tests/test_ui_static.py`

**Interfaces:**
- Consumes: `/api/state` (`agents[*].{configured_model,configured_effort,reported_model,turns,configurable,effort_options}`, top-level `lease_active`, `rounds` ascending), `POST /api/agents/{agent_name}`, `POST /api/models/discover`
- Produces: CSP-clean vanilla UI with Rika Domain branding, in-place 1 Hz `#agent-list` reconciler, draft-preserving `.agent-editor`, silent `cache_only` preload + `Detect Models` button, and phase/lease/quorum-aware `Phase Actions`

- [ ] **Step 1: Extend `tests/test_ui_static.py` with failing Wave 5 assertions & Node VM tests**

In `tests/test_ui_static.py`:
- Extend `test_static_ui_assets_exist_follow_csp_and_forbid_unsafe_dom` to assert `<title>Rika Domain</title>`, `Rika Domain`, `Domain State`, `detect-models-btn`, `/api/agents/`, and `/api/models/discover` exist while CSP/XSS prohibitions still pass.
- Update the Node VM `makeElement` mock in `test_app_js_inspector_seq_prevents_stale_and_cleared_overwrites` so `classList` is backed by an actual `Set` (supporting `add`, `remove`, `toggle(cls, force)`, and `contains` so `.hidden` toggling assertions work accurately), plus `dataset`, `children` getter, `setAttribute`/`getAttribute`, `title`, `type`, `id`, `htmlFor`, and `fetch` returning an immediate `Promise.resolve(...)` for `POST /api/models/discover` (`{cached: false, discovered_at: null, agents: null}`) **before** falling through to `pendingInspector.push(...)` (keeping existing `pendingInspector[0..3]` indices intact).
- Add `test_app_js_agent_reconciliation_preserves_drafts_and_enforces_phase_actions`: runs `app.js` in Node VM (with `document.querySelectorAll('button[data-action]')` returning real mocked `<button data-action="...">` elements for all 6 actions) simulating:
  1. Initial `DOMContentLoaded` disables `button[data-action]` via `updateActionAvailability(null)` and fires silent `POST /api/models/discover` `{cache_only: true}`.
  2. Opening `Configure` on an agent, editing draft `model`/`effort` inputs, then receiving a 1 Hz SSE `snapshot` keeps the exact `<li>` DOM node identity (`liBefore === liAfter`), retains draft values without calling `clearChildren` on `<datalist>`/`<select>` when signatures are unchanged, and displays `"CLI default (reported: ...)"` / mismatched `(reported: ...)` safely via `textContent`.
  3. Clicking `Cancel` clears draft; `Save` failure keeps editor & draft open; `lease_active: true` or `effective_quorum === 0` or phase transitions accurately toggle `disabled` and `title` tooltips on `council`/`critique`/`retry`/`lock`/`bakeoff`/`clean`.

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_ui_static.py -v --basetemp C:\Temp\rika-pytest-t6`
Expected: FAIL

- [ ] **Step 3: Update `index.html`, `styles.css`, and `app.js`**

- `index.html`: update `<title>Rika Domain</title>`, `<h1 class="topbar-title">Rika Domain</h1>`, `#room-name-badge` fallback `"default"`, `aria-label="Domain Controls and Agents"`, `<h2 class="card-title">Domain State</h2>`, and wrap `Agent Roster` + `<button id="detect-models-btn" type="button" class="btn btn-small btn-secondary">Detect Models</button>` in `.card-header-row`.
- `styles.css`: add compact `.agent-editor`, `.agent-editor-grid`, `.agent-discovery-detail`, etc., strictly ABOVE `.hidden { display: none; }` so `test_hidden_utility_rule_follows_all_display_declarations` passes.
- `app.js`: implement the exact `updateActionAvailability(state)`, `setActionsDisabled(disabled)`, `discoverModels({ refresh, cacheOnly, silent })`, in-place `renderAgents(agents)` reconciler (`list.children` + `li.dataset.agent` — never CSS selector interpolation!), `renderedDatalistKeys`/`renderedEffortKeys` diffing, `openEditors`/`editorDrafts`/`savingAgents`, meta-line formatting, and `DOMContentLoaded` initialization from Design Doc §5.5 (100% `textContent`, zero `innerHTML`, and Node VM-safe globals only — no `window`, `console`, or `setTimeout`).

- [ ] **Step 4: Run tests to verify pass and commit**

Run: `uv run --offline pytest tests/test_ui_static.py tests/test_ui_server.py -v -W error --basetemp C:\Temp\rika-pytest-t6`
Expected: PASS

```powershell
git add src/rika/static/index.html src/rika/static/styles.css src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat(ui): rebrand to Rika Domain, reconcile agents in-place, add model editor & phase hints"
```

---

### Task 7: CLI `--smoke-timeout`, `status` Model/Effort, Domain Branding Across CLI/MCP/Core/Docs & Wave Exit Gates

**Files:**
- Modify: `src/rika/cli.py:25-35,135-430`
- Modify: `src/rika/mcp_server.py:45-235`
- Modify: `src/rika/orchestrator.py` (user-facing domain prose at L154, 243, 309, 728, 1299, 1411, 1425)
- Modify: `src/rika/bakeoff.py` (user-facing domain prose at L401, 1023, 1053, 1088, 1094, 1108, 1136, 1142, 1280)
- Modify: `src/rika/lock.py` (user-facing domain prose at L202, 223, 281, 301, 313)
- Modify: `README.md`, `src/rika/skills/rika/SKILL.md`
- Modify / Update Tests: `tests/test_cli.py:30-60,330-340` (plus new tests), `tests/test_mcp_server.py`, `tests/test_packaging.py`
- Update: `docs/CHECKPOINTS.md` (at wave exit gate after final verification)

**Interfaces:**
- Consumes: `AdapterHealth.{configured_model, configured_effort, detected_default_model}`, `RoomConfig.smoke_timeout_sec`, `queries.{read_room_summary, read_hot_context}`
- Produces: `rika doctor --smoke-timeout N` (defaulting to `cfg.room.smoke_timeout_sec`), `rika status` model/effort lines matching Design Doc §5.6, Rika Domain copy across CLI/MCP/docs

- [ ] **Step 1: Update `tests/test_cli.py` & write failing CLI / MCP / packaging tests**

Update `tests/test_cli.py`:
- In `_patch_fake_health` (line 41), update `async def check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:`.
- At line 336, update `assert "room state error"` to `assert "domain state error"`.
- Add failing tests in `tests/test_cli.py`:
  - `test_doctor_forwards_smoke_timeout_and_formats_models`: checks config default `smoke_timeout_sec=90` is forwarded to `check_health(..., smoke_timeout_sec=90)`, explicit `--smoke-timeout 150` overrides it, `--smoke-timeout 0` exits non-zero, and enabled found / missing / disabled agent lines render `model=...` and `effort=...` per Design Doc §5.3 (`{auth_str}{model_effort_suffix}{detail_suffix}`).
  - `test_status_renders_domain_heading_model_and_effort`: checks `Domain: phase=...`, `model=gemini-4-carbon-low (reported=gemini-4-carbon-high)`, `model=gpt-6.3-astra (reported)`, `model=default`, and `effort=low`.
- Add assertions in `tests/test_mcp_server.py` (tool descriptions/instructions reference Rika domain; `rika_status` & `rika_hot_context` include `configured_model`, `configured_effort`, `reported_model`, `configurable`, `effort_options` while keeping 5 tool names & `"room"` JSON key unchanged) and `tests/test_packaging.py` (verifying `README.md` & `SKILL.md` document `--smoke-timeout`, `smoke_timeout_sec`, `Rika domain`, `.rika domain` trigger, and `fs_safety`/`settings` shipping).

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run --offline pytest tests/test_cli.py tests/test_mcp_server.py tests/test_packaging.py -v --basetemp C:\Temp\rika-pytest-t7`
Expected: FAIL

- [ ] **Step 3: Implement CLI, MCP, orchestrator/bakeoff/lock copy, `README.md`, and `SKILL.md` updates**

- In `src/rika/cli.py`: add `--smoke-timeout` (`Annotated[int | None, typer.Option("--smoke-timeout", min=1, help="...")] = None`), forward `smoke_timeout_sec=smoke_timeout if smoke_timeout is not None else cfg.room.smoke_timeout_sec` through `_probe_enabled_adapters` -> `_probe_single_adapter` (`src/rika/cli.py:135-153`) -> `adapter.check_health(smoke=smoke, smoke_timeout_sec=smoke_timeout_sec)`; format `doctor` `FOUND` lines as `  {name}: FOUND path={health.binary_path} version={version_str} {auth_str}{model_effort_suffix}{detail_suffix}` (putting `model=`/`effort=` immediately after `{auth_str}` and before `({health.detail})`) and append `model={profile.model}`/`effort={profile.effort}` on `MISSING`/`ERROR`/`DISABLED` lines when non-empty per Design Doc §5.3; format `status` lines (`Domain: phase=...` and `model=`/`effort=` rules verbatim per Design Doc §5.6); and update user-facing Domain copy in `init`, `status`, `clear-cooldown`, docstrings, and `app = typer.Typer(..., help="Rika — Deterministic multi-agent orchestration domain.")`.
- Update `mcp_server.py` `_NORMAL_INSTRUCTIONS`, `_UNTRUSTED_AND_SCOPE_NOTE`, and `_TOOL_LIST` descriptions to `"Rika domain"`.
- Update user-facing `"room"` error/guidance prose in `orchestrator.py`, `bakeoff.py`, and `lock.py` to `"domain"` while leaving all `"not initialized"` substrings, TOML `[room]`, JSON `"room"`, and SQLite `rooms`/`room_id` intact.
- Update `README.md` and `src/rika/skills/rika/SKILL.md` (`description: Use when working in a repository with a .rika domain...`, plus documentation for `smoke_timeout_sec = 90`, `--smoke-timeout`, `[agents.<name>]` `model`/`effort`, and `rika ui` agent controls; do NOT modify test rules unless extending workflow table cleanly).

- [ ] **Step 4: Run tests to verify pass and commit code/docs changes**

Run: `uv run --offline pytest tests/test_cli.py tests/test_mcp_server.py tests/test_packaging.py -v -W error --basetemp C:\Temp\rika-pytest-t7`
Expected: PASS

```powershell
git add src/rika/cli.py src/rika/mcp_server.py src/rika/orchestrator.py src/rika/bakeoff.py src/rika/lock.py README.md src/rika/skills/rika/SKILL.md tests/test_cli.py tests/test_mcp_server.py tests/test_packaging.py
git commit -m "feat: add doctor --smoke-timeout, status model/effort output, and Rika Domain branding"
```

- [ ] **Step 5: Run Full Wave 5 Verification & Lifecycle Exit Gates (`docs/LIFECYCLE_GATES.md`)**

1. **Full offline test suite & packaging verification:**
   - `uv lock --check --offline`
   - `uv run --offline pytest -v -W error --basetemp C:\Temp\rika-pytest-wave5`
   - `FORCE_COLOR=1` + `GITHUB_ACTIONS=true` Typer `--help` test: run `tests/test_cli.py` with both env vars set
   - `uv build --wheel --offline --out-dir C:\Temp\rika-wheel-wave5` and inspect wheel entries (`fs_safety.py`, `settings.py`, `static/{index.html,styles.css,app.js}`, `skills/rika/SKILL.md`) via Python `zipfile`
2. **Live Chrome DevTools `browser` E2E on `rika ui` (`BypassSandbox: true` only for the local server):**
   - Start `rika ui` in an isolated initialized git repo (with sample round/artifacts), pass `/auth?token=...` to `browser` subagent, and verify all 5 points in Design Doc §6.5 (`<title>Rika Domain</title>`, `Rika Domain`, `Domain State`, `SSE: Connected`, `0` console/CSP errors, `Detect Models`, `Configure` + focus preserved across `>1.5s` SSE tick, save persisted + `cached: true` reload hit, phase-aware button states, literal XSS text).
3. **Final Wave Exit Gates:**
   - Run `superpowers:requesting-code-review` and `/egm:egm-drift-report` (`docs/designs/` vs live code).
   - Run SonarQube MCP static analysis check on modified files (noting SonarQube Cloud onboarding remains intentionally deferred per user decision; fall back to SonarQube MCP if local CLI is denied).
   - Update `docs/CHECKPOINTS.md` with the Wave 5 Exit Gate verification entry and commit.
