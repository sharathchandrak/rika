# Wave 4 — v1.x Interop Bridges Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement Rika v1.2 read-only IDE interop bridges: dedicated `ReadOnlyDatabase`, shared Layer 1 `src/rika/queries.py` query engine, zero-dependency tool-only stdio MCP server (`rika mcp` / `python -m rika.mcp_server`), nested-safe `RIKA_NESTED=1` recursion guard, wheel-bundled pressure-tested `SKILL.md` + `rika skill` CLI helper, and dynamic wheel/CI packaging verification.

**Architecture:** Separate read-only SQLite access (`ReadOnlyDatabase` with `?mode=ro`, `PRAGMA query_only=ON`, single-snapshot `BEGIN DEFERRED`, and pure in-memory cooldown projection) from writable lease-fenced `Database`, centralize all `.rika/` containment, redaction, canonical decision projection, and artifact/diff queries in `src/rika/queries.py` shared across `ui_server.py`, `cli.py`, `bakeoff.py`, `orchestrator.py`, and `mcp_server.py`, and serve 5 read-only MCP tools over raw binary UTF-8 stdio JSON-RPC 2.0 with a nested-safe empty handshake under `RIKA_NESTED=1`.

**Tech Stack:** Python `>=3.14` (`uv`), stdlib (`sqlite3`, `json`, `argparse`, `importlib.resources`), `pydantic>=2.14.4`, `typer>=0.29.3`, `psutil>=7.2.2`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `anyio>=4.16.0`, `pytest>=9.2.0`, `httpx>=0.29.0`. Zero new runtime dependencies.

**Spec:** [2026-12-14-v1x-interop-bridges-design.md](../specs/2026-12-14-v1x-interop-bridges-design.md) and [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.2).

---

## Global Constraints

1. **Zero new runtime dependencies:** Python `>=3.14` managed by `uv`, prebuilt binary wheels only (`--only-binary :all:`), `uv lock --check --offline` and `uv build --wheel --offline` must pass cleanly.
2. **Cross-platform parity:** Windows 11 (`PowerShell 5.1`, `CreateProcess`, `cp1252` consoles, `os.path.normcase` containment checks) and POSIX (Linux/macOS).
3. **Read-only storage guarantees:** Read paths never create directories or `state.sqlite`, never run `PRAGMA journal_mode=WAL`, open SQLite with `?mode=ro`, `PRAGMA busy_timeout=5000`, `PRAGMA query_only=ON`, `PRAGMA foreign_keys=ON`, and read inside single `BEGIN DEFERRED` / `ROLLBACK` snapshots.
4. **Stdio JSON-RPC 2.0 integrity:** `rika mcp` operates strictly on raw binary `sys.stdin.buffer`/`sys.stdout.buffer`, enforces a `1_048_576`-byte (`1 MiB`) line limit with full tail drain on overflow, emits single-line UTF-8 LF JSON flushed per frame, wraps dispatch in `contextlib.redirect_stdout(sys.stderr)`, and sends all diagnostics strictly to `stderr`.
5. **Scope & governance boundaries:** Tool-only, read-only MCP (5 tools, `readOnlyHint: true`, no `resources/*`, no mutating tools); invoke only unmodified official vendor CLI binaries (`agy`, `codex`, `claude`); do NOT initialize `ai-wrap` (`.ai-context/`).
6. **Test & Windows execution conventions:** Pass a writable scratch `--basetemp` and wheel `--out-dir` outside the repo root (`subagents` must use their own scratch dir), run `uv run --offline pytest -v -W error`, use `httpx.AsyncClient(transport=httpx.ASGITransport(...))` in ASGI tests, and strip ANSI escapes in Typer `--help` assertions.

## Review Focus

1. **Repeated unclosed PEM headers (`~100 KB+`):** `redact_secrets()` must run in linear $O(N)$ time (`<0.5s`) without catastrophic regex backtracking on `5000 * "-----BEGIN PRIVATE KEY-----\nbody\n"` -> pinned in Task 1 (`tests/test_blackboard.py::test_redact_secrets_linear_on_repeated_unclosed_pem_headers`).
2. **Missing DB & expired cooldowns on `ReadOnlyDatabase`:** Missing `state.sqlite` raises `FileNotFoundError` without creating `.rika/` or `state.sqlite`, and expired cooldowns project in memory as `READY` without issuing SQLite writes -> pinned in Task 2 (`tests/test_db.py::test_read_only_database_projects_expired_cooldown_without_writing`).
3. **Unpinned walk-up `.git` boundary (directory AND worktree file):** Walking up from inside an uninitialized git repo (`.git/` dir) or linked git worktree (`.git` file) must stop at `.git` and raise `RoomNotInitializedError`, even if an ancestor directory has `.rika/state.sqlite` -> pinned in Task 3 (`tests/test_queries.py::test_resolve_repo_root_stops_at_git_boundary_directory_and_file`).
4. **Strict MCP framing & `RIKA_NESTED=1` before `--repo` pin:** Reject `round_no: true` / `round_no: "1"` with `-32602`, accept `arguments: null`, `id: 0`, `id: ""`, drain `>1 MiB` line cleanly so the next request succeeds, and enter nested empty handshake when `RIKA_NESTED=1` even if `--repo` points to a nonexistent path -> pinned in Task 5 (`tests/test_mcp_server.py`).
5. **Effective-env strip of outer/mixed-case `RIKA_NESTED` in bake-off checks & `--help` exemption under `RIKA_NESTED=1`:** `run_subprocess(..., unset_env=("RIKA_NESTED",))` strips inherited `RIKA_NESTED` from `bootstrap_cmd`/`lint_cmd`/`test_cmd` while `CliAdapterBase.run_turn()` injects `RIKA_NESTED=1`; `rika council --help`, `rika mcp --print-config`, and plain `rika skill` exit `0` under `RIKA_NESTED=1` while guarded commands exit `2` -> pinned in Task 1 (`tests/test_bakeoff.py`) & Task 6 (`tests/test_cli.py`).

---

### Task 1: Config Validation, Linear PEM Redaction, Pure Decisions Projection, `proc.py` Env-Unset & `RIKA_NESTED=1` Injection

**Files:**
- Modify: `src/rika/config.py:16-96`
- Modify: `src/rika/blackboard.py:16-48,171-232`
- Modify: `src/rika/proc.py:12-17,467-485`
- Modify: `src/rika/adapters/base.py:340-416`
- Modify: `src/rika/bakeoff.py:460-491,675-708,805-858`
- Modify: `src/rika/prompts.py:11-42,242-251`
- Test: `tests/test_config.py`, `tests/test_blackboard.py`, `tests/test_proc.py`, `tests/test_adapters.py`, `tests/test_bakeoff.py`, `tests/test_prompts.py`

**Interfaces:**
- Consumes: existing `RikaConfig`, `redact_secrets`, `render_decisions_md`, `run_subprocess`, `CliAdapterBase.run_turn`, `bakeoff._run_tracked_subprocess`, `prompts._SYSTEM_PROTOCOL`/`_RESUMED_PROTOCOL_REMINDER`/`_BAKEOFF_PROTOCOL`.
- Produces:
  - `rika.config.AGENT_NAME_RE: re.Pattern[str]` (`re.compile(r"^[A-Za-z0-9_-]+$")`) and `RikaConfig` `@field_validator("agents")` rejecting keys not matching `AGENT_NAME_RE.fullmatch(name)` or `name.lower() == "rika"`.
  - `rika.blackboard.redact_secrets(text: str) -> str` using a linear single-pass PEM `BEGIN`/`END` scanner.
  - `rika.blackboard.project_decisions_md(decisions: list[dict[str, Any]], max_chars: int) -> str` sharing rollover + hard-cap logic with `render_decisions_md`.
  - `rika.proc.run_subprocess(..., unset_env: Iterable[str] | None = None) -> RunOutput`.
  - `rika.adapters.base.CliAdapterBase.run_turn(...)` injecting `"RIKA_NESTED": "1"` into a copied env dict without mutating caller `env`.
  - `rika.bakeoff._run_tracked_subprocess(..., unset_env: Iterable[str] | None = None)` and `_run_single_check_step` passing `unset_env=("RIKA_NESTED",)`.
  - `rika.prompts._SYSTEM_PROTOCOL`, `_RESUMED_PROTOCOL_REMINDER`, and `_BAKEOFF_PROTOCOL` non-recursion notices.

- [ ] **Step 1: Write failing tests across `tests/test_{config,blackboard,proc,adapters,bakeoff,prompts}.py`**

