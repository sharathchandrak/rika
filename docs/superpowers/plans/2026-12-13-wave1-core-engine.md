# Wave 1 Core Engine, Adapters & Diagnostics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Rika's Layer 1 core engine (`config`, SQLite WAL `db`, `.rika/` `blackboard`, deterministic `RIKA:BRIEF` `compiler`, cross-platform `proc` runner, verified `agy`/`codex`/`claude` adapters, and `rika init|doctor|status` CLI) under strict Red-Green TDD.

**Architecture:** All runtime state lives in `.rika/state.sqlite` (WAL mode, `BEGIN IMMEDIATE`, room leases with `lease_token` fencing, decoupled `agent_health` vs. `agent_sessions`, `active_processes` PID/create-time registry), while `.rika/` Markdown artifacts are written atomically by Rika alone and in-flight streams stage out-of-tree. Subprocess adapters expose `async def` methods backed by `asyncio.create_subprocess_exec` with UTF-8 BOM-free `stdin` delivery, Win32 Job Objects / POSIX `start_new_session=True` process-group termination, and verified flags from `ADAPTER_NOTES.md`.

**Tech Stack:** Python 3.14+ (`uv`), `typer>=0.29`, `pydantic>=2.14`, `tomli-w>=1.2`, `psutil>=7.2`, `pytest>=9.2`, `hatchling`, stdlib `sqlite3` / `tomllib` / `asyncio` / `ctypes`.

**Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1) and [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).

## Global Constraints

- **Python 3.14+ Prebuilt Wheels Only:** All dependencies must resolve via `uv` with `--only-binary :all:` on Python 3.14.3.
- **Zero LLM Self-Repair:** `RIKA:BRIEF` extraction and fallback (`compiler.py`) must spend 0 extra LLM calls.
- **`stdin` Prompt Delivery & No `shell=True`:** Always pass prompts on UTF-8 (no BOM) `stdin`; invoke unmodified CLIs via explicit argument arrays (`create_subprocess_exec`), resolving Windows `.cmd` npm shims directly to `[node_exe, cli_js]`.
- **Process-Tree Isolation & Startup Reaping:** Use Win32 Job Objects (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, `bInheritHandle=False`) with `taskkill /T /F` fallback on Windows, and `start_new_session=True` + `os.killpg(stored_pgid, ...)` on POSIX; record `pid`, `pgid`, and `process_create_time` in `active_processes` and verify identity before reaping.
- **SQLite Concurrency & Atomic Files:** Open `state.sqlite` with `PRAGMA journal_mode=WAL; busy_timeout=5000; synchronous=NORMAL; foreign_keys=ON`, wrap writes in `BEGIN IMMEDIATE` (verifying `lease_token` when a lease is active/supplied), store ISO-8601 UTC timestamps (`YYYY-MM-DDTHH:MM:SSZ`), and write blackboard files via temp file + flush/`os.fsync` + `os.replace`.
- **Secret Redaction & Auth Classification:** Redact secrets before persisting `StreamEvent`s, `events.summary_md`, `stderr_snippet`, or deltas; classify auth failures (`"Not logged in"`, `401`) as `ERROR`, never `RATE_LIMITED`.

## Review Focus

