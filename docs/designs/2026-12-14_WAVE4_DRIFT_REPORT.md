# 2026-12-14 — Wave 4 Spec-vs-Code Drift Report (`v1.x Interop Bridges`)

**Scope:** `c:/Own Projects/Sandboxes/rika` (`main` at `ebf8b5b` over `cef6157` and base `f6fd268`: `src/rika/*.py`, `src/rika/adapters/*.py`, `src/rika/skills/rika/SKILL.md`, `tests/*.py`, `.github/workflows/ci.yml`, `pyproject.toml`, `README.md`) audited via `egm-codebase-details` against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.2), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), [2026-12-14-v1x-interop-bridges-design.md](../superpowers/specs/2026-12-14-v1x-interop-bridges-design.md) (§5.1–§5.5, §6), and [2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md](2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md).

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0` *(the single Major surfaced during initial drift audit — un-leased `Database.list_agent_health()` in `rika status --clear-cooldown` — was fixed in `ebf8b5b`; `Database.get_agent_health`/`list_agent_health` writable semantics remain explicitly preserved per Wave 4 Plan Task 2 Ruling below)*
- **🔵 Minor / Nits:** `4` remaining Wave 4 minor nits (`3` original nits resolved in `ebf8b5b`) + `10` carried-forward `v0.1.0` / Wave 1–2 nits (`4` prior `v0.1.0` items resolved in Wave 4)
- **Host-Blocked Verification Gap (Carried Forward):** Live authenticated `claude` (`2.1.77`) Turn 1 `OK` and Turn 2 `-r` resume remain `NEEDS_USER_AUTH` ([ADAPTER_NOTES.md](ADAPTER_NOTES.md)).

---

## 1. Resolution Status of Prior `v0.1.0` Baseline Items ([2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md](2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md))

1. **Resolved — `/api/state` 200-event artifact author cap (`2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md:50`):**
   - `ReadOnlyDatabase.list_round_agents()` and `Database.list_round_agents()` (`src/rika/db.py:370-383, 515-518`) execute an unbounded `SELECT DISTINCT round_no, author FROM events WHERE room_id = ? AND round_no >= 1 AND author != '' AND author != 'rika' AND type != 'BAKEOFF_CHECK'` across the entire `events` table, matching `_sql_has_round_agent` (`src/rika/db.py:345-367`).
   - `collect_room_state()` calls `ro_db.list_round_agents()` (`src/rika/queries.py`). Verified past `200` events in `tests/test_db.py` and `tests/test_queries.py`.
2. **Resolved — `db.py` `psutil.STATUS_ZOMBIE` alignment (`2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md:99`):**
   - `_is_process_alive()` (`src/rika/db.py:209-223`) checks `proc.status() == psutil.STATUS_ZOMBIE` and catches `(psutil.NoSuchProcess, psutil.ZombieProcess, OSError)` before `psutil.AccessDenied`, matching `src/rika/proc.py:136-149`. Verified in `tests/test_db.py`.
3. **Resolved in Spec Rev 1.2 — Additive `/favicon.ico` `204` and `AdapterHealth.smoke_ok` (`2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md:51, 96`):**
   - [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) explicitly includes `/favicon.ico` `204` (`src/rika/ui_server.py`) and `smoke_ok: bool | None = None` (`src/rika/adapters/base.py:68`).
4. **Unchanged Carried-Forward Items (`v0.1.0` & Wave 1–2):**
   - `pyproject.toml:29` unpinned `hatchling` build-backend lower bound.
   - `README.md` (`$EDITOR` shorthand; also `src/rika/cli.py`) vs. `$VISUAL` precedence and `notepad`/`vi` fallback in `src/rika/lock.py` (documented accurately in `RIKA_ARCHITECTURE_SPEC.md`).
   - Wave 1/2 carried-forward nits (`8` items): per-round/attempt staging directory vs. flat `.raw` naming; explicit `round_no` on `Database.log_event`; `rooms.status == 'ERROR'` intentionally allowed as recovery path on `council`/`critique`/`retry`/`lock`; starter `"# Brief\n\n"` accepted when `[task]` omitted; post-editor `supersedes_id` DB check in `lock --edit`; `duration_ms=0` on orchestrator-cancelled `TIMEOUT`; HTML-entity escaping + whole-body fallback bullets in `compiler.py`; `XDG_CACHE_HOME` precedence (`README.md` documents it, `RIKA_ARCHITECTURE_SPEC.md` omits it), `_Locked:` line, oldest-first `render_manifest_md`; `doctor --smoke` exiting `0` when all enabled adapters are `MISSING`.

---

## 2. Wave 4 Rev 1.2 Alignment & Fix Resolution (`949f374..ebf8b5b`)

### In-Scope Alignment Summary (0 Blockers, 0 Majors)

- **Dedicated `ReadOnlyDatabase` (`src/rika/db.py`, `tests/test_db.py`):**
  - `connect_read_only()` verifies `self.db_path.is_file()` before opening SQLite (raises `FileNotFoundError` without creating `.rika/` or `state.sqlite`), opens `?mode=ro`, sets `PRAGMA busy_timeout=5000`, `PRAGMA query_only=ON`, `PRAGMA foreign_keys=ON`, and never executes `PRAGMA journal_mode=WAL`.
  - `snapshot()` executes `BEGIN DEFERRED` / `ROLLBACK` on a reentrant `threading.local()` single connection.
  - `get_agent_health()` and `list_agent_health()` project expired cooldowns (`cooldown_until <= now`) purely in memory via `_project_health_row()` with zero SQLite writes.
  - **SDB Ruling on `Database` writable health resets:** `Database.get_agent_health()` and `Database.list_agent_health()` retain their legacy writable auto-reset semantics to preserve Plan Task 2 (`tests/test_db.py:178-203`), while `ebf8b5b` eliminated the sole un-leased production caller by migrating `rika status --clear-cooldown` (`src/rika/cli.py:285-350`) to `ReadOnlyDatabase` + `resolve_repo_root` before `acquire_lease()`.
- **Shared Layer 1 Query Engine (`src/rika/queries.py`, `tests/test_queries.py`):**
  - `resolve_repo_root()` enforces pinned `os.path.normcase` containment and `.git`-bounded walk-up (both directory and worktree `.git` file), wrapping `expanduser`/`realpath`/`.is_dir()` `(ValueError, OSError)` into `RepoScopeError`.
  - Symlink and Windows junction (`os.path.isjunction`) containment rejects escaped `.rika/`, `.rika/artifacts/`, `state.sqlite`, `config.toml`, `BRIEF.md`, `MANIFEST.md`, cold artifacts, and `.diff` targets (`ForbiddenPathError`).
  - Exact schemas match Design Doc §5.2(4) for `read_room_summary`, `read_hot_context` (returning `latest_delta` even when Round `N` is `RUNNING`/`FAILED` and projecting canonical SQLite `decisions_md` via `project_decisions_md` with zero disk writes), `collect_room_state`, `read_round_delta`, `read_registered_artifact`, and `read_worktree_diff`, including `10 MiB` (`MAX_READ_BYTES`) pre-read guards, character pagination, and `agents[*].last_error` redaction.
- **Refactored Consumers (`src/rika/ui_server.py`, `src/rika/cli.py`, `src/rika/bakeoff.py`, `src/rika/orchestrator.py`):**
  - `ui_server.py` GET/SSE routes delegate to `src/rika/queries.py` with exact `403`/`400`/`404`/`500` HTTP mapping; `tests/test_ui_server.py` exercises `ForbiddenPathError` on `/api/state`, `/api/worktrees/<id>/diff`, and `/api/stream?once=1`.
  - Plain `rika status` is 100% read-only via `queries.read_room_summary`; `rika status --clear-cooldown` validates containment via `resolve_repo_root`, reads `get_room()` / `list_agent_health()` via `ReadOnlyDatabase` before `acquire_lease()`, and runs startup recovery + `clear_cooldown`.
  - `bakeoff.py` and `orchestrator.py` (including `_prepare_council_plan` when `task is None`, resolved in `ebf8b5b`) reuse `AGENT_NAME_RE`, `queries.read_contained_text`, and `queries.resolve_worktree_diff_path`.
- **Config Validation & Linear PEM Redaction (`src/rika/config.py`, `src/rika/blackboard.py`):**
  - `RikaConfig.agents` enforces `AGENT_NAME_RE` (`^[A-Za-z0-9_-]+$`) and rejects `name.lower() == "rika"`.
  - `_redact_pem_private_keys()` runs in linear `O(N)` single-pass time (`<0.5s` on 5,000 unclosed headers).
- **Zero-Dependency Stdio MCP Server (`src/rika/mcp_server.py`, `src/rika/__main__.py`, `tests/test_mcp_server.py`):**
  - Zero heavy framework imports (`typer`/`starlette`/`uvicorn`/`anyio`); raw binary `stdin`/`stdout` with `1 MiB` (`1_048_576`-byte) cap + full drain on overflow; BOM/CRLF tolerance; strict JSON-RPC 2.0 `id` & batch validation; `redirect_stdout(stderr)`; protocol negotiation (`2025-06-18`, `2025-03-26`, `2024-11-05`) with `structuredContent` gating; 5 `readOnlyHint: true` tools; `--print-config`; and `ValueError` handling in `_handle_tools_call` (fixed in `ebf8b5b` for malformed `config.toml` `[agents]` or timestamps).
- **Nested Recursion Guard (`RIKA_NESTED=1`) & `SKILL.md` (`src/rika/adapters/base.py`, `src/rika/proc.py`, `src/rika/bakeoff.py`, `src/rika/cli.py`, `src/rika/mcp_server.py`, `src/rika/prompts.py`, `src/rika/skills/rika/SKILL.md`):**
  - `CliAdapterBase.run_turn()` injects `RIKA_NESTED=1` into a copied env dict (`council`, `critique`, `retry`, `bakeoff`, `doctor --smoke`), while `bakeoff` verification checks pass `unset_env=("RIKA_NESTED",)`.
  - Guarded CLI commands exit `2` (`--help`, `rika mcp --print-config`, plain `rika skill`, and `rika mcp` exempt); `rika mcp` enters the empty-tool (`tools: []`) handshake before `--repo` validation.
  - `src/rika/skills/rika/SKILL.md` (71 lines) verified via `superpowers:writing-skills` RED/GREEN behavioral pressure tests (`3/3` compliant, `0` loopholes), packaged in wheel via Hatchling, and verified in `.github/workflows/ci.yml` using dynamic `*.dist-info/METADATA` discovery + `tests/test_packaging.py` + `README.md`.

### Remaining Wave 4 Minor / Nits (🔵 Minor / Nit)

1. **Constant export naming vs. Design Doc §5.2(1) (`src/rika/queries.py:16-22, 737-747`, `src/rika/config.py:18`):** Publicly exported `AGENT_NAME_RE`, `SAFE_ID_RE`, `MAX_READ_BYTES`, `DEFAULT_SLICE_CHARS`, `MAX_SLICE_CHARS` vs. underscore-prefixed names in Design Doc prose.
2. **Error string & SQL refinement (`src/rika/db.py:373-380, 568`):** `ReadOnlyDatabase.connect_read_only()` emits `"SQLite database not found: ..."` (builder discretion under Design Doc §7), and `_sql_list_round_agents` adds `AND round_no >= 1 AND author != ''` to match `_sql_has_round_agent`.
3. **Retained `_validate_agent_name` helper in `src/rika/bakeoff.py:52-57`:** Duplicate regex wrapper (already gated by `RikaConfig` in `load_config`).
4. **Design Doc §5.1(2) vs. Plan Task 2 writable `Database` health methods (`src/rika/db.py:916-964`):** `Database.get_agent_health`/`list_agent_health` retain auto-resetting `BEGIN IMMEDIATE` writes for legacy `tests/test_db.py:178-203` compatibility per Plan Task 2 (`430`) and explicit SDB Ruling, while all production read paths (`ui_server`, `mcp_server`, `rika status`, `rika status --clear-cooldown` preflight) use `ReadOnlyDatabase`. *(Also `src/rika/mcp_server.py:550` keeps redundant `tomllib.TOMLDecodeError` alongside `ValueError` in `run_stdio_server`, and `src/rika/cli.py:334` catches `(sqlite3.Error, OSError)` around `reconcile_startup_recovery`.)*

*(Resolved in `ebf8b5b` from initial audit/review: `mcp_server.py` `ValueError` catch in `_handle_tools_call`, `cli.py` `status --clear-cooldown` `ReadOnlyDatabase` + `resolve_repo_root` preflight before `acquire_lease()`, `queries.py` `assert db_path is not None` removal, `orchestrator.py` `_prepare_council_plan` `read_contained_text` + unused `import re` cleanup, `tests/test_ui_server.py` SSE `QueryError` test, `tests/test_db.py` trailing whitespace, and `README.md` v1 scope bullet list.)*

---

## 3. [ADAPTER_NOTES.md](ADAPTER_NOTES.md) Audit

- **Aligned (0 Blockers, 0 Majors):** Live Wave 4 read-only `--help` findings for `agy.exe` (`1.5.30`) and `codex.exe` (`codex-cli 0.177.4`) — confirming no native `--strict-mcp-config` / `--no-mcp` flags exist on either CLI, documenting Codex's `--ignore-user-config` tradeoff, and recording Rika's `RIKA_NESTED=1` empty-tool handshake protection — match `src/rika/adapters/`, `src/rika/proc.py`, and `src/rika/mcp_server.py`. Live authenticated `claude` (`2.1.77`) Turn 1/2 remains `NEEDS_USER_AUTH`.