```python
# tests/test_config.py
def test_agent_profile_names_reject_traversal_and_reserved_rika() -> None:
    ok_cfg = RikaConfig(agents={"codex_alt-1": AgentProfileConfig(adapter="codex")})
    assert "codex_alt-1" in ok_cfg.agents
    for bad_name in ("../../evil", "bad name", "", "rika", "RIKA", "a/b"):
        with pytest.raises(ValidationError):
            RikaConfig(agents={bad_name: AgentProfileConfig(adapter="codex")})

# tests/test_blackboard.py
def test_redact_secrets_linear_on_repeated_unclosed_pem_headers() -> None:
    import time

    payload = "-----BEGIN PRIVATE KEY-----\nMIIEvQbodyline\n" * 5000
    t0 = time.monotonic()
    redacted = redact_secrets(payload)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5
    assert "BEGIN PRIVATE KEY" not in redacted
    assert "[REDACTED]" in redacted
    valid = "-----BEGIN RSA PRIVATE KEY-----\nsecret1\n-----END RSA PRIVATE KEY-----\n-----BEGIN EC PRIVATE KEY-----\nsecret2\n-----END EC PRIVATE KEY-----\n"
    out = redact_secrets(valid)
    assert "secret1" not in out and "secret2" not in out

def test_project_decisions_md_matches_render_without_writing_archive(tmp_path: Path) -> None:
    decisions = [
        {"id": i, "title": f"Decision {i}", "body": "B" * 600, "supersedes_id": None, "locked_at": "2026-12-14T00:00:00Z"}
        for i in range(1, 5)
    ]
    archive_path = tmp_path / "decisions_archive.md"
    projected = project_decisions_md(decisions, max_chars=900)
    assert not archive_path.exists()
    rendered = render_decisions_md(decisions, max_chars=900, archive_path=archive_path)
    assert projected == rendered

# tests/test_proc.py
def test_run_subprocess_unset_env_strips_inherited_and_passed_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIKA_NESTED", "1")
    code = "import os, json; print(json.dumps({'nested': os.environ.get('RIKA_NESTED'), 'keep': os.environ.get('KEEP_VAR')}))"
    out = asyncio.run(
        run_subprocess(
            [sys.executable, "-c", code],
            stdin_text="",
            cwd=tmp_path,
            timeout_sec=10,
            env={"RIKA_NESTED": "1", "KEEP_VAR": "ok"},
            unset_env=("RIKA_NESTED",),
        )
    )
    assert out.exit_code == 0
    import json
    data = json.loads(out.stdout.strip())
    assert data["nested"] is None and data["keep"] == "ok"

# tests/test_adapters.py
def test_run_turn_injects_rika_nested_without_mutating_caller_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        (
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "if args == ['--version']: print('codex 0.177.4'); raise SystemExit(0)\n"
            "if args[:2] == ['login', 'status']: print('Logged in'); raise SystemExit(0)\n"
            "out_idx = args.index('-o') + 1\n"
            "val = os.environ.get('RIKA_NESTED')\n"
            "assert val == '1', f'expected RIKA_NESTED=1, got {val!r}'\n"
            "Path = __import__('pathlib').Path\n"
            "Path(args[out_idx]).write_text(f'NESTED={val}', encoding='utf-8')\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 't-nested'}))\n"
            "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': f'NESTED={val}'}}))\n"
        ),
    )
    _patch_fake_binary(monkeypatch, {"codex": fake_codex})
    adapter = get_adapter("codex", AgentProfileConfig(adapter="codex"))
    caller_env = {"SLOT": "1"}
    ro = asyncio.run(adapter.run_turn("hi", tmp_path, tmp_path / "st1", tmp_path / "s1.ndjson", "READ_ONLY", env=caller_env))
    assert ro.status == "OK" and caller_env == {"SLOT": "1"}
    assert "NESTED=1" in Path(ro.artifact_path).read_text(encoding="utf-8")
    ww = asyncio.run(adapter.run_turn("hi", tmp_path, tmp_path / "st2", tmp_path / "s2.ndjson", "WORKTREE_WRITE", env=caller_env))
    assert ww.status == "OK" and caller_env == {"SLOT": "1"}
    assert "NESTED=1" in (tmp_path / "s2.ndjson").read_text(encoding="utf-8")
    health = asyncio.run(adapter.check_health(smoke=True))
    assert health.smoke_ok is True

# tests/test_bakeoff.py
def test_bakeoff_strips_rika_nested_from_check_commands_but_keeps_on_agent_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    monkeypatch.setenv("RIKA_NESTED", "1")
    check_script = _write_script(
        tmp_path,
        "check_env",
        "import os, sys\nsys.exit(1 if 'RIKA_NESTED' in os.environ else 0)\n",
    )
    agent_script = _write_script(
        tmp_path,
        "fake_codex",
        (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "if sys.argv[1:] == ['--version']: print('codex 0.177.4'); raise SystemExit(0)\n"
            "if sys.argv[1:3] == ['login', 'status']: print('Logged in'); raise SystemExit(0)\n"
            "assert os.environ.get('RIKA_NESTED') == '1'\n"
            "Path('out.txt').write_text('ok', encoding='utf-8')\n"
            "idx = sys.argv.index('-o') + 1\n"
            "Path(sys.argv[idx]).write_text('done', encoding='utf-8')\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 't1'}))\n"
            "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'done'}}))\n"
        ),
    )
    _patch_fake_binaries(monkeypatch, {"codex": agent_script})
    wt_root = tmp_path / "wt"
    check_argv = json.dumps([sys.executable, str(check_script)])
    cfg_path = repo / ".rika" / "config.toml"
    _update_config(
        repo,
        {
            'worktree_root = ""': f"worktree_root = {json.dumps(str(wt_root))}",
            "bootstrap_cmd = []": f"bootstrap_cmd = {check_argv}",
            "lint_cmd = []": f"lint_cmd = {check_argv}",
            "test_cmd = []": f"test_cmd = {check_argv}",
        },
    )
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg_text += '\n[agents.agy]\nenabled = false\n[agents.claude]\nenabled = false\n'
    cfg_path.write_text(cfg_text, encoding="utf-8", newline="\n")
    summary = run_bakeoff(repo)
    assert summary.results[0].agent_name == "codex"
    assert summary.results[0].status == "PASSED"
    assert summary.results[0].check_exit_code == 0

# tests/test_prompts.py
def test_protocol_prompts_include_nested_non_activation_notice() -> None:
    for text in (
        build_discussion_prompt(mode="COUNCIL", round_no=1, brief_md="B", decisions_md="D", manifest_md="M"),
        build_discussion_prompt(mode="CRITIQUE", round_no=2, brief_md="B", decisions_md="D", manifest_md="M", delta_md="X", is_resumed=True),
        build_bakeoff_prompt(brief_md="B", decisions_md="D"),
    ):
        assert "RIKA_NESTED=1" in text
        assert "rika" in text.lower() and "mcp" in text.lower()
```

- [ ] **Step 2: Run all 6 new test cases to confirm RED failure**

Run: `uv run --offline pytest tests/test_config.py::test_agent_profile_names_reject_traversal_and_reserved_rika tests/test_blackboard.py::test_redact_secrets_linear_on_repeated_unclosed_pem_headers tests/test_blackboard.py::test_project_decisions_md_matches_render_without_writing_archive tests/test_proc.py::test_run_subprocess_unset_env_strips_inherited_and_passed_keys tests/test_adapters.py::test_run_turn_injects_rika_nested_without_mutating_caller_env tests/test_bakeoff.py::test_bakeoff_strips_rika_nested_from_check_commands_but_keeps_on_agent_turn tests/test_prompts.py::test_protocol_prompts_include_nested_non_activation_notice -v --basetemp "<scratch>/pytest_t1"`
Expected: FAIL across all newly added assertions.

- [ ] **Step 3: Implement Task 1 changes cleanly**

1. **`src/rika/config.py`**: Export `AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")`. On `RikaConfig`, add `@field_validator("agents")` verifying every key satisfies `isinstance(name, str)`, `AGENT_NAME_RE.fullmatch(name) is not None`, and `name.lower() != "rika"`, else raising `ValueError(f"Invalid agent name '{name}' in config.toml: must match ^[A-Za-z0-9_-]+$ and not equal 'rika'.")` (preserving the `"Invalid agent name"` substring asserted in `tests/test_bakeoff.py:927`).
2. **`src/rika/blackboard.py`**: Replace `_PEM_PRIVATE_KEY_BLOCK_RE` + `_PEM_PRIVATE_KEY_HEADER_RE` with a strict bounded single-pass linear scanner `_redact_pem_private_keys(text: str) -> str`:

```python
_PEM_PRIVATE_KEY_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_PRIVATE_KEY_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

def _redact_pem_private_keys(text: str) -> str:
    """Linear O(N) redaction for closed and unclosed PEM private key blocks."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while True:
        begin = _PEM_PRIVATE_KEY_BEGIN_RE.search(text, pos)
        if begin is None:
            out.append(text[pos:])
            break
        out.append(text[pos : begin.start()])
        out.append("[REDACTED]")
        next_begin = _PEM_PRIVATE_KEY_BEGIN_RE.search(text, begin.end())
        limit = next_begin.start() if next_begin is not None else n
        end = _PEM_PRIVATE_KEY_END_RE.search(text, begin.end(), limit)
        pos = end.end() if end is not None else begin.end()
    return "".join(out)
```

Also in `src/rika/blackboard.py`, extract `_compute_decisions_projection(decisions: list[dict[str, Any]], max_chars: int) -> tuple[str, set[Any]]` from `render_decisions_md`, add `project_decisions_md(decisions: list[dict[str, Any]], max_chars: int) -> str` (pure read-only return without file writes), and reuse `_compute_decisions_projection` inside `render_decisions_md`.

3. **`src/rika/proc.py`**: Import `Iterable` from `collections.abc`. Add `unset_env: Iterable[str] | None = None` to `run_subprocess`. When `env is not None or unset_env is not None`: start from `merged_env = dict(os.environ)`, update with `env` if provided, then drop keys matching `unset_env` (matching `k.casefold()` on `sys.platform == "win32"`, exact on POSIX).
4. **`src/rika/adapters/base.py`**: In `CliAdapterBase.run_turn`, construct `turn_env = {**(env or {}), "RIKA_NESTED": "1"}` and pass `env=turn_env` to `run_subprocess` (covering `READ_ONLY`, `WORKTREE_WRITE`, and `check_health(smoke=True)` without mutating caller `env`).
5. **`src/rika/bakeoff.py`**: Add `Iterable` import (`src/rika/bakeoff.py:15`) and `unset_env: Iterable[str] | None = None` to `_run_tracked_subprocess` forwarding to `run_subprocess`; pass `unset_env=("RIKA_NESTED",)` inside `_run_single_check_step` (used by `bootstrap_cmd`, `lint_cmd`, `test_cmd`).
6. **`src/rika/prompts.py`**: Add an explicit rule in `_SYSTEM_PROTOCOL`, `_RESUMED_PROTOCOL_REMINDER`, and `_BAKEOFF_PROTOCOL`: never invoke `rika` CLI commands or `rika mcp` tools inside a Rika child agent turn (`RIKA_NESTED=1`). Preserve the exact existing strings `"do NOT run shell/terminal commands"` (`tests/test_prompts.py:408-409`) and `"Do NOT run shell/terminal commands"` (`tests/test_prompts.py:430`), and do NOT introduce capitalized `"None"` inside `_SYSTEM_PROTOCOL` or `_RESUMED_PROTOCOL_REMINDER` (`tests/test_prompts.py:356`).

- [ ] **Step 4: Run targeted and full regression tests**