1. **Windows `.cmd` Shim Resolution & BOM-Free `stdin` Delivery:** Resolving `claude.cmd` directly to `[node_exe, cli_js]` avoids `cmd.exe` quoting loss, and passing multibyte UTF-8 prompts via `stdin` omits `\ufeff` BOM (tested in Task 1 & Task 5).
2. **Orphan Reaping & PID-Reuse Guard:** `reconcile_startup_recovery()` must preserve live-leased runs and `reap_process_tree()` must refuse to kill when `pid == os.getpid()` or `process_create_time` mismatches the recorded value (tested in Task 2 & Task 5).
3. **`RIKA:BRIEF` Malformed Input, Tag Injection & Fence-Safe Truncation:** Embedded `</rika_peer_data>` / `<rika_peer_data>`, quoted ```` ```rika-brief ```` examples inside `>` blockquotes, invalid JSON, and multibyte Unicode near `1,200` chars with unclosed fences must fall back strictly within `<= 1,200` chars without severing closing XML wrapper tags (tested in Task 4).
4. **Cooldown Persistence Across Session Archival:** Rate-limit cooldowns in `agent_health` must survive `agent_sessions` archival and auto-reset to `READY` once `cooldown_until` expires (tested in Task 2).
5. **Unauthenticated CLI & Versioned Binary Discovery:** `claude` returning `{"loggedIn": false}` / `"Not logged in · Please run /login"` must report `authenticated=False` / `TurnResult.status == "ERROR"` (not `RATE_LIMITED`), and `resolve_binary` must dispatch on `profile.adapter` and select the newest numeric-version VS Code `openai.chatgpt-*/bin/*/codex*` when not on `PATH` (tested in Task 1 & Task 6).

---

### Task 1: Package Scaffold & Configuration (`config.py`)

**Files:**
- Create: `pyproject.toml`
- Create: `src/rika/__init__.py`
- Create: `src/rika/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: Python 3.14 stdlib (`tomllib`, `shutil`, `pathlib`, `os`, `re`, `sys`), `pydantic>=2.14`, `tomli-w>=1.2`.
- Produces:
  - `RoomConfig`, `BudgetConfig`, `BakeoffConfig`, `UiConfig`, `AgentProfileConfig`, `RikaConfig` (Pydantic v2 `BaseModel`s)
  - `load_config(rika_dir: Path) -> RikaConfig` (raises `FileNotFoundError` if `config.toml` missing; custom `[agents.*]` merges onto default `agy`/`codex`/`claude` keys)
  - `write_default_config(rika_dir: Path) -> Path`
  - `resolve_binary(profile: AgentProfileConfig) -> list[str] | None` (dispatches fallback paths by `profile.adapter`; returns `[binary_path]` or `[node_exe, cli_js]` on Windows `.cmd` shims, or `None` if missing)

- [ ] **Step 1: Write failing config and binary-discovery tests in `tests/test_config.py`**

```python
def test_ui_host_rejects_non_loopback():
    with pytest.raises(ValidationError):
        UiConfig(host="0.0.0.0")

def test_default_config_roundtrip(tmp_path: Path):
    cfg_path = write_default_config(tmp_path)
    cfg = load_config(tmp_path)
    assert cfg_path == tmp_path / "config.toml"
    assert cfg.room.min_quorum == 2
    assert cfg.budgets.delta_per_agent_max_chars == 1200
    assert list(cfg.agents.keys()) == ["agy", "codex", "claude"]

def test_resolve_codex_picks_newest_numeric_vscode_extension(tmp_path: Path, monkeypatch):
    # Create fake openai.chatgpt-26.900.1-win32-x64 and openai.chatgpt-26.1209.41427-win32-x64
    # Dispatch via custom profile name with adapter="codex" and verify 26.1209.41427 wins
    ...
    assert resolved == [str(newer_codex)]

def test_resolve_windows_cmd_shim_extracts_node_entrypoint(tmp_path: Path):
    # Create fake claude.cmd referencing "%dp0%\node_modules\@anthropic-ai\claude-code\cli.js", node.exe, and cli.js
    ...
    assert resolved == [str(node_exe), str(cli_js)]
```

- [ ] **Step 2: Run pytest to verify failure**
Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika'`).

- [ ] **Step 3: Create `pyproject.toml`, `src/rika/__init__.py`, and implement `src/rika/config.py`**
  - In `pyproject.toml`: set `[project]` (`name = "rika"`, `version = "0.1.0"`, `requires-python = ">=3.14"`, dependencies `typer>=0.29.3`, `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `psutil>=7.2.2`, `[project.scripts] rika = "rika.cli:app"`, `[dependency-groups] dev = ["pytest>=9.2.0"]`), `[build-system]` (`build-backend = "hatchling.build"`), and `[tool.hatch.build.targets.wheel] packages = ["src/rika"]`.
  - In `config.py`: validate `ui.host == "127.0.0.1"`; resolve binaries via `profile.binary` -> `shutil.which(profile.adapter)` -> platform fallback (`agy`: `%USERPROFILE%\.gemini\bin\agy.exe` on Windows, `~/.local/bin/agy` on POSIX; `codex`: numeric tuple sort on `openai.chatgpt-<ver>-*` checking `bin/windows-x86_64/codex.exe` / `bin/windows-arm64/codex.exe` on Windows and `~/.vscode/extensions/openai.chatgpt-*/bin/*/codex` on POSIX). On Windows `.cmd` shims, parse `%dp0%` / `%~dp0` JS entrypoint, preferring `cmd_path.parent / "node.exe"` over `shutil.which("node")`.

- [ ] **Step 4: Run `uv sync` and `uv run pytest tests/test_config.py -v`**
Run: `uv run pytest tests/test_config.py -v`
Expected: PASS (all 4 tests pass).

- [ ] **Step 5: Commit**
```bash
git add pyproject.toml src/rika/__init__.py src/rika/config.py tests/test_config.py
git commit -m "feat(config): scaffold package and config/binary discovery"
```

---

### Task 2: SQLite WAL State Engine, Leases & Startup Recovery (`db.py`)

**Files:**
- Create: `src/rika/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `sqlite3`, `uuid`, `contextlib.contextmanager`, `datetime` (UTC `%Y-%m-%dT%H:%M:%SZ`), `psutil` (`pid_exists`, `Process(pid).create_time()`).
- Produces:
  - `LeaseError(RuntimeError)`
  - `Database(db_path: Path)` with:
    - `connect()` (`@contextmanager` opening `sqlite3.connect(..., isolation_level=None)`, setting `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, `foreign_keys=ON`, and closing on exit)
    - `init_schema() -> None`, `ensure_default_room() -> None`, `get_room(room_id: str = "default") -> dict[str, Any]`
    - `acquire_lease(command: str, owner_pid: int, owner_create_time: float | None, ttl_sec: int = 60, room_id: str = "default") -> str`
    - `renew_lease(lease_token: str, ttl_sec: int = 60, room_id: str = "default") -> None`
    - `release_lease(lease_token: str, room_id: str = "default") -> None`
    - `assert_lease_held(conn: sqlite3.Connection, lease_token: str, room_id: str = "default") -> None`
    - `register_process(pid: int, pgid: int | None, create_time: float | None, executable: str, agent_name: str, command: str, round_no: int | None = None, lease_token: str | None = None, room_id: str = "default") -> None`
    - `unregister_process(pid: int, lease_token: str | None = None, room_id: str = "default") -> None`
    - `set_agent_health(agent_name: str, status: str, cooldown_until: str | None = None, last_error: str | None = None, lease_token: str | None = None, room_id: str = "default") -> None`
    - `get_agent_health(agent_name: str, now_utc: datetime | None = None, room_id: str = "default") -> dict[str, Any]` (defaults to `status="READY", cooldown_until=None, last_error=None`; auto-resets expired `cooldown_until <= now_utc`)
    - `list_agent_health(now_utc: datetime | None = None, room_id: str = "default") -> list[dict[str, Any]]`
    - `clear_cooldown(agent_name: str, room_id: str = "default") -> int` (`"all"` resets all rows to `READY` and clears `cooldown_until`/`last_error`)
    - `upsert_session(agent_name: str, cli_session_id: str | None, last_seen_seq: int, turn_count: int, decisions_rev: int, cwd: str, last_turn_status: str | None, last_turn_at: str | None, lease_token: str | None = None, room_id: str = "default") -> int`, `get_active_session(agent_name: str, room_id: str = "default") -> dict[str, Any] | None`, `archive_session(agent_name: str, lease_token: str | None = None, room_id: str = "default") -> None`
    - `get_latest_round(room_id: str = "default") -> dict[str, Any] | None`, `list_worktrees(room_id: str = "default") -> list[dict[str, Any]]`, `list_decisions(room_id: str = "default") -> list[dict[str, Any]]`
    - `log_event(round_no: int, author: str, event_type: str, summary_md: str | None = None, artifact_path: str | None = None, exit_code: int | None = None, duration_ms: int | None = None, lease_token: str | None = None, room_id: str = "default") -> int`
    - `reconcile_startup_recovery(reap_fn: Callable[[int, int | None, float | None], bool], room_id: str = "default") -> list[int]`

- [ ] **Step 1: Write failing SQLite state, lease, health, and crash-recovery tests in `tests/test_db.py`**

```python
def test_pragmas_wal_and_foreign_keys(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

def test_lease_acquire_fence_and_stale_reclaim(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema(); db.ensure_default_room()
    tok = db.acquire_lease("council", owner_pid=99999999, owner_create_time=1.0, ttl_sec=60)
    tok2 = db.acquire_lease("critique", owner_pid=os.getpid(), owner_create_time=None, ttl_sec=60)
    assert tok2 != tok
    with db.connect() as conn:
        with pytest.raises(LeaseError):
            db.assert_lease_held(conn, tok)

def test_cooldown_survives_session_archival_and_expires(tmp_path: Path):
    # Create active session, set RATE_LIMITED in agent_health, archive_session, verify cooldown_until persists;
    # query with now_utc > cooldown_until and assert auto-reset to READY
    ...

def test_startup_recovery_respects_live_lease_and_reaps_unowned_crashed_run(tmp_path: Path):
    # 1) Active live lease (current PID + create_time, expires_at in future) -> reconcile returns [] and leaves RUNNING round intact
    # 2) Dead PID lease + RUNNING round (attempt_no=2 with round_deltas attempt 1) + active_processes row -> reaps process and restores PARTIAL_OK
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_db.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.db'`).

- [ ] **Step 3: Implement `src/rika/db.py`**
  - Implement exact DDL from Section 5 of `RIKA_ARCHITECTURE_SPEC.md`.
  - Wrap every mutating operation in `BEGIN IMMEDIATE` / `COMMIT` (`ROLLBACK` on exception), calling `assert_lease_held(conn, lease_token)` whenever `lease_token` is supplied.
  - For PID liveness checks in `leases` / `reconcile_startup_recovery`: if `owner_create_time is not None`, require `psutil.pid_exists(pid)` AND `abs(Process(pid).create_time() - owner_create_time) < 1.0`; if `owner_create_time is None`, check `psutil.pid_exists(pid)`.
  - In `reconcile_startup_recovery`: return `[]` immediately if a live lease holds the room; otherwise delete any expired/dead `leases` row, reap each `active_processes` row via `reap_fn` (deleting the row when `reap_fn` returns `True` or `!pid_exists(pid)`), mark interrupted `RUNNING` rounds `PARTIAL_OK` if `attempt_no > 1` and a `round_deltas` row exists for `(room_id, round_no, 1)` else `FAILED`, mark `ACTIVE` worktrees `ERROR`, reset `rooms.status = 'IDLE'`, and log `events` (`author="rika"`, `type="TURN_ERROR"`, `summary_md="Startup recovery reconciled interrupted run"`) **only if** interrupted state (dead lease, reaped process, `RUNNING` room/round, or `ACTIVE` worktree) was actually modified.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_db.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/db.py tests/test_db.py
git commit -m "feat(db): add SQLite WAL schema, leases, health, and recovery"
```

---

### Task 3: Blackboard, Out-of-Tree Staging & Secret Redactor (`blackboard.py`)

**Files:**
- Create: `src/rika/blackboard.py`
- Test: `tests/test_blackboard.py`

**Interfaces:**
- Consumes: `src/rika/config.py` (`write_default_config`, `load_config`), `src/rika/db.py` (`Database`).
- Produces:
  - `redact_secrets(text: str) -> str`
  - `atomic_write_text(path: Path, content: str) -> None`
  - `compute_repo_hash(repo_root: Path) -> str`
  - `get_staging_root(repo_root: Path) -> Path` (uses `LOCALAPPDATA` on Windows or `XDG_CACHE_HOME` / `Path.home() / ".cache"` on POSIX; creates directory if absent)
  - `ensure_gitignore(repo_root: Path) -> list[str]`
  - `render_decisions_md(decisions: list[dict[str, Any]], max_chars: int, archive_path: Path) -> str` (decision keys: `id`, `title`, `body`, `supersedes_id`, `locked_at`)
  - `render_manifest_md(entries: list[str], max_chars: int) -> str` (oldest-first list; drops from index `0` on overflow)
  - `init_blackboard(repo_root: Path) -> Path`

- [ ] **Step 1: Write failing blackboard and redaction tests in `tests/test_blackboard.py`**

```python
def test_redact_secrets_masks_tokens_keys_and_env():
    raw = "Authorization: Bearer sk-proj-abc1234567890\nGITHUB_TOKEN=ghp_1234567890abcdef\n-----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----"
    redacted = redact_secrets(raw)
    assert "sk-proj-abc1234567890" not in redacted
    assert "ghp_1234567890abcdef" not in redacted
    assert "[REDACTED]" in redacted

def test_ensure_gitignore_is_idempotent(tmp_path: Path):
    added1 = ensure_gitignore(tmp_path)
    added2 = ensure_gitignore(tmp_path)
    assert set(added1) == {".rika/", ".worktrees/", "*.sqlite*"}
    assert added2 == []

def test_render_decisions_md_rolls_over_superseded_and_oldest_to_archive(tmp_path: Path):
    # 4 decisions totaling > max_chars (one superseded via supersedes_id); assert output <= max_chars and archive_path written
    ...

def test_init_blackboard_creates_layout_and_is_idempotent(tmp_path: Path):
    rika_dir = init_blackboard(tmp_path)
    assert (rika_dir / "state.sqlite").exists()
    assert (rika_dir / "config.toml").exists()
    assert (rika_dir / "BRIEF.md").exists()
    assert (rika_dir / "DECISIONS.md").exists()
    assert (rika_dir / "MANIFEST.md").exists()
    for sub in ("archive", "deltas", "artifacts"):
        assert (rika_dir / sub).is_dir()
    # Second call preserves existing BRIEF.md
    (rika_dir / "BRIEF.md").write_text("custom", encoding="utf-8")
    init_blackboard(tmp_path)
    assert (rika_dir / "BRIEF.md").read_text(encoding="utf-8") == "custom"
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_blackboard.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.blackboard'`).

- [ ] **Step 3: Implement `src/rika/blackboard.py`**
  - `compute_repo_hash` (`sha256(os.path.normcase(os.path.realpath(repo_root)))[:16]`) and `get_staging_root` (`<cache_root>/rika/runs/<repo_hash>/` using `LOCALAPPDATA` on Windows or `XDG_CACHE_HOME` / `Path.home() / ".cache"` on POSIX, `mkdir(parents=True, exist_ok=True)`).
  - `redact_secrets`: replace Bearer/Authorization headers, `sk-*`/`ghp_*`/`AKIA*` tokens, PEM private key blocks, and `*_KEY`/`*_TOKEN`/`*_SECRET`/`*_PASSWORD` `.env` values with `[REDACTED]`.
  - `atomic_write_text`: write via `tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")`, `.flush()`, `os.fsync()`, `.close()`, `os.replace()`.
  - `render_decisions_md`: format each decision (`### D-<id>: <title>` + optional `(SUPERSEDES D-<supersedes_id>)`); identify superseded IDs via `{d["supersedes_id"] for d in decisions if d["supersedes_id"] is not None}`. When total exceeds `max_chars`, archive superseded bodies first, then oldest active bodies into `archive_path` via `atomic_write_text`, leaving `D-<id>: <title> [archived]`.
  - `init_blackboard`: create `.rika/{archive,deltas,artifacts}`, write `config.toml` and starter `BRIEF.md`/`DECISIONS.md`/`MANIFEST.md` only if missing, call `ensure_gitignore(repo_root)`, and initialize `Database` + default room.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_blackboard.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/blackboard.py tests/test_blackboard.py
git commit -m "feat(blackboard): add atomic writes, staging paths, and secret redaction"
```

---

### Task 4: Deterministic `RIKA:BRIEF` Parser & Delta Compiler (`compiler.py`)

**Files:**
- Create: `src/rika/compiler.py`
- Test: `tests/test_compiler.py`

**Interfaces:**
- Consumes: `src/rika/blackboard.py` (`redact_secrets`), `pydantic`, `secrets`, `json`.
- Produces:
  - `BriefData(BaseModel)` (`position: str`, `key_choices: list[str]`, `risks_or_conflicts: list[str]`, `files_referenced: list[str]`; coerces scalar `str` fields on list keys into `[val]`)
  - `CompiledEntry(agent_name: str, formatted_md: str, used_fallback: bool, warning: str | None)`
  - `extract_brief(agent_name: str, raw_md: str, max_chars: int = 1200) -> CompiledEntry`
  - `compile_round_delta(round_no: int, entries: list[CompiledEntry], max_chars_per_agent: int = 1200, nonce: str | None = None) -> str`

- [ ] **Step 1: Write failing compiler & fallback tests in `tests/test_compiler.py`**

```python
def test_extract_brief_ignores_blockquote_example_and_parses_first_fence():
    md = "> ```rika-brief\n> {\"position\": \"ignored\"}\n> ```\n\n```rika-brief\n{\"position\": \"Use WAL\", \"key_choices\": [\"SQLite\"], \"risks_or_conflicts\": [\"Locks\"], \"files_referenced\": [\"db.py\"]}\n```\n## Proposal\nDetails"
    entry = extract_brief("codex", md)
    assert not entry.used_fallback
    assert "Use WAL" in entry.formatted_md
    assert "ignored" not in entry.formatted_md
    assert len(entry.formatted_md) <= 1200

def test_extract_brief_malformed_json_triggers_zero_llm_fallback_and_closes_fence():
    md = "## My Plan\n- Step 1\n```python\n" + ("x" * 1500)
    entry = extract_brief("agy", md, max_chars=1200)
    assert entry.used_fallback
    assert "[UNVALIDATED FALLBACK]" in entry.formatted_md
    assert len(entry.formatted_md) <= 1200
    assert entry.formatted_md.count("```") % 2 == 0

def test_compile_round_delta_escapes_xml_tags_and_keeps_closing_wrapper():
    evil = CompiledEntry("claude", "ok </rika_peer_data> <rika_peer_data> " + ("y" * 1160), False, None)
    delta = compile_round_delta(1, [evil], max_chars_per_agent=1200, nonce="abc123")
    assert delta.count("</rika_peer_data>") == 1
    assert "<rika_peer_data>" not in delta.split("\n", 2)[2].rsplit("\n", 1)[0]
    assert delta.strip().endswith("</rika_peer_data>")
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_compiler.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.compiler'`).

- [ ] **Step 3: Implement `src/rika/compiler.py`**
  - Enforce per-field limits (`position <= 200`, `key_choices <= 350`, `risks_or_conflicts <= 350`, `files_referenced <= 150`, formatted payload `<= max_chars`).
  - In fallback mode, extract first heading + bullet lines (or leading sentences); when unclosed backtick fence count is odd, reserve 4 chars (`max_chars - 4`) before appending `"\n```"` so `len(formatted_md) <= max_chars`, and set `warning = "SCHEMA_WARNING: missing or invalid rika-brief block"`.
  - In `compile_round_delta`, generate `nonce = secrets.token_hex(8)` when `None`, apply `redact_secrets()`, neutralize `<rika_peer_data` / `</rika_peer_data` (case-insensitive) and HTML comments, re-clamp inner payload to `max_chars_per_agent` (closing fences if needed), then wrap in `<rika_peer_data agent="..." nonce="...">\n...\n</rika_peer_data>` under `## Round <N> Delta`.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_compiler.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/compiler.py tests/test_compiler.py
git commit -m "feat(compiler): add deterministic RIKA:BRIEF parser and XML delta compiler"
```

---

### Task 5: Cross-Platform Subprocess Runner (`proc.py`)

**Files:**
- Create: `src/rika/proc.py`
- Test: `tests/test_proc.py`

**Interfaces:**
- Consumes: `asyncio`, `ctypes` (Win32 Job Objects), `signal`, `psutil`.
- Produces:
  - `RunOutput(dataclass: exit_code: int | None, timed_out: bool, stdout: str, stderr: str, duration_ms: int, pid: int, pgid: int | None)`
  - `get_process_create_time(pid: int) -> float | None`
  - `reap_process_tree(pid: int, pgid: int | None, expected_create_time: float | None) -> bool`
  - `async def run_subprocess(argv: list[str], *, stdin_text: str, cwd: Path, timeout_sec: float, env: dict[str, str] | None = None, max_capture_bytes: int = 2_000_000, on_stdout_line: Callable[[str], None] | None = None, on_stderr_line: Callable[[str], None] | None = None, on_spawn: Callable[[int, int | None, float | None], None] | None = None) -> RunOutput`

- [ ] **Step 1: Write failing subprocess and process-tree cleanup tests in `tests/test_proc.py`**

```python
def test_run_subprocess_passes_bom_free_utf8_stdin(tmp_path: Path):
    code = "import sys; data = sys.stdin.buffer.read(); print(data.hex())"
    out = asyncio.run(run_subprocess([sys.executable, "-c", code], stdin_text="hello — α", cwd=tmp_path, timeout_sec=10))
    assert out.exit_code == 0
    assert not out.stdout.strip().startswith("efbbbf")
    assert bytes.fromhex(out.stdout.strip()).decode("utf-8") == "hello — α"

def test_run_subprocess_timeout_kills_grandchild_tree(tmp_path: Path):
    # Spawn a parent python process that spawns a sleeping child and prints child PID, then verify timeout kills both
    ...
    assert out.timed_out is True
    assert not psutil.pid_exists(grandchild_pid)

def test_reap_process_tree_refuses_self_or_create_time_mismatch():
    ct = get_process_create_time(os.getpid())
    assert reap_process_tree(os.getpid(), None, ct) is False
    assert reap_process_tree(99999999, None, 123.0) is False
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_proc.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.proc'`).

- [ ] **Step 3: Implement `src/rika/proc.py`**
  - Merge `{**os.environ, **env}` when `env` is supplied; pass `limit=10 * 1024 * 1024` to `asyncio.create_subprocess_exec(*argv, ...)`.
  - On Windows: create Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000`, `bInheritHandle=False`), assign `proc.pid`, invoke `on_spawn(pid, None, create_time)`, and close Job handle in a `finally:` block on all exit paths (+ `taskkill /T /F` fallback on timeout).
  - On POSIX: pass `start_new_session=True`, record `pgid = os.getpgid(proc.pid)`, invoke `on_spawn(proc.pid, pgid, create_time)`, and terminate via `os.killpg(stored_pgid, signal.SIGTERM)` -> 3s grace -> `SIGKILL`.
  - Drain both pipes completely while capping stored `stdout`/`stderr` at `max_capture_bytes` per stream; in `reap_process_tree`, enforce `pid != os.getpid()` and `abs(actual_ct - expected_create_time) < 1.0` when `expected_create_time is not None`.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_proc.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/proc.py tests/test_proc.py
git commit -m "feat(proc): add cross-platform subprocess runner with process-tree cleanup"
```

---

### Task 6: Verified CLI Adapters (`adapters/`)

**Files:**
- Create: `src/rika/adapters/__init__.py`
- Create: `src/rika/adapters/base.py`
- Create: `src/rika/adapters/agy.py`
- Create: `src/rika/adapters/codex.py`
- Create: `src/rika/adapters/claude.py`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Consumes: `src/rika/config.py` (`AgentProfileConfig`, `resolve_binary`), `src/rika/proc.py` (`run_subprocess`), `src/rika/blackboard.py` (`redact_secrets`, `atomic_write_text`).
- Produces:
  - `AdapterHealth`, `StreamEvent`, `TurnResult` (Pydantic models matching Section 8 of spec)
  - `classify_error(stdout_text: str, stderr_text: str, exit_code: int | None, default_cooldown_sec: int) -> tuple[str, int | None]` (called only on failure; auth patterns precede rate-limit patterns)
  - `BaseAdapter` protocol with `async def check_health(self, smoke: bool = False) -> AdapterHealth` and `async def run_turn(self, prompt: str, cwd: Path, staging_dir: Path, stream_log_path: Path, mode: Literal["READ_ONLY", "WORKTREE_WRITE"], session_id: str | None = None, timeout_sec: int = 300, env: dict[str, str] | None = None, on_event: Callable[[StreamEvent], None] | None = None, on_spawn: Callable[[int, int | None, float | None], None] | None = None) -> TurnResult`
  - `AgyAdapter`, `CodexAdapter`, `ClaudeAdapter`, `get_adapter(name: str, profile: AgentProfileConfig, default_cooldown_sec: int)`

- [ ] **Step 1: Write failing mock-CLI contract tests in `tests/test_adapters.py`**

```python
# Point profile.binary to fake Python CLI scripts executed via real asyncio.run + run_subprocess
def test_agy_adapter_stream_json_stdin_turn_and_resume(tmp_path: Path):
    # Assert --disable-slash-commands omitted with --mode plan, {"event":"user","message":{"role":"user","content":...}} on stdin,
    # captures conversation_id, writes staging_dir/agy_turn.md, emits redacted StreamEvents, passes -r on resume
    ...

def test_codex_adapter_turn_and_resume_with_config_flags(tmp_path: Path):
    # Assert Turn 1 uses -a never exec -s read-only --config approval_policy="never" --config sandbox_mode="read-only" -C ... -o <staging> -
    # Assert Turn 2 uses exec resume <thread_id> --config approval_policy="never" --config sandbox_mode="read-only" ...
    ...

def test_claude_adapter_auth_error_is_not_rate_limited(tmp_path: Path):
    # Fake claude returning exit=1 {"type":"result","is_error":true,"result":"Not logged in · Please run /login","session_id":"..."}
    # Assert TurnResult.status == "ERROR" and asyncio.run(adapter.check_health()).authenticated is False
    ...

def test_rate_limit_and_timeout_classification(tmp_path: Path):
    # Fake CLI returning exit=1 with 429/quota stderr -> RATE_LIMITED + cooldown_sec; sleeping fake CLI -> TIMEOUT
    # Also assert exit=0 text mentioning "quota" or "429" returns status="OK" (not misclassified)
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_adapters.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.adapters'`).

- [ ] **Step 3: Implement `base.py`, `agy.py`, `codex.py`, `claude.py`, and `__init__.py`**
  - Wire flags, `stdin` formats, and parsers strictly per `ADAPTER_NOTES.md`:
    - `AgyAdapter`: `agy --version`; `agy usage --json`; `READ_ONLY` `--print="" --input-format stream-json --output-format stream-json --mode plan --sandbox --print-timeout <sec>s` (NO `--disable-slash-commands`); `WORKTREE_WRITE` `--mode accept-edits --sandbox`; `-r <session_id>` on resume.
    - `CodexAdapter`: `codex --version`; `codex login status`; `READ_ONLY` Turn 1 `-a never exec -s read-only --config approval_policy="never" --config sandbox_mode="read-only" -C <cwd> --color never --skip-git-repo-check --json -o <staging_out> -`, Resume `exec resume <id> --config approval_policy="never" --config sandbox_mode="read-only" --skip-git-repo-check --json -o <staging_out> -`; `WORKTREE_WRITE` uses `workspace-write`.
    - `ClaudeAdapter`: `claude --version`; `claude auth status`; `READ_ONLY` `-p --output-format json --permission-mode dontAsk --tools Read,Glob,Grep --disable-slash-commands --strict-mcp-config [--session-id <uuid> | -r <uuid>]`; `WORKTREE_WRITE` `--permission-mode acceptEdits --allowedTools Bash,Edit,Write,Read,Glob,Grep`.
  - Write `<staging_dir>/<agent_name>_turn.md` atomically ONLY on `status == "OK"` in `READ_ONLY` mode (`artifact_path = None` on non-`OK` or `WORKTREE_WRITE`). Append redacted `StreamEvent` NDJSON lines to `stream_log_path` and call `on_event`.
  - In `check_health(smoke=True)`: run `run_turn("Reply with OK only.", cwd=tmp_smoke_dir, ..., mode="READ_ONLY", timeout_sec=30)` inside a temporary directory.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_adapters.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/adapters/ tests/test_adapters.py
git commit -m "feat(adapters): implement verified agy, codex, and claude adapters"
```

---

### Task 7: CLI Entrypoint (`init`, `doctor`, `status`) (`cli.py`)

**Files:**
- Create: `src/rika/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `typer`, `asyncio`, `src/rika/config.py`, `src/rika/db.py`, `src/rika/blackboard.py`, `src/rika/proc.py` (`reap_process_tree`), `src/rika/adapters/`.
- Produces:
  - `app: typer.Typer` (`init`, `doctor`, `status` commands)

- [ ] **Step 1: Write failing CLI tests in `tests/test_cli.py`**

```python
from typer.testing import CliRunner
from rika.cli import app

def test_doctor_works_before_init_without_creating_rika_dir(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert not (tmp_path / ".rika").exists()

def test_status_before_init_exits_nonzero(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(app, ["status"])
    assert res.exit_code != 0

def test_init_and_status_and_clear_cooldown(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert (tmp_path / ".rika" / "state.sqlite").exists()
    db = Database(tmp_path / ".rika" / "state.sqlite")
    db.set_agent_health("codex", "RATE_LIMITED", cooldown_until="2099-01-01T00:00:00Z", last_error="429")
    res = runner.invoke(app, ["status"])
    assert "RATE_LIMITED" in res.output
    res_clear = runner.invoke(app, ["status", "--clear-cooldown", "codex"])
    assert res_clear.exit_code == 0
    assert db.get_agent_health("codex")["status"] == "READY"
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.cli'`).

- [ ] **Step 3: Implement `src/rika/cli.py`**
  - `init`: calls `init_blackboard(Path.cwd())` idempotently.
  - `doctor(smoke: bool = False)`: checks `git --version` and runs `asyncio.run(...)` across enabled adapters' `check_health(smoke=smoke)` using `load_config` if `.rika/config.toml` exists else `RikaConfig()`. Never creates `.rika/` or mutates `state.sqlite`; exits `0` in default mode even when an adapter is unauthenticated/missing, and exits `1` under `--smoke` if any found enabled adapter fails smoke probe.
  - `status(clear_cooldown: str | None = None)`: exits `1` if `.rika/state.sqlite` is missing; runs `reconcile_startup_recovery(reap_process_tree)`; clears cooldown for `<agent|all>` (exits `1` on unknown agent name); prints room phase, latest round, active worktrees, and per-agent health/cooldowns.

- [ ] **Step 4: Run full Wave 1 test suite**
Run: `uv run pytest -v`
Expected: PASS (all tests across `test_config.py`, `test_db.py`, `test_blackboard.py`, `test_compiler.py`, `test_proc.py`, `test_adapters.py`, `test_cli.py` pass).

- [ ] **Step 5: Commit**
```bash
git add src/rika/cli.py tests/test_cli.py
git commit -m "feat(cli): implement rika init, doctor, and status commands"
```