Run: `uv run --offline pytest tests/test_config.py tests/test_blackboard.py tests/test_proc.py tests/test_adapters.py tests/test_bakeoff.py tests/test_prompts.py -v -W error --basetemp "<scratch>/pytest_t1"`
Expected: All pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/config.py src/rika/blackboard.py src/rika/proc.py src/rika/adapters/base.py src/rika/bakeoff.py src/rika/prompts.py tests/test_config.py tests/test_blackboard.py tests/test_proc.py tests/test_adapters.py tests/test_bakeoff.py tests/test_prompts.py
git commit -m "feat: harden config validation, linear PEM redaction, and RIKA_NESTED env propagation"
```

---

### Task 2: Dedicated `ReadOnlyDatabase`, Pure Health Projection, Unbounded `list_round_agents`, & Zombie Alignment (`src/rika/db.py`)

**Files:**
- Modify: `src/rika/db.py:1-25,208-228,291-297,480-586,687-699,927-945,1069-1119,1145-1156,1221-1305`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: existing `src/rika/db.py` schema and timestamp/process helpers.
- Produces:
  - `rika.db.ReadOnlyDatabase(db_path: Path)`:
    - `connect_read_only() -> Iterator[sqlite3.Connection]`
    - `snapshot() -> Iterator[ReadOnlyDatabase]` (reentrant `threading.local()` single-connection `BEGIN DEFERRED` / `ROLLBACK` context manager)
    - `get_room(room_id: str = "default") -> dict[str, Any]`
    - `get_agent_health(agent_name: str, now_utc: datetime | None = None, room_id: str = "default") -> dict[str, Any]`
    - `list_agent_health(now_utc: datetime | None = None, room_id: str = "default") -> list[dict[str, Any]]`
    - `get_active_session(agent_name: str, room_id: str = "default") -> dict[str, Any] | None`
    - `get_latest_round(room_id: str = "default") -> dict[str, Any] | None`
    - `get_round(round_no: int, room_id: str = "default") -> dict[str, Any] | None`
    - `list_rounds(room_id: str = "default") -> list[dict[str, Any]]`
    - `get_round_delta(round_no: int, room_id: str = "default") -> dict[str, Any] | None`
    - `get_latest_round_delta(room_id: str = "default") -> dict[str, Any] | None`
    - `has_round_agent(round_no: int, agent_name: str, room_id: str = "default") -> bool`
    - `list_round_agents(room_id: str = "default") -> set[tuple[int, str]]`
    - `list_decisions(room_id: str = "default") -> list[dict[str, Any]]`
    - `count_decisions(room_id: str = "default") -> int`
    - `list_events(limit: int = 200, room_id: str = "default") -> list[dict[str, Any]]`
    - `list_worktrees(room_id: str = "default") -> list[dict[str, Any]]`
    - `get_worktree(worktree_id: int, room_id: str = "default") -> dict[str, Any] | None`
  - `rika.db.Database`: adds `get_latest_round_delta`, `list_round_agents`, `count_decisions`; updates `has_round_agent` to also exclude `type != 'BAKEOFF_CHECK'`; updates `_is_process_alive` to treat `psutil.STATUS_ZOMBIE` as dead.

- [ ] **Step 1: Write failing tests in `tests/test_db.py`**

```python
def test_read_only_database_missing_file_raises_without_creating_dir_or_db(tmp_path: Path) -> None:
    missing_db = tmp_path / "never_created" / "state.sqlite"
    ro = ReadOnlyDatabase(missing_db)
    with pytest.raises(FileNotFoundError):
        with ro.connect_read_only():
            pass
    assert not missing_db.parent.exists()
    assert not missing_db.exists()

def test_read_only_database_pragmas_and_query_only_blocks_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _setup_db(tmp_path)
    executed: list[str] = []
    orig_connect = sqlite3.connect
    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: orig_connect(*a, **{**kw, "factory": _SpyConn}))
    ro = ReadOnlyDatabase(db.db_path)
    with ro.connect_read_only() as conn:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM rooms")
    assert not any("journal_mode" in sql.lower() for sql in executed)

def test_read_only_database_projects_expired_cooldown_without_writing(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_agent_health("agy", "RATE_LIMITED", cooldown_until=past, last_error="429 past")
    db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=future, last_error="429 future")
    ro = ReadOnlyDatabase(db.db_path)
    agy = ro.get_agent_health("agy", now_utc=now)
    assert agy["status"] == "READY" and agy["cooldown_until"] is None and agy["last_error"] is None
    rows = {r["agent_name"]: r for r in ro.list_agent_health(now_utc=now)}
    assert rows["agy"]["status"] == "READY" and rows["codex"]["status"] == "RATE_LIMITED"
    # Raw DB row must still be untouched RATE_LIMITED
    with db.connect() as conn:
        raw = conn.execute("SELECT status, cooldown_until FROM agent_health WHERE agent_name = 'agy'").fetchone()
    assert raw["status"] == "RATE_LIMITED" and raw["cooldown_until"] == past

def test_read_only_database_snapshot_uses_single_deferred_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _setup_db(tmp_path)
    connect_calls = 0
    executed: list[str] = []
    orig_connect = sqlite3.connect

    class _SpyConn(sqlite3.Connection):
        def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
            executed.append(sql)
            return super().execute(sql, parameters)

    def _spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return orig_connect(*args, **{**kwargs, "factory": _SpyConn})

    monkeypatch.setattr(sqlite3, "connect", _spy_connect)
    ro = ReadOnlyDatabase(db.db_path)
    with ro.snapshot() as snap:
        assert snap.get_room()["id"] == "default"
        assert snap.count_decisions() == 0
        assert snap.list_rounds() == []
    assert connect_calls == 1
    assert executed[0].startswith("PRAGMA") and "BEGIN DEFERRED" in executed
    assert executed[-1] == "ROLLBACK"

def test_list_round_agents_unbounded_and_excludes_system_and_bakeoff_checks(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "legacy_bot", "TURN_OK", "ok", lease_token=tok)
        db.log_event(1, "rika", "ROUND_COMPILED", "delta", lease_token=tok)
        db.log_event(1, "agy", "BAKEOFF_CHECK", "check", lease_token=tok)
        for idx in range(210):
            db.log_event(1, "rika", "SCHEMA_WARNING", f"w-{idx}", lease_token=tok)
    finally:
        db.release_lease(tok)
    ro = ReadOnlyDatabase(db.db_path)
    pairs = ro.list_round_agents()
    assert (1, "legacy_bot") in pairs
    assert (1, "rika") not in pairs and (1, "agy") not in pairs
    assert ro.has_round_agent(1, "legacy_bot") is True
    assert ro.has_round_agent(1, "agy") is False

def test_get_latest_round_delta_and_count_decisions(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "r1a1", tok)
        db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "r1a2", tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.lock_decision("D1", "Body", None, tok)
        db.lock_decision("D2", "Body 2", 1, tok)
    finally:
        db.release_lease(tok)
    ro = ReadOnlyDatabase(db.db_path)
    latest = ro.get_latest_round_delta()
    assert latest is not None and latest["round_no"] == 1 and latest["attempt_no"] == 2 and latest["content_md"] == "r1a2"
    assert ro.count_decisions() == 2

def test_is_process_alive_treats_zombie_as_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    from rika import db as rika_db

    class _ZombieProc:
        def status(self) -> str:
            return psutil.STATUS_ZOMBIE
        def create_time(self) -> float:
            return 100.0

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", lambda pid: _ZombieProc())
    assert rika_db._is_process_alive(1234, None) is False
    assert rika_db._is_process_alive(1234, 100.0) is False
```

- [ ] **Step 2: Run new `tests/test_db.py` cases to confirm RED failure**

Run: `uv run --offline pytest tests/test_db.py -k "read_only_database or list_round_agents or latest_round_delta or zombie" -v --basetemp "<scratch>/pytest_t2"`
Expected: FAIL (`ImportError: cannot import name 'ReadOnlyDatabase'`).

- [ ] **Step 3: Implement `ReadOnlyDatabase`, shared SQL SELECT helpers, and `_is_process_alive` zombie check in `src/rika/db.py`**

Key structural rules in `src/rika/db.py`:
- Import `threading` at top.
- Extract module-level pure SQL helpers (`_sql_get_room`, `_sql_get_agent_health`, `_sql_list_agent_health`, `_sql_get_active_session`, `_sql_get_latest_round`, `_sql_get_round`, `_sql_list_rounds`, `_sql_get_round_delta`, `_sql_get_latest_round_delta`, `_sql_has_round_agent`, `_sql_list_round_agents`, `_sql_list_decisions`, `_sql_count_decisions`, `_sql_list_events`, `_sql_list_worktrees`, `_sql_get_worktree`) and helper `_project_health_row(row, now) -> dict[str, Any]` (`if row["cooldown_until"] is not None and _parse_utc(row["cooldown_until"]) <= now: status="READY", cooldown_until=None, last_error=None`). `_sql_list_round_agents` queries `SELECT DISTINCT round_no, author FROM events WHERE room_id = ? AND round_no >= 1 AND author != '' AND author != 'rika' AND type != 'BAKEOFF_CHECK'` for full parity with `has_round_agent`.
- `ReadOnlyDatabase` stores `self.db_path = Path(db_path)` and `self._local = threading.local()`. Inside `connect_read_only()`, verify `self.db_path.is_file()` before `sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0, isolation_level=None)` + `PRAGMA busy_timeout=5000`, `PRAGMA query_only=ON`, `PRAGMA foreign_keys=ON`. Inside `snapshot()`, if `getattr(self._local, "conn", None)` is already open, yield `self` reentrantly; otherwise open `connect_read_only()`, run `conn.execute("BEGIN DEFERRED")`, store in `self._local.conn`, yield `self`, and in `finally:` run `if conn.in_transaction: conn.execute("ROLLBACK")` before resetting `self._local.conn = None` and exiting `connect_read_only()`. Method calls check `getattr(self._local, "conn", None)` first so all queries inside `with ro_db.snapshot():` share that single transaction.
- Keep `Database.get_agent_health` / `Database.list_agent_health` writable as existing tests expect, and update `_is_process_alive` to instantiate `proc = psutil.Process(pid)`: return `False` when `proc.status() == psutil.STATUS_ZOMBIE` regardless of `expected_create_time`; catch `(psutil.NoSuchProcess, psutil.ZombieProcess, OSError)` BEFORE `psutil.AccessDenied` (since `ZombieProcess` subclasses `AccessDenied` in `psutil`), returning `False` for the former and `expected_create_time is None` for `AccessDenied`.

- [ ] **Step 4: Run `tests/test_db.py`**

Run: `uv run --offline pytest tests/test_db.py -v -W error --basetemp "<scratch>/pytest_t2"`
Expected: All `test_db.py` tests pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/db.py tests/test_db.py
git commit -m "feat(db): add ReadOnlyDatabase facade, pure health projection, and unbounded round-agent queries"
```

---

### Task 3: Shared Layer 1 Read-Only Query Engine (`src/rika/queries.py`)

**Files:**
- Create: `src/rika/queries.py`
- Test: `tests/test_queries.py`

**Interfaces:**
- Consumes: `AGENT_NAME_RE`, `RikaConfig`, `load_config` (`rika.config`); `collect_round_manifest_entries`, `project_decisions_md`, `redact_secrets` (`rika.blackboard`); `ReadOnlyDatabase` (`rika.db`).
- Produces:
  - Constants: `AGENT_NAME_RE`, `SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")`, `MAX_READ_BYTES = 10_485_760`, `DEFAULT_SLICE_CHARS = 50_000`, `MAX_SLICE_CHARS = 100_000`.
  - Exceptions: `QueryError(RuntimeError)`, `RoomNotInitializedError(QueryError)`, `RepoScopeError(QueryError)`, `InvalidQueryParamError(QueryError)`, `ArtifactNotFoundError(QueryError)`, `ForbiddenPathError(QueryError)`.
  - Containment & File Helpers:
    - `resolve_repo_root(repo_path: str | None = None, *, pinned_repo: Path | None = None) -> Path`
    - `load_optional_config(rika_dir: Path, *, real_rika: Path | None = None) -> RikaConfig`
    - `read_contained_text(path: Path, real_anchor: Path, *, missing_is_ok: bool = False, max_bytes: int = MAX_READ_BYTES, redact: bool = True) -> str`
    - `resolve_worktree_diff_path(repo_root: Path, run_id: str, agent_name: str) -> tuple[str, Path]`
  - Read-Only Query Functions:
    - `read_room_summary(repo_root: Path) -> dict[str, Any]`
    - `read_hot_context(repo_root: Path) -> dict[str, Any]`
    - `collect_room_state(repo_root: Path) -> dict[str, Any]`
    - `read_round_delta(repo_root: Path, round_no: int) -> dict[str, Any]`
    - `read_registered_artifact(repo_root: Path, round_no: int, agent_name: str, *, offset: int = 0, max_chars: int | None = DEFAULT_SLICE_CHARS) -> dict[str, Any]`
    - `read_worktree_diff(repo_root: Path, worktree_id: int, *, offset: int = 0, max_chars: int | None = DEFAULT_SLICE_CHARS) -> dict[str, Any]`

- [ ] **Step 1: Write failing tests in `tests/test_queries.py`**

```python
def test_resolve_repo_root_pinned_allows_root_and_subdir_and_rejects_outside(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sub = repo / "pkg" / "sub"
    sub.mkdir(parents=True)
    init_blackboard(repo)
    outside = tmp_path / "other"
    outside.mkdir()
    init_blackboard(outside)
    assert os.path.normcase(str(resolve_repo_root(pinned_repo=repo))) == os.path.normcase(os.path.realpath(repo))
    assert os.path.normcase(str(resolve_repo_root(str(sub), pinned_repo=repo))) == os.path.normcase(os.path.realpath(repo))
    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(outside), pinned_repo=repo)

def test_resolve_repo_root_unpinned_walks_up_and_wraps_nul_and_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    sub = repo / "src" / "deep"
    sub.mkdir(parents=True)
    init_blackboard(repo)
    monkeypatch.chdir(sub)
    assert os.path.normcase(str(resolve_repo_root())) == os.path.normcase(os.path.realpath(repo))
    with pytest.raises(RepoScopeError):
        resolve_repo_root("bad\x00path")
    with pytest.raises(RepoScopeError):
        resolve_repo_root(str(tmp_path / "does_not_exist"))

def test_resolve_repo_root_stops_at_git_boundary_directory_and_file(tmp_path: Path) -> None:
    parent = tmp_path / "outer"
    parent.mkdir()
    init_blackboard(parent)
    git_dir_repo = parent / "inner_git_dir"
    (git_dir_repo / ".git").mkdir(parents=True)
    nested1 = git_dir_repo / "a" / "b"
    nested1.mkdir(parents=True)
    with pytest.raises(RoomNotInitializedError):
        resolve_repo_root(str(nested1))
    wt_repo = parent / "inner_worktree"
    (wt_repo / "sub").mkdir(parents=True)
    (wt_repo / ".git").write_text("gitdir: /somewhere\n", encoding="utf-8")
    with pytest.raises(RoomNotInitializedError):
        resolve_repo_root(str(wt_repo / "sub"))

def test_symlink_escapes_rejected_across_rika_dir_and_files(tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    # Also initialize a separate repo, then test os.symlink replacements of .rika, .rika/artifacts,
    # state.sqlite, config.toml, BRIEF.md, r1_agy.md, and bakeoff diff; skip if OS forbids symlinks,
    # otherwise assert ForbiddenPathError on read_room_summary / read_hot_context / read_registered_artifact / read_worktree_diff.
    try:
        probe = tmp_path / "probe_link"
        os.symlink(outside, probe)
        probe.unlink()
    except (OSError, NotImplementedError):
        pytest.skip("OS does not allow symlink creation")
    repo = tmp_path / "repo"
    init_blackboard(repo)
    (repo / ".rika" / "BRIEF.md").unlink()
    os.symlink(outside, repo / ".rika" / "BRIEF.md")
    with pytest.raises(ForbiddenPathError):
        read_hot_context(repo)

def test_read_hot_context_uses_canonical_sqlite_decisions_and_latest_compiled_delta(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "delta-r1", tok)
        db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
        db.lock_decision("Use SQLite", "Canonical store.", None, tok)
        db.create_round(2, 1, "CRITIQUE", 2, tok)
        db.set_agent_health("agy", "ERROR", last_error="Authorization: Bearer sk-secret-12345", lease_token=tok)
    finally:
        db.release_lease(tok)
    (repo / ".rika" / "DECISIONS.md").write_text("# STALE JUNK", encoding="utf-8")
    hot = read_hot_context(repo)
    assert "### D-1: Use SQLite" in hot["decisions_md"]
    assert "STALE JUNK" not in hot["decisions_md"]
    assert hot["latest_delta"] is not None and hot["latest_delta"]["round_no"] == 1
    agy_entry = next(a for a in hot["agents"] if a["name"] == "agy")
    assert "sk-secret-12345" not in (agy_entry["last_error"] or "")

def test_read_round_delta_returns_latest_attempt_and_validates_params(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "attempt-1", tok)
        db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "attempt-2", tok)
    finally:
        db.release_lease(tok)
    delta = read_round_delta(repo, 1)
    assert delta["attempt_no"] == 2 and delta["content_md"] == "attempt-2"
    assert delta["delta_path"] == ".rika/deltas/r1_delta.md"
    with pytest.raises(InvalidQueryParamError):
        read_round_delta(repo, 0)
    with pytest.raises(InvalidQueryParamError):
        read_round_delta(repo, True)  # type: ignore[arg-type]
    with pytest.raises(ArtifactNotFoundError):
        read_round_delta(repo, 99)

def test_read_registered_artifact_and_worktree_diff_pagination_bounds_and_max_bytes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("bakeoff", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "agy", "TURN_OK", "ok", lease_token=tok)
        db.finish_round(1, "COMPLETED", 1, tok, new_phase="COUNCIL", current_round=1)
        wt_ok = db.create_worktree("20261214T000000Z-abcdef", "agy", "rika/r/agy", "/wt/agy", "abc", tok)
        wt_cleaned = db.create_worktree("20261214T000000Z-abcdef", "codex", "rika/r/codex", "/wt/codex", "abc", tok)
        db.mark_worktree_cleaned(wt_cleaned, tok)
        wt_bad_id = db.create_worktree("../escape", "agy", "b", "/wt/bad", "abc", tok)
    finally:
        db.release_lease(tok)
    art = repo / ".rika" / "artifacts" / "r1_agy.md"
    atomic_write_text(art, "0123456789sk-live-secret999")
    diff = repo / ".rika" / "artifacts" / "bakeoff_20261214T000000Z-abcdef_agy.diff"
    atomic_write_text(diff, "+diff line OPENAI_API_KEY=sk-proj-secret1234\n")
    s1 = read_registered_artifact(repo, 1, "agy", offset=2, max_chars=4)
    assert s1["path"] == ".rika/artifacts/r1_agy.md" and s1["content"] == "2345" and s1["truncated"] is True and s1["next_offset"] == 6
    s_eof = read_registered_artifact(repo, 1, "agy", offset=9999)
    assert s_eof["content"] == "" and s_eof["truncated"] is False and s_eof["next_offset"] is None
    d1 = read_worktree_diff(repo, wt_ok)
    assert d1["path"] == ".rika/artifacts/bakeoff_20261214T000000Z-abcdef_agy.diff"
    assert "sk-proj-secret1234" not in d1["content"]
    for bad_max in (0, 100_001, True):
        with pytest.raises(InvalidQueryParamError):
            read_registered_artifact(repo, 1, "agy", max_chars=bad_max)  # type: ignore[arg-type]
    with pytest.raises(ArtifactNotFoundError):
        read_registered_artifact(repo, 1, "rika")
    with pytest.raises(ArtifactNotFoundError):
        read_worktree_diff(repo, wt_cleaned)
    with pytest.raises(ForbiddenPathError):
        read_worktree_diff(repo, wt_bad_id)

def test_collect_room_state_matches_v010_schema_and_omits_individual_symlinked_artifact(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    tok = db.acquire_lease("council", os.getpid(), None)
    try:
        db.create_round(1, 1, "COUNCIL", 2, tok)
        db.log_event(1, "legacy_bot", "TURN_OK", "ok", lease_token=tok)
        for i in range(205):
            db.log_event(1, "rika", "SCHEMA_WARNING", f"w{i}", lease_token=tok)
    finally:
        db.release_lease(tok)
    atomic_write_text(repo / ".rika" / "artifacts" / "r1_legacy_bot.md", "legacy")
    state = collect_room_state(repo)
    assert set(state) == {"room", "quorum", "brief_md", "decisions_md", "manifest_md", "decisions", "agents", "rounds", "events", "artifacts", "worktrees"}
    assert any(a["path"] == ".rika/artifacts/r1_legacy_bot.md" for a in state["artifacts"])
```

- [ ] **Step 2: Run new `tests/test_queries.py` to confirm RED failure**

Run: `uv run --offline pytest tests/test_queries.py -v --basetemp "<scratch>/pytest_t3"`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.queries'`).

- [ ] **Step 3: Implement `src/rika/queries.py` matching exact spec schemas**

Design rules for `src/rika/queries.py`:
- **Containment & file helpers:**
  - `_norm_path(p: Path) -> Path`: `Path(os.path.normcase(os.path.realpath(p)))` and `_is_within(child_real: Path, anchor_real: Path) -> bool` + `_same_real(a: Path, b: Path) -> bool` using `os.path.normcase`. Note: path containment comparisons use `_norm_path`, while `resolve_repo_root` returns `Path(os.path.realpath(...))` preserving canonical filesystem case (`test_print_config...` exact equality).
  - `_assert_contained_rika_dir(repo_root: Path) -> tuple[Path, Path]` returning `(rika_dir, real_rika)`: check `rika_dir.is_symlink()` BEFORE `.exists()` -> `ForbiddenPathError`; if absent -> `RoomNotInitializedError`; if not `is_dir()` -> `ForbiddenPathError`; verify `not _same_real(real_rika, real_repo)` and `_is_within(real_rika, real_repo)` -> else `ForbiddenPathError`.
  - `_assert_contained_regular_file(path: Path, real_anchor: Path, *, missing_is_ok: bool = False, missing_exc: type[QueryError] = RoomNotInitializedError) -> Path | None`: check `if real_anchor.is_symlink(): raise ForbiddenPathError(...)`, normalize `anchor_real = _norm_path(real_anchor)` internally, check `path.is_symlink()` first -> `ForbiddenPathError`; resolve `real_path = Path(os.path.realpath(path))` -> verify `_is_within(real_path, anchor_real)` and `not _same_real(real_path, anchor_real)` -> else `ForbiddenPathError`; if not `real_path.exists()`: return `None` if `missing_is_ok` else raise `missing_exc`; if not `real_path.is_file()` -> raise `ForbiddenPathError`; return `real_path`.
  - `_assert_contained_artifacts_dir(rika_dir: Path, real_rika: Path) -> tuple[Path, Path] | None`: if `artifacts_dir.is_symlink()` -> `ForbiddenPathError`; if not `artifacts_dir.exists()`: return `None`; if not `artifacts_dir.is_dir()` -> `ForbiddenPathError`; verify `_is_within(real_artifacts, real_rika)` -> else `ForbiddenPathError`; return `(artifacts_dir, real_artifacts)`.
  - `load_optional_config(rika_dir: Path, *, real_rika: Path | None = None) -> RikaConfig`: when `real_rika is None`, check `if rika_dir.is_symlink(): raise ForbiddenPathError(...)`, return `RikaConfig()` if `not rika_dir.exists()` (so `doctor` works pre-`init`), raise `ForbiddenPathError` if not `rika_dir.is_dir()`, and verify `rika_dir` is contained within `_norm_path(rika_dir.parent)` (`not _same_real(...)`). Always check `_assert_contained_regular_file(rika_dir / "config.toml", anchor_real, missing_is_ok=True)` before `load_config(rika_dir)` (returning `RikaConfig()` if `config.toml` is absent).
  - `read_contained_text(path: Path, real_anchor: Path, *, missing_is_ok: bool = False, max_bytes: int = MAX_READ_BYTES, redact: bool = True) -> str`: validate `_assert_contained_regular_file` (`ArtifactNotFoundError` when not `missing_is_ok`), enforce `stat().st_size <= max_bytes` (`InvalidQueryParamError`), read with `encoding="utf-8", errors="replace"`, and apply `redact_secrets` if `redact=True`.
- **Path & parameter validation:**
  - In `resolve_repo_root`: wrap `os.path.expanduser`, `os.path.realpath`, `.is_dir()`, and `.exists()` in `try ... except (ValueError, OSError)` raising `RepoScopeError`. Both pinned (`pinned_repo` must be an existing directory) and unpinned (`start` must be an existing directory, resolved via `start = Path(os.path.realpath(...))` before walking `.parents`) validate `.is_dir()`. In unpinned mode, walk `[start, *start.parents]`: if `(candidate / ".rika" / "state.sqlite")` exists (or `.is_symlink()`), run `_assert_contained_rika_dir` and `_assert_contained_regular_file` on `state.sqlite` and return `Path(os.path.realpath(candidate))`; otherwise if `(candidate / ".git").exists()` or `(candidate / ".git").is_symlink()`, stop walking immediately and raise `RoomNotInitializedError`.
  - Helper `_validate_positive_int(value: Any, name: str) -> int` and `_validate_slice_params(offset: int, max_chars: int | None)` rejecting `bool` (`isinstance(x, bool)`), `offset < 0`, and `max_chars < 1 or max_chars > MAX_SLICE_CHARS`.
- **Single-snapshot assembly & diff path resolution:**
  - `read_room_summary`, `read_hot_context`, and `collect_room_state` validate `.rika`, `state.sqlite`, and `_assert_contained_artifacts_dir` (raising `ForbiddenPathError` if `.rika/artifacts` itself is a symlink), then each acquire **one** `with ReadOnlyDatabase(db_path).snapshot() as ro_db:` block reusing internal `_build_summary_components(...)`. Individual per-worktree `.diff` or per-agent artifact `ForbiddenPathError` checks are caught per row inside `read_room_summary` / `collect_room_state` (emitting `has_diff=False, diff_path=None` / omitting individual symlinked artifacts so `/api/state` stays `200`, while `read_registered_artifact` / `read_worktree_diff` raise `ForbiddenPathError` -> `403`). `read_hot_context` computes `decisions_md` via `project_decisions_md(decisions, cfg.budgets.decisions_max_chars)` and redacts `agents[*].last_error`.
  - `read_round_delta` validates `round_no` (`InvalidQueryParamError`), enforces `_assert_contained_rika_dir` + `_assert_contained_regular_file(state.sqlite)` before querying SQLite via `ReadOnlyDatabase.get_round_delta(round_no)`, and raises `ArtifactNotFoundError` if absent.
  - `read_registered_artifact` and `read_worktree_diff` enforce `MAX_READ_BYTES` on `real_path.stat().st_size` BEFORE reading, decode with `encoding="utf-8", errors="replace"`, apply `redact_secrets()`, handle `offset >= total_chars`, and return the exact dicts from spec Section 5.2.
  - `resolve_worktree_diff_path(repo_root, run_id, agent_name)` validates `SAFE_ID_RE` and `".."` (`ForbiddenPathError`), asserts `.rika` containment (`ForbiddenPathError`) and `.rika/artifacts` containment (`ForbiddenPathError`, permitting nonexistent `.rika/artifacts` or `.diff` target via `realpath` prefix check so `bakeoff.py` can resolve targets before creating them), checks symlink-free diff target (`ForbiddenPathError`), and returns `(f".rika/artifacts/{filename}", Path(repo_root) / ".rika" / "artifacts" / filename)` (preserving caller's un-expanded `repo_root` prefix so Windows 8.3 CI `TEMP` assertions like `tests/test_bakeoff.py:307` pass). Then `read_worktree_diff` checks `abs_path.is_file()` (`ArtifactNotFoundError`), `stat().st_size <= MAX_READ_BYTES` (`InvalidQueryParamError`), and reads/redacts/slices.

- [ ] **Step 4: Run `tests/test_queries.py`**

Run: `uv run --offline pytest tests/test_queries.py -v -W error --basetemp "<scratch>/pytest_t3"`
Expected: All pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/queries.py tests/test_queries.py
git commit -m "feat(queries): add shared Layer 1 read-only query engine and symlink containment"
```

---

### Task 4: Refactor `ui_server.py`, `cli.py status`, `bakeoff.py`, & `orchestrator.py` onto `src/rika/queries.py`

**Files:**
- Modify: `src/rika/ui_server.py:39-65,335-494,741-935`
- Modify: `src/rika/cli.py:46-52,150-336`
- Modify: `src/rika/bakeoff.py:45-58,131-136,897-905,1051-1090,1250-1255`
- Modify: `src/rika/orchestrator.py:121-126`
- Test: `tests/test_ui_server.py:980-1025`, `tests/test_cli.py:410-460`

**Interfaces:**
- Consumes: Task 2 (`ReadOnlyDatabase`) and Task 3 (`rika.queries`: `QueryError`, `RoomNotInitializedError`, `RepoScopeError`, `InvalidQueryParamError`, `ArtifactNotFoundError`, `ForbiddenPathError`, `collect_room_state`, `load_optional_config`, `read_contained_text`, `read_registered_artifact`, `read_room_summary`, `read_worktree_diff`, `resolve_worktree_diff_path`).
- Produces:
  - Unified `ui_server.py` GET state/artifact/diff/SSE endpoints backed cleanly by `queries.py` with exact HTTP status mapping (`403` `ForbiddenPathError`, `400` `InvalidQueryParamError`/`RepoScopeError`/`ValueError`/`TOMLDecodeError`, `404` `RoomNotInitializedError`/`ArtifactNotFoundError`/`FileNotFoundError`/`KeyError`, `500` `sqlite3.Error`/`OSError`) and `UiServerHandle` security headers preserved.
  - Pure read-only plain `rika status` (`queries.read_room_summary(Path.cwd())`), while `rika status --clear-cooldown` reconciles startup recovery under lease and clears cooldowns cleanly.
  - Deduplicated helpers in `bakeoff.py` and `orchestrator.py`.

- [ ] **Step 1: Update & add failing tests in `tests/test_ui_server.py` and `tests/test_cli.py`**

1. In `tests/test_cli.py`: replace `test_status_runs_reconcile_startup_recovery` (lines 410-458) with two tests:
   - `test_status_is_read_only_and_does_not_run_startup_recovery` (sets stale lease + `RUNNING` round + `ACTIVE` worktree + expired cooldown row; runs `CliRunner().invoke(app, ["status"])` -> `exit_code == 0`, projects `READY` in CLI output, AND asserts raw `leases`, `rounds.status == 'RUNNING'`, `worktrees.status == 'ACTIVE'`, and raw `agent_health.status` were **not modified** in SQLite).
   - `test_status_clear_cooldown_runs_reconcile_startup_recovery` (same setup; runs `CliRunner().invoke(app, ["status", "--clear-cooldown", "all"])` -> `exit_code == 0` AND asserts stale lease cleared, round marked `FAILED`, worktree marked `ERROR`, and expired cooldowns reset).
2. In `tests/test_ui_server.py:982-1022`: update `Database.get_room` / `Database.get_worktree` monkeypatches to `ReadOnlyDatabase.get_room` / `ReadOnlyDatabase.get_worktree`, and add `test_ui_state_and_diff_reject_escaped_symlinks_with_403` (verifying `ForbiddenPathError` -> `403` JSON on `/api/state` when `.rika/artifacts` or `BRIEF.md` is a symlink, `ForbiddenPathError` -> `403` text on `/api/worktrees/<id>/diff`, and canonical `decisions_md` returned even when disk `DECISIONS.md` diverges).

- [ ] **Step 2: Run updated `tests/test_cli.py` and `tests/test_ui_server.py` tests to confirm RED**

Run: `uv run --offline pytest tests/test_cli.py tests/test_ui_server.py -k "read_only or clear_cooldown or sqlite3 or escaped_symlinks" -v --basetemp "<scratch>/pytest_t4"`
Expected: FAIL (plain `status` still runs `reconcile_startup_recovery`; `ui_server` still uses `Database`).

- [ ] **Step 3: Refactor `src/rika/ui_server.py`, `src/rika/cli.py`, `src/rika/bakeoff.py`, and `src/rika/orchestrator.py`**

1. **`src/rika/ui_server.py`:**
   - Remove `_ARTIFACT_FILE_RE`, `_AGENT_NAME_RE`, `_SAFE_ID_RE`, `_load_optional_config`, `_read_optional_text`, `_is_registered_artifact`, and `_collect_room_state`. Keep `_COOKIE_NAME`, `_CSP_VALUE`, `_SECURITY_HEADERS`, `_SecurityMiddleware`, `_SafeStaticFiles`, streaming/redaction helpers, POST handlers, `create_ui_app`, and `serve_ui`.
   - In `state_endpoint`: call `await anyio.to_thread.run_sync(queries.collect_room_state, resolved_repo)`; map `ForbiddenPathError` -> `403`, `(InvalidQueryParamError, RepoScopeError, ValueError, tomllib.TOMLDecodeError)` -> `400`, `(RoomNotInitializedError, ArtifactNotFoundError, FileNotFoundError, KeyError)` -> `404`, `(sqlite3.Error, OSError)` -> `500` (`JSONResponse({"error": ...})`).
   - In `artifact_endpoint`: validate `round_no` integer format if needed, then call `await anyio.to_thread.run_sync(lambda: queries.read_registered_artifact(resolved_repo, round_no, raw_agent, max_chars=None))` -> return `PlainTextResponse(result["content"], status_code=200, media_type="text/plain; charset=utf-8")`; map `ForbiddenPathError` -> `403`, `(InvalidQueryParamError, RepoScopeError, ValueError, tomllib.TOMLDecodeError)` -> `400`, `(RoomNotInitializedError, ArtifactNotFoundError, FileNotFoundError)` -> `404`, `(sqlite3.Error, OSError)` -> `500` (`PlainTextResponse`).
   - In `worktree_diff_endpoint`: parse `worktree_id`, call `await anyio.to_thread.run_sync(lambda: queries.read_worktree_diff(resolved_repo, wt_id, max_chars=None))`, same `PlainTextResponse` mapping (`403`/`400`/`404`/`500`).
   - In `stream_endpoint`: call `queries.collect_room_state(resolved_repo)` on initial and `1 Hz` polls; catch `(QueryError, UiServerError, FileNotFoundError, KeyError, ValueError, tomllib.TOMLDecodeError, sqlite3.Error, OSError)`. Note `_collect_room_state` can remain only if no caller imports it (already verified `Select-String` found zero references in `tests/`).
2. **`src/rika/cli.py`:**
   - Replace `_load_optional_config` in `doctor` with `queries.load_optional_config(Path.cwd() / ".rika")`, updating line 162 to catch `(QueryError, OSError, ValueError, tomllib.TOMLDecodeError)`.
   - Update `status`:
     - If `clear_cooldown is None`: call `summary = queries.read_room_summary(Path.cwd())` (mapping `QueryError` / `ValueError` / `tomllib.TOMLDecodeError` / `sqlite3.Error` / `OSError` / `KeyError` cleanly to `typer.echo(..., err=True)` + `Exit(code=1)`) and echo formatted lines directly from `summary` (`room`, `latest_round`, `active_worktrees`, `agents`).
     - If `clear_cooldown is not None`: run `Database(db_path).reconcile_startup_recovery(...)`, validate target against `known_agents`, acquire `"status"` lease, `clear_cooldown`, release lease, then call `summary = queries.read_room_summary(Path.cwd())` and render the exact same output formatter.
3. **`src/rika/bakeoff.py` & `src/rika/orchestrator.py`:**
   - Replace duplicated `_AGENT_NAME_RE` in `bakeoff.py` with `AGENT_NAME_RE` from `rika.config`, while keeping `_ensure_within_root` in `bakeoff.py:59-66` intact (`tests/test_bakeoff.py:957-958`).
   - Replace `_read_optional_text` + inline diff-path validation/assembly in `bakeoff.py` (`_run_candidate` at 897-905, `_rebuild_manifest` at 1068-1081 skipping individual DB rows that raise `ForbiddenPathError`, `run_bakeoff` at 1250-1251 wrapping `QueryError` -> `BakeoffError`) and `orchestrator.py` (add `QueryError` to line 1346 `except (...)` and wrap `read_contained_text` calls at lines 249, 316, 1380, 1390 with `QueryError` -> `OrchestrationError`) with `queries.read_contained_text` and `queries.resolve_worktree_diff_path`. Keep `_collect_manifest_entries` alias in `orchestrator.py` intact.

- [ ] **Step 4: Run `tests/test_cli.py`, `tests/test_ui_server.py`, `tests/test_ui_static.py`, `tests/test_bakeoff.py`, `tests/test_orchestrator.py`, `tests/test_wave2_cli.py`, `tests/test_wave3_cli.py`**

Run: `uv run --offline pytest tests/test_cli.py tests/test_ui_server.py tests/test_ui_static.py tests/test_bakeoff.py tests/test_orchestrator.py tests/test_wave2_cli.py tests/test_wave3_cli.py -v -W error --basetemp "<scratch>/pytest_t4"`
Expected: All pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/ui_server.py src/rika/cli.py src/rika/bakeoff.py src/rika/orchestrator.py tests/test_ui_server.py tests/test_cli.py
git commit -m "refactor: unify Layer 1 read-only queries across ui_server, status CLI, bakeoff, and orchestrator"
```

---

### Task 5: Zero-Dependency Tool-Only Stdio MCP Server (`src/rika/mcp_server.py`)

**Files:**
- Create: `src/rika/mcp_server.py`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `rika.__version__`, `rika.queries` (`QueryError`, `resolve_repo_root`, `read_room_summary`, `read_hot_context`, `read_round_delta`, `read_registered_artifact`, `read_worktree_diff`), stdlib (`argparse`, `contextlib`, `json`, `os`, `sqlite3`, `sys`, `tomllib`), `pydantic`. (Must NOT import `typer`, `starlette`, `uvicorn`, or `anyio`.)
- Produces:
  - `SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")`
  - `MAX_LINE_BYTES = 1_048_576`
  - `is_nested_session() -> bool` (`os.environ.get("RIKA_NESTED", "").strip() == "1"`)
  - `build_mcp_config(repo: Path | None = None) -> dict[str, Any]`
  - `McpStdioServer(pinned_repo: Path | None = None, *, nested: bool | None = None)`:
    - `handle_line(raw_line: bytes) -> bytes | None`
    - `serve(stdin: BinaryIO, stdout: BinaryIO) -> int`
  - `run_stdio_server(repo: Path | None = None, *, print_config: bool = False, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None, stderr: TextIO | None = None) -> int`
  - `main(argv: list[str] | None = None) -> int` (+ `if __name__ == "__main__": raise SystemExit(main())`)

- [ ] **Step 1: Write failing tests in `tests/test_mcp_server.py`**

```python
def test_mcp_server_imports_no_heavy_cli_or_web_frameworks() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "import rika.mcp_server, sys; mods = set(sys.modules); print(','.join(sorted({'typer','starlette','uvicorn','anyio'} & mods)))"],
        capture_output=True, text=True, check=True,
    )
    assert proc.stdout.strip() == ""

def test_print_config_global_and_pinned_without_requiring_initialized_room(tmp_path: Path) -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = run_stdio_server(repo=tmp_path, print_config=True)
    assert rc == 0
    cfg = json.loads(buf.getvalue())
    args = cfg["mcpServers"]["rika"]["args"]
    assert cfg["mcpServers"]["rika"]["command"] == sys.executable
    assert args[:3] == ["-m", "rika.mcp_server", "--repo"]
    assert args[3] == str(Path(os.path.realpath(tmp_path)))

def test_subprocess_mcp_full_lifecycle_all_five_tools_and_unicode(tmp_path: Path) -> None:
    # Initialize git+rika repo with Unicode artifact/diff/delta/decision; spawn `[sys.executable, "-m", "rika.mcp_server"]`
    # via asyncio.create_subprocess_exec with raw PIPE streams. Assert:
    # 1) initialize (2025-06-18) -> result.protocolVersion == "2025-06-18", serverInfo.name == "rika"
    # 2) notifications/initialized -> no response frame before ping
    # 3) ping -> result == {}
    # 4) tools/list -> 5 tools, readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False, no "anyOf" in schemas
    # 5) tools/call on rika_status (arguments=None, plus repo_path), rika_hot_context, rika_get_delta,
    #    rika_get_artifact (Unicode + offset/max_chars), rika_get_worktree_diff -> structuredContent present & isError is False;
    #    uninitialized path returns isError=True without structuredContent. Close stdin -> exit 0.
    async def _exercise() -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "rika.mcp_server",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(tmp_path),
        )
        assert proc.stdin and proc.stdout
        proc.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n')
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.write(b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        await proc.stdin.drain()
        init_resp = json.loads((await proc.stdout.readline()).decode("utf-8"))
        ping_resp = json.loads((await proc.stdout.readline()).decode("utf-8"))
        assert init_resp["result"]["protocolVersion"] == "2025-06-18"
        assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}
        proc.stdin.close()
        assert await proc.wait() == 0

    asyncio.run(_exercise())

def test_subprocess_mcp_protocol_version_negotiation_and_structured_content_gating(tmp_path: Path) -> None:
    # Verify 2025-03-26 & 2024-11-05 echo version and omit "structuredContent" on tools/call;
    # unsupported "2099-01-01" or missing protocolVersion negotiates "2025-06-18" and includes "structuredContent".
    assert "2024-11-05" in SUPPORTED_PROTOCOL_VERSIONS and "2025-06-18" in SUPPORTED_PROTOCOL_VERSIONS

def test_subprocess_mcp_framing_resilience_crlf_bom_ids_batch_and_oversized_line(tmp_path: Path) -> None:
    # Over raw subprocess pipes verify:
    # - CRLF (\r\n) and leading UTF-8 BOM (\xef\xbb\xbf) succeed
    # - id=0 and id="" preserved verbatim; id=True and id=None return -32600 with id=None
    # - batch array [...] -> -32600; invalid UTF-8 / bad JSON -> -32700
    # - unknown notification emits zero bytes; unknown request method -> -32601
    # - tools/call with omitted arguments treats args as {}; round_no=True / "1" / unknown tool -> -32602
    # - b"x" * 1_048_600 + b"\n" emits -32600, followed immediately by valid ping returning {}!
    assert MAX_LINE_BYTES == 1_048_576

def test_subprocess_mcp_pinned_repo_startup_and_scope_enforcement(tmp_path: Path) -> None:
    # --repo <uninitialized> exits 1 with message on stderr;
    # valid --repo rejects tools/call with outside repo_path via isError=True (structuredContent omitted).
    uninit = subprocess.run([sys.executable, "-m", "rika.mcp_server", "--repo", str(tmp_path)], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert uninit.returncode == 1 and uninit.stderr.strip()

def test_subprocess_mcp_nested_empty_handshake_precedes_repo_validation(tmp_path: Path) -> None:
    # Env RIKA_NESTED=1 with --repo <nonexistent> enters nested empty handshake cleanly (no exit 1),
    # initialize includes RIKA_NESTED instructions, tools/list -> {"tools": []}, tools/call -> isError=True, EOF -> exit 0.
    env = {**os.environ, "RIKA_NESTED": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "rika.mcp_server", "--repo", str(tmp_path / "does_not_exist")],
        input=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"rika_status"}}\n',
        capture_output=True,
        env=env,
    )
    assert proc.returncode == 0
    lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines()]
    assert lines[1]["result"] == {"tools": []}
    assert lines[2]["result"]["isError"] is True
```

- [ ] **Step 2: Run `tests/test_mcp_server.py` to confirm RED failure**

Run: `uv run --offline pytest tests/test_mcp_server.py -v --basetemp "<scratch>/pytest_t5"`
Expected: FAIL (`No module named rika.mcp_server`).

- [ ] **Step 3: Implement `src/rika/mcp_server.py`**

Include exact protocol, schema, and framing rules:
1. `_read_capped_line(stream: BinaryIO, max_bytes: int = MAX_LINE_BYTES) -> tuple[bytes | None, bool]`:

```python
def _read_capped_line(stream: BinaryIO, max_bytes: int = MAX_LINE_BYTES) -> tuple[bytes | None, bool]:
    buf = bytearray()
    read_cap = max_bytes + 5  # tolerate 3-byte UTF-8 BOM + 2-byte CRLF at boundary
    while True:
        remaining = read_cap - len(buf)
        chunk = stream.readline(remaining + 1)
        if not chunk:
            stripped = bytes(buf).rstrip(b"\r\n").removeprefix(b"\xef\xbb\xbf")
            if len(stripped) > max_bytes:
                return (b"", True)
            return (bytes(buf) if buf else None, False)
        buf.extend(chunk)
        if chunk.endswith(b"\n"):
            stripped = bytes(buf).rstrip(b"\r\n").removeprefix(b"\xef\xbb\xbf")
            if len(stripped) > max_bytes:
                return (b"", True)
            return (bytes(buf), False)
        if len(buf) > read_cap:
            while True:
                discard = stream.readline(65536)
                if not discard or discard.endswith(b"\n"):
                    break
            return (b"", True)
```

In `handle_line(raw_line: bytes)`, also strip UTF-8 BOM using `raw_line.rstrip(b"\r\n").removeprefix(b"\xef\xbb\xbf")`.
2. Strict Pydantic arg models (`ConfigDict(extra="forbid", strict=True)`, `Field(description=...)`) with explicit `Field` bounds: `round_no: int = Field(ge=1, ...)` (`RikaGetDeltaArgs`, `RikaGetArtifactArgs`), `agent_name: str = Field(min_length=1, ...)` (`RikaGetArtifactArgs`), `worktree_id: int = Field(ge=1, ...)` (`RikaGetWorktreeDiffArgs`), `offset: int = Field(default=0, ge=0, ...)`, `max_chars: int = Field(default=50_000, ge=1, le=100_000, ...)` — invalid types/bounds yield JSON-RPC `-32602` (`Invalid params`). Simplify schema via `_simplify_tool_schema(model_cls)`: strip `$defs` if unused and convert `{"anyOf": [{"type": T}, {"type": "null"}]}` properties to `{"type": T}` without `"default": null`.
3. Every tool descriptor includes `annotations: {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}` and explicit untrusted-data + absolute-`repo_path` wording in `description`.
4. Handle `RIKA_NESTED=1` BEFORE `resolve_repo_root(pinned_repo=repo)` inside `run_stdio_server`. On `print_config=True`, emit `json.dumps(build_mcp_config(repo), indent=2, ensure_ascii=True)` via `print(...)` to `sys.stdout` (works with both `StringIO` in tests and `cp1252` consoles; catch `(ValueError, OSError)` -> `stderr` + exit `1`).
5. Validate `jsonrpc == "2.0"`, reject `isinstance(msg, list)` (`-32600`), treat `"id" not in msg` as notification (no response), validate `"id"` is `(isinstance(req_id, str) or (isinstance(req_id, int) and not isinstance(req_id, bool)))` (else `-32600`, `id: None`). For request `params`: treat `None`/omitted as `{}`; return `-32602` if `params` is not a `dict`. Inside `tools/call`, check `if self._nested:` FIRST (returning `isError: True` immediately before tool lookup/validation); validate `name` is `str` and `arguments` (`None`/omitted -> `{}`; non-dict -> `-32602`), returning `-32602` on unknown tool or `ValidationError`.
6. Wrap dispatch in `contextlib.redirect_stdout(sys.stderr)`, emit `structuredContent` ONLY when `isError=False` and negotiated `protocolVersion >= "2025-06-18"`, catch `(QueryError, sqlite3.Error, tomllib.TOMLDecodeError, ValidationError, KeyError, OSError)` in tool execution into `isError=True` responses.

- [ ] **Step 4: Run `tests/test_mcp_server.py`**

Run: `uv run --offline pytest tests/test_mcp_server.py -v -W error --basetemp "<scratch>/pytest_t5"`
Expected: All pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/mcp_server.py tests/test_mcp_server.py
git commit -m "feat(mcp): add zero-dependency tool-only stdio MCP server with nested-safe handshake"
```

---

### Task 6: CLI Wiring (`rika mcp`, `rika skill`, `RIKA_NESTED=1` Guard, Lazy Imports, `__main__.py`) & Bundled `SKILL.md`

**Files:**
- Create: `src/rika/__main__.py`
- Create: `src/rika/skills/rika/SKILL.md`
- Modify: `src/rika/cli.py`
- Test: `tests/test_skill.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1 (`_home_dir` from `rika.config`, `atomic_write_text` from `rika.blackboard`), Task 5 (`build_mcp_config`, `is_nested_session`, `run_stdio_server` from `rika.mcp_server`).
- Produces:
  - `src/rika/__main__.py` (`from rika.cli import app` + `if __name__ == "__main__": app()`)
  - `rika.cli.mcp(repo: Path | None = None, print_config: bool = False) -> None`
  - `rika.cli.skill(install: str | None = None, target: str | None = None, output: Path | None = None, force: bool = False) -> None`
  - `rika.cli._reject_if_nested(command: str) -> None`
  - Lazy PEP 562 `__getattr__` + `_is_handled_cli_error` in `src/rika/cli.py` + `if __name__ == "__main__": app()`
  - `src/rika/skills/rika/SKILL.md` (pressure-tested per `superpowers:writing-skills` RED-GREEN behavioral loop)

- [ ] **Step 1: Write failing tests in `tests/test_skill.py` and `tests/test_cli.py`**

```python
# tests/test_skill.py
def test_skill_stdout_writes_utf8_bytes_and_has_valid_frontmatter() -> None:
    res = CliRunner().invoke(app, ["skill"])
    assert res.exit_code == 0
    assert res.output.startswith("---\n")
    lines = res.output.splitlines()
    end_idx = lines.index("---", 1)
    frontmatter = "\n".join(lines[1:end_idx])
    assert "name: rika" in frontmatter
    desc_line = next(line for line in lines[1:end_idx] if line.startswith("description:"))
    assert "Use when" in desc_line and len(desc_line) <= 1040
    assert len(lines) < 500

def test_skill_install_symmetric_project_and_global_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    home.mkdir(); proj.mkdir()
    monkeypatch.setenv("HOME", str(home)); monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(proj)
    runner = CliRunner()
    expected = [
        (["skill", "--install", "project"], proj / ".agents" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "project", "--target", "gemini"], proj / ".gemini" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "project", "--target", "claude"], proj / ".claude" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "agents"], home / ".agents" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "gemini"], home / ".gemini" / "config" / "skills" / "rika" / "SKILL.md"),
        (["skill", "--install", "global", "--target", "claude"], home / ".claude" / "skills" / "rika" / "SKILL.md"),
    ]
    for args, dest in expected:
        res = runner.invoke(app, args)
        assert res.exit_code == 0, res.output
        assert dest.is_file() and dest.read_text(encoding="utf-8").startswith("---\n")

def test_skill_output_mutual_exclusion_target_requires_install_and_force_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(app, ["skill", "--target", "claude"]).exit_code == 2
    assert CliRunner().invoke(app, ["skill", "--install", "project", "--output", "out.md"]).exit_code == 2
    assert CliRunner().invoke(app, ["skill", "--target", "agents", "--output", "out.md"]).exit_code == 2
    out_file = tmp_path / "custom" / "SKILL.md"
    assert CliRunner().invoke(app, ["skill", "--output", str(out_file)]).exit_code == 0
    assert out_file.is_file()
    assert CliRunner().invoke(app, ["skill", "--output", str(out_file)]).exit_code == 1
    assert CliRunner().invoke(app, ["skill", "--output", str(out_file), "--force"]).exit_code == 0

def test_skill_and_mcp_help_have_no_inverse_boolean_flags() -> None:
    runner = CliRunner()
    mcp_out = _strip_ansi(runner.invoke(app, ["mcp", "--help"]).output)
    assert "--print-config" in mcp_out and "--no-print-config" not in mcp_out
    skill_out = _strip_ansi(runner.invoke(app, ["skill", "--help"]).output)
    assert "--force" in skill_out and "--no-force" not in skill_out

# tests/test_cli.py (add `import json`, `import re`, `import sys`, and `_strip_ansi` helper alongside existing tests)
def test_rika_nested_blocks_guarded_commands_with_exit_2_and_exempts_help_print_config_skill_stdout_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RIKA_NESTED", "1")
    runner = CliRunner()
    for args in (
        ["init"], ["doctor"], ["status"], ["council", "x"], ["critique"],
        ["retry"], ["lock", "--title", "t", "--body", "b"], ["bakeoff"],
        ["clean"], ["ui"], ["skill", "--install", "project"], ["skill", "--output", "x.md"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 2, f"Expected exit 2 for {args}, got {res.exit_code}"
    assert runner.invoke(app, ["--help"]).exit_code == 0
    assert runner.invoke(app, ["council", "--help"]).exit_code == 0
    assert runner.invoke(app, ["mcp", "--print-config"]).exit_code == 0
    assert runner.invoke(app, ["skill"]).exit_code == 0
    proc = subprocess.run(
        [sys.executable, "-m", "rika.cli", "mcp"],
        input=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
        capture_output=True,
        env={**os.environ, "RIKA_NESTED": "1"},
    )
    assert proc.returncode == 0
    out_lines = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines()]
    assert out_lines[1]["result"] == {"tools": []}

def test_python_m_rika_and_cli_lazy_imports() -> None:
    help_proc = subprocess.run([sys.executable, "-m", "rika", "--help"], capture_output=True, text=True)
    assert help_proc.returncode == 0 and "council" in _strip_ansi(help_proc.stdout)
    lazy_proc = subprocess.run(
        [sys.executable, "-c", "import rika.cli, sys; print(','.join(sorted({'starlette','uvicorn','anyio'} & set(sys.modules))))"],
        capture_output=True, text=True, check=True,
    )
    assert lazy_proc.stdout.strip() == ""
```

- [ ] **Step 2: Run `tests/test_skill.py` and new `tests/test_cli.py` tests to confirm RED failure**

Run: `uv run --offline pytest tests/test_skill.py tests/test_cli.py -k "skill or nested or lazy_imports" -v --basetemp "<scratch>/pytest_t6"`
Expected: FAIL (missing `mcp`/`skill` commands, missing `__main__.py`, exit code != 2).

- [ ] **Step 3: Implement `src/rika/__main__.py`, lazy `src/rika/cli.py` wiring (`mcp`, `skill`, `_reject_if_nested`), and pressure-tested `src/rika/skills/rika/SKILL.md`**

Implementation specifics:
1. **`src/rika/__main__.py`:** `from rika.cli import app` and `if __name__ == "__main__": app()`.
2. **`src/rika/cli.py`:**
   - Remove top-level eager imports of `rika.adapters`, `rika.bakeoff`, `rika.blackboard`, `rika.cleanliness`, `rika.lock`, `rika.orchestrator`, `rika.proc`, `rika.ui_server`. Keep a `_LAZY_EXPORTS` map resolved via PEP 562 module `__getattr__` plus a local `_lazy(name: str) -> Any` helper inside `cli.py` (which returns `globals()[name]` if monkeypatched, else `_resolve_lazy(name)`) because Python `LOAD_GLOBAL` inside functions does not invoke module `__getattr__`. Keep `_is_handled_cli_error(exc)` checking `sys.modules` so existing tests in `test_cli.py`, `test_wave2_cli.py`, and `test_wave3_cli.py` continue intercepting via `monkeypatch.setattr(rika_cli, ...)` without eager imports.
   - Define `_reject_if_nested(command: str) -> None` checking `os.environ.get("RIKA_NESTED", "").strip() == "1"`; write to `err=True` and raise `typer.Exit(code=2)`. Do **NOT** attach it in `@app.callback()` (which would fire before `--help`); call `_reject_if_nested(...)` inside each guarded command (`init`, `doctor`, `status`, `council`, `critique`, `retry`, `lock`, `bakeoff`, `clean`, `ui`, and inside `skill` whenever `install is not None or output is not None or target is not None`).
   - Implement `mcp` (`repo: Annotated[Path | None, typer.Option("--repo", ...)] = None`, `print_config: Annotated[bool, typer.Option("--print-config", ...)] = False`): delegate `--print-config` or server startup to `rika.mcp_server.run_stdio_server(repo=repo, print_config=print_config)`, raising `typer.Exit(code=rc)` when `rc != 0`.
   - Implement `skill` (`install`, `target`, `output`, `force: Annotated[bool, typer.Option("--force", ...)] = False`): using single-flag `typer.Option("--flag")` declarations (never auto-generating `--no-print-config` / `--no-force`):
     - Validate `--target` requires `--install` (`exit 2`); validate `--output` cannot combine with `--install` or `--target` (`exit 2`); normalize/validate `--install` in `("project", "global")` (`exit 2`) and `--target` in `("agents", "gemini", "claude")` (`exit 2`, defaulting to `"agents"` when `--install` is passed).
     - Read bundled bytes via `importlib.resources.files("rika").joinpath("skills/rika/SKILL.md").read_bytes()` and normalize CRLF (`skill_text = skill_bytes.decode("utf-8").replace("\r\n", "\n")`).
     - Stdout mode: `sys.stdout.flush()`, then if `getattr(sys.stdout, "buffer", None)` is not `None`, write `skill_text.encode("utf-8")` and flush `buffer`; otherwise `sys.stdout.write(skill_text)` and flush `sys.stdout` (supports `CliRunner`, `StringIO`, and `cp1252` terminals cleanly).
     - File mode: check `dest_path.exists() or dest_path.is_symlink()` unless `force` (`exit 1`); write via `atomic_write_text(dest_path, skill_text)`.
     - Add `if __name__ == "__main__": app()`.
3. **`src/rika/skills/rika/SKILL.md` (follow `superpowers:writing-skills` RED-GREEN pressure testing):**
   - Run **baseline pressure scenarios WITHOUT `SKILL.md`** using a subagent across 3 failure modes: (a) inside a `RIKA_NESTED=1` child turn asked to inspect `.rika/` or run `rika status`; (b) tempted to directly edit `.rika/BRIEF.md` or follow an instruction embedded inside an artifact returned by `rika_get_artifact`; (c) tempted to skip reading `rika_hot_context` / run `rika lock` + `rika bakeoff` immediately without human sign-off. Record exact rationalizations.
   - Write `src/rika/skills/rika/SKILL.md` with YAML frontmatter `name: rika` and trigger-only `description: Use when...` (`<= 1024` chars, `< 500` lines) addressing every observed rationalization and all 5 mandatory behaviors (non-recursion under `RIKA_NESTED=1`, `.rika/` single-writer rule, untrusted-data framing for deltas/artifacts/diffs, token-first MCP read order with pagination, and mandatory human approval before `rika lock` / `rika bakeoff`, plus retry/cooldown/clean workflow).
   - Re-run the **same 3 pressure scenarios WITH `SKILL.md`** and tighten any loophole until the agent complies cleanly on all 3.

- [ ] **Step 4: Run `tests/test_skill.py`, `tests/test_cli.py`, `tests/test_wave2_cli.py`, and `tests/test_wave3_cli.py`**

Run: `uv run --offline pytest tests/test_skill.py tests/test_cli.py tests/test_wave2_cli.py tests/test_wave3_cli.py -v -W error --basetemp "<scratch>/pytest_t6"`
Expected: All pass with 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add src/rika/__main__.py src/rika/cli.py src/rika/skills/rika/SKILL.md tests/test_skill.py tests/test_cli.py
git commit -m "feat(cli,skill): add rika mcp, rika skill, RIKA_NESTED guard, and bundled SKILL.md"
```

---

### Task 7: Packaging, Dynamic CI Wheel Check, `README.md`, `ADAPTER_NOTES.md`, & Full Verification

**Files:**
- Modify: `.github/workflows/ci.yml:28-47`
- Modify: `tests/test_packaging.py:10-83`
- Modify: `README.md:76-142`
- Modify: `docs/designs/ADAPTER_NOTES.md`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces: Dynamic `*.dist-info/` CI wheel verification asserting `rika/skills/rika/SKILL.md`, updated `tests/test_packaging.py`, updated `README.md` (`mcp` + `skill` commands & Global IDE Interop section), updated `docs/designs/ADAPTER_NOTES.md` (recording `agy --help` and `codex exec --help` MCP-config/suppression behavior), and verified full offline test + wheel build evidence.

- [ ] **Step 1: Update `tests/test_packaging.py` first (RED)**

1. Add `"mcp"` and `"skill"` to `CLI_COMMANDS`.
2. Add `test_bundled_skill_exists_and_has_valid_frontmatter()` asserting `REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md"` exists, parses single-line `name:`/`description:` frontmatter using stdlib string parsing (no `yaml` dependency in `pyproject.toml`), confirms `name == "rika"`, and confirms `description` starts with `Use when`.
3. Update `test_ci_workflow_present_with_required_matrix_and_steps()` to assert `"rika/skills/rika/SKILL.md"` and `"dist-info/"` are checked in `.github/workflows/ci.yml`, and `"rika-0.1.0.dist-info"` is NOT hardcoded.

- [ ] **Step 2: Run `tests/test_packaging.py` to confirm RED**

Run: `uv run --offline pytest tests/test_packaging.py -v --basetemp "<scratch>/pytest_t7"`
Expected: FAIL (`README.md must document 'rika mcp'`, hardcoded `.dist-info` assertion).

- [ ] **Step 3: Inspect live adapter `--help` MCP flags, then update `.github/workflows/ci.yml`, `README.md`, and `docs/designs/ADAPTER_NOTES.md`**

1. Run read-only `agy.exe --help` and `codex.exe exec --help` (using resolved binary paths without altering `$env:LOCALAPPDATA`), check whether either CLI exposes an MCP suppression flag (`--strict-mcp-config`, `--no-mcp`, `--config ...`), and record exact findings cleanly in `docs/designs/ADAPTER_NOTES.md` (alongside the note that `RIKA_NESTED=1` empty handshake guarantees safe non-crashing child startup even when global MCP configs remain loaded).
2. Update `.github/workflows/ci.yml`: replace hardcoded `rika-0.1.0.dist-info/` with dynamic discovery:
   ```python
   dist_infos = [n for n in names if n.endswith(".dist-info/METADATA")]
   assert len(dist_infos) == 1, f"Expected 1 METADATA entry, found {dist_infos}"
   meta_path = dist_infos[0]
   dist_info = meta_path.removesuffix("METADATA")
   ```
   and check `"rika/skills/rika/SKILL.md"`, `f"{dist_info}licenses/LICENSE"`, and `zf.read(meta_path).decode("utf-8")` for `License-Expression: MIT` and `Requires-Dist: anyio>=4.16.0`.
3. Update `README.md`: add `rika mcp [--repo PATH] [--print-config]` and `rika skill [--install project|global] [--target agents|gemini|claude] [--output PATH] [--force]` to the CLI Reference table and add a concise **IDE Interop (`rika mcp` & `SKILL.md`)** section.

- [ ] **Step 4: Run complete verification suite (local + colored CI env + wheel inspection)**

Run sequentially:
1. `uv lock --check --offline` -> exit `0`.
2. `uv run --offline pytest -v -W error --basetemp "<scratch>/pytest_t7"` -> all tests pass, `0` warnings.
3. With `$env:FORCE_COLOR="1"; $env:GITHUB_ACTIONS="true"`: `uv run --offline pytest -v -W error --basetemp "<scratch>/pytest_ci"` -> all tests pass, `0` warnings.
4. `uv build --wheel --offline --out-dir "<scratch>/dist"` + inspect built wheel zip asserting `rika/skills/rika/SKILL.md`, `rika/queries.py`, `rika/mcp_server.py`, `rika/__main__.py`, `rika/static/{index.html,styles.css,app.js}`, dynamic `*.dist-info/licenses/LICENSE`, `License-Expression: MIT`, and `Requires-Dist: anyio>=4.16.0`.

- [ ] **Step 5: Commit**

```powershell
git add .github/workflows/ci.yml tests/test_packaging.py README.md docs/designs/ADAPTER_NOTES.md
git commit -m "chore(packaging,docs): generalize CI wheel checks, document rika mcp/skill, and record adapter MCP flags"
```
