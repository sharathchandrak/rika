# Wave 3 Parallel Bake-Off & Authenticated Loopback Web UI (`bakeoff`, `clean`, `ui`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Rika's Wave 3 out-of-tree parallel `git worktree` bake-off engine (`bakeoff.py`), safe cleanup (`clean`), authenticated `127.0.0.1` Starlette + SSE discussion room (`ui_server.py` + vanilla `src/rika/static/`), and `rika bakeoff|clean|ui` CLI commands under strict Red-Green TDD.

**Architecture:** `rika bakeoff` verifies `LOCKED`/`BAKEOFF` phase, non-unborn `HEAD`, and clean working tree (unless `--allow-dirty`), allocates out-of-tree `git worktree` checkouts under `get_worktree_root()`, runs `bootstrap_cmd`, executes `WORKTREE_WRITE` turns concurrently with `RIKA_AGENT_SLOT`/`RIKA_PORT_OFFSET`, computes redacted untracked-inclusive diffs via an uncreated temporary `GIT_INDEX_FILE` path, and runs fail-fast `lint_cmd` -> `test_cmd` checks. `rika ui` pre-binds `127.0.0.1` via `uvicorn.Config.bind_socket()` (resolving ephemeral `port = 0` *before* constructing `create_ui_app`), authenticates via single-use `/auth?token=...` -> `HttpOnly; SameSite=Strict` cookie (or `Authorization: Bearer`), enforces `Host`, `Origin`/`Sec-Fetch-Site`, strict CSP, `realpath`+`is_relative_to` bounds via pure ASGI middleware, and `textContent`-only vanilla DOM rendering over SSE.

**Tech Stack:** Python 3.14.3 (`uv`), `typer>=0.29.3`, `pydantic>=2.14.4`, `psutil>=7.2.2`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `httpx>=0.29.0` (dev/test client; verified via `context7` and `ADAPTER_NOTES.md` `--only-binary :all:` wheel check), `pytest>=9.2.0`, vanilla HTML/CSS/JS + SSE.

**Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1) and [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).

## Global Constraints

- **Out-of-Tree Worktree Isolation & Honest Security Boundary:** `git worktree` prevents concurrent working-tree file collisions only (not an OS sandbox). Place worktrees out-of-tree at `<worktree_root>/<repo_hash>/<run_id>/<agent>` (default `<LOCALAPPDATA|XDG_CACHE_HOME>/rika/worktrees/<repo_hash>`), reject any `worktree_root` inside `repo_root` or `.rika/`, pair with vendor `WORKTREE_WRITE` sandbox flags, inject `RIKA_AGENT_SLOT` (`0..N-1`) and `RIKA_PORT_OFFSET` (`slot * 100`) into `bootstrap_cmd`, `adapter.run_turn`, `lint_cmd`, and `test_cmd`, and never reuse `READ_ONLY` `agent_sessions`.
- **Orchestrator-Owned Checks, Temp Index Diffs & Redaction:** Only Rika runs `bootstrap_cmd`, `lint_cmd`, and `test_cmd` via explicit argv arrays (`run_subprocess(..., stdin_text="")`, never `shell=True`, tracked in `active_processes`, bounded by `command_timeout_sec`), serialized by default (`test_parallel = false`). Capture diffs against `base_commit` using an uncreated path inside `tempfile.TemporaryDirectory` as `GIT_INDEX_FILE` (`git read-tree <base_commit>` + `git add -N .` + `git -c core.quotepath=false diff <base_commit>`) so untracked files and agent-created commits are captured, and redact all diffs, `check_summary`, and `bakeoff_<run_id>_<agent>.ndjson` stream logs via `redact_secrets`.
- **Loopback-Only Binding & Pre-Bind Ephemeral Port Discovery:** Reject any `ui.host != "127.0.0.1"` (`UiConfig`). Bind `127.0.0.1:<port>` via `probe_cfg.bind_socket()` (converting `(OSError, SystemExit)` to `UiServerError`) and read `bound_port = sock.getsockname()[1]` *before* calling `create_ui_app(repo_root, bound_port=bound_port)` and printing the one-time login URL; hand `[sock]` to a `uvicorn.Server` subclass whose `startup()` calls `await super().startup(sockets=sockets)` then fires `on_ready(handle)` once listening.
- **Pure ASGI Security Middleware (Host, Auth, CSRF/CSWSH, CSP, Path Traversal):** Enforce on every HTTP response (`/` static, `/auth`, `/api/*`, `404`/`405`) via pure ASGI middleware (never `BaseHTTPMiddleware`, which breaks SSE streaming): `Host == 127.0.0.1:<bound_port>`, `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`. `/auth?token=<launch_token>` validates a single-use constant-time token, sets an `HttpOnly; SameSite=Strict; Path=/` session cookie, and redirects (`303`) to `/` with `Cache-Control: no-store`. All other routes require `Authorization: Bearer <token>` (if `Authorization` header is present, reject invalid/non-Bearer with `401` without falling back to cookie) or the valid session cookie. Cookie-authenticated `POST` mutations require `Origin == http://127.0.0.1:<bound_port>` AND `Sec-Fetch-Site == same-origin`; cookie-authenticated SSE `GET /api/stream` requires `Sec-Fetch-Site == same-origin` (and matching `Origin` if present). Non-browser `Authorization: Bearer` requests are exempt from `Origin`/`Sec-Fetch-Site`. Validate artifact/diff/static paths via `realpath` + `Path.is_relative_to`.
- **Zero-Build Vanilla Frontend & `textContent`-Only DOM Rendering:** Serve static files from `src/rika/static/` (packaged inside the Python wheel via `packages = ["src/rika"]`) with zero inline `<script>`/`<style>`, zero `style=` attributes (`setAttribute("style", ...)`), zero `eval`/`Function`, and zero Node/Vite toolchain. Render all dynamic content (artifacts, diffs, decisions, SSE events) exclusively via `textContent` / DOM text nodes (`innerHTML`/`outerHTML`/`insertAdjacentHTML` are strictly forbidden).

## Review Focus

1. **Cross-Origin / DNS-Rebinding / CSWSH / Auth-Precedence Attacks (`ui_server.py`):** Requests with forged `Host: evil.local`, invalid `Authorization` header paired with a valid session cookie (`401`, no cookie fallback), missing/mismatched `Origin` on cookie `POST` (`403`), `Sec-Fetch-Site: cross-site` on `/api/stream` SSE (`403`), or replay of a consumed `/auth?token=...` (`401`) must all be rejected while valid `Authorization: Bearer` API clients succeed (tested in Task 3).
2. **Path Traversal & Unregistered Artifact/Worktree Access (`ui_server.py`):** Requests like `/api/artifacts/1/../../config.toml` or `/api/worktrees/999/diff` or static symlink escapes must be rejected with `400`/`403`/`404` without reading outside `.rika/artifacts/` or registered worktrees (tested in Task 3).
3. **Untracked Files, Accidental Agent Commits & Secret Redaction in Bake-Off Diffs (`bakeoff.py`):** Even if an authoring agent creates untracked files or runs `git commit` inside its worktree, the uncreated-path temporary `GIT_INDEX_FILE` diff against `base_commit` must capture all changes and redact secrets before writing `.rika/artifacts/bakeoff_<run_id>_<agent>.diff` and `check_summary` (tested in Task 2).
4. **Empty `lint_cmd`/`test_cmd`, Missing Check Executable & `bootstrap_cmd` Failure Short-Circuit (`bakeoff.py`):** A failing, timed-out, or missing (`OSError`) `bootstrap_cmd` must mark `worktrees.status = 'ERROR'` and skip spawning that agent; an `OK` agent turn with `lint_cmd = []` and `test_cmd = []` must record `check_exit_code = 0` and `status = 'PASSED'`; and a failing `lint_cmd` must fail-fast without running `test_cmd` (tested in Task 2).
5. **Custom `worktree_root` Inside Repo & Safe `rika clean` (`blackboard.py` + `bakeoff.py`):** Configuring `bakeoff.worktree_root` inside `repo_root` or `.rika/` must fail fast with `ValueError`/`BakeoffError` before mutating room state; `rika clean` must remove worktree directories + `rika/*` branches safely (marking rows `CLEANED`, preserving `MANIFEST.md` round artifacts without `CLEANED` diffs) and run `git worktree prune` (tested in Task 1 & Task 2).

---

### Task 1: Dependencies, Worktree/Event DB Helpers, Root/Manifest Helpers & Bake-Off Prompt (`pyproject.toml`, `db.py`, `blackboard.py`, `prompts.py`, `cleanliness.py`, `orchestrator.py`)

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/rika/db.py`
- Modify: `src/rika/blackboard.py`
- Modify: `src/rika/prompts.py`
- Modify: `src/rika/cleanliness.py` (export `non_rika_status_lines` so `bakeoff.py` reuses porcelain filtering instead of duplicating)
- Modify: `src/rika/orchestrator.py` (reuse `collect_round_manifest_entries` from `blackboard.py`)
- Test: `tests/test_db.py`, `tests/test_blackboard.py`, `tests/test_prompts.py`

**Interfaces:**
- Consumes from Wave 1/2: `Database` (`_write_tx`, `connect`, `assert_lease_held`, `ALLOWED_PHASE_TRANSITIONS`, `PhaseTransitionError`, `_insert_event`, `_utc_now`, `_format_utc`), `compute_repo_hash`, `redact_secrets`, `render_manifest_md`.
- Produces on `src/rika/db.py`:
  - `Database.create_worktree(run_id: str, agent_name: str, branch_name: str, path: str, base_commit: str, lease_token: str, room_id: str = "default") -> int`
  - `Database.get_worktree(worktree_id: int, room_id: str = "default") -> dict[str, Any] | None`
  - `Database.update_worktree_result(worktree_id: int, status: Literal["ACTIVE", "PASSED", "FAILED", "ERROR", "CLEANED"], check_exit_code: int | None, check_summary: str | None, lease_token: str, room_id: str = "default") -> None` (raises `LookupError` if missing; applies `redact_secrets` to `check_summary` when non-`None`)
  - `Database.mark_worktree_cleaned(worktree_id: int, lease_token: str, room_id: str = "default") -> None` (raises `LookupError` if missing)
  - `Database.list_events(limit: int = 200, room_id: str = "default") -> list[dict[str, Any]]` (ordered by `seq ASC`, returning latest `limit` rows)
  - `Database.list_rounds(room_id: str = "default") -> list[dict[str, Any]]` (ordered by `round_no ASC`)
  - `Database.set_room_state(phase: str | None = None, status: Literal["IDLE", "RUNNING", "ERROR"] | None = None, *, lease_token: str, room_id: str = "default") -> None` (validates `phase` via `ALLOWED_PHASE_TRANSITIONS` / `PhaseTransitionError` and `status in ("IDLE", "RUNNING", "ERROR")`)
- Produces on `src/rika/blackboard.py`:
  - `get_worktree_root(repo_root: Path, configured_root: str = "") -> Path`
  - `collect_round_manifest_entries(rika_dir: Path, *, max_round: int) -> list[str]`
  - `build_manifest_entries(rika_dir: Path, *, max_round: int, active_diff_paths: list[str] | None = None) -> list[str]` (round artifacts oldest-first followed by active bake-off diff paths, so `render_manifest_md` drops oldest round entries before active bake-off diffs)
- Produces on `src/rika/cleanliness.py`:
  - `non_rika_status_lines(lines: list[str]) -> list[str]` (keeping `_non_rika_status_lines = non_rika_status_lines` alias)
- Produces on `src/rika/orchestrator.py`:
  - Keep `_collect_manifest_entries = collect_round_manifest_entries` alias after switching to `blackboard.collect_round_manifest_entries`.
- Produces on `src/rika/prompts.py`:
  - `build_bakeoff_prompt(*, brief_md: str, decisions_md: str, spec_addendum: str | None = None) -> str`

- [ ] **Step 1: Write failing tests in `tests/test_db.py`, `tests/test_blackboard.py`, and `tests/test_prompts.py`**

```python
# tests/test_db.py
def test_worktree_crud_events_list_and_room_state(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema(); db.ensure_default_room()
    tok = db.acquire_lease("bakeoff", os.getpid(), None)
    with pytest.raises(PhaseTransitionError):
        db.set_room_state(phase="BAKEOFF", lease_token=tok)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db.lock_decision("Use SQLite", "WAL mode", None, tok)
    db.set_room_state(phase="BAKEOFF", status="RUNNING", lease_token=tok)
    wt_id = db.create_worktree("20261213T000000Z-abc123", "agy", "rika/run/agy", str(tmp_path / "wt"), "deadbeef", tok)
    db.update_worktree_result(wt_id, "FAILED", 1, "Authorization: Bearer sk-secret-1234", tok)
    row = db.get_worktree(wt_id)
    assert row is not None and row["status"] == "FAILED" and "sk-secret-1234" not in (row["check_summary"] or "")
    db.mark_worktree_cleaned(wt_id, tok)
    assert db.get_worktree(wt_id)["status"] == "CLEANED" and db.get_worktree(wt_id)["cleaned_at"] is not None
    with pytest.raises(LookupError):
        db.mark_worktree_cleaned(999, tok)
    events = db.list_events(limit=10)
    assert any(e["type"] == "DECISION_LOCKED" for e in events)
    assert len(db.list_rounds()) == 1

# tests/test_blackboard.py
def test_get_worktree_root_and_manifest_entries(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"; repo.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("LOCALAPPDATA", str(cache)); monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    wt_root = get_worktree_root(repo, "   ")
    assert wt_root.is_dir() and not wt_root.is_relative_to(repo)
    with pytest.raises(ValueError, match="outside"):
        get_worktree_root(repo, str(repo / ".worktrees"))
    rika_dir = repo / ".rika"; (rika_dir / "artifacts").mkdir(parents=True)
    (rika_dir / "artifacts" / "r1_agy.md").write_text("ok", encoding="utf-8")
    assert build_manifest_entries(rika_dir, max_round=1, active_diff_paths=[".rika/artifacts/bakeoff_1_agy.diff"]) == [
        ".rika/artifacts/r1_agy.md", ".rika/artifacts/bakeoff_1_agy.diff"
    ]

# tests/test_prompts.py
def test_build_bakeoff_prompt_includes_decisions_spec_and_no_commit_rule():
    prompt = build_bakeoff_prompt(brief_md="BRIEF_X", decisions_md="DECISION_Y", spec_addendum="ADDENDUM_Z")
    assert prompt.index("BRIEF_X") < prompt.index("DECISION_Y") < prompt.index("ADDENDUM_Z")
    assert "git commit" in prompt and ".rika/" in prompt
    no_addendum = build_bakeoff_prompt(brief_md="", decisions_md="", spec_addendum="   ")
    assert "Spec Addendum" not in no_addendum and "(empty)" in no_addendum
```

- [ ] **Step 2: Run tests to verify failure**
Run: `uv run pytest tests/test_db.py tests/test_blackboard.py tests/test_prompts.py -k "worktree_crud or get_worktree_root or build_bakeoff_prompt" -v --basetemp="<writable_basetemp>"`
Expected: FAIL (`AttributeError` / `ImportError`).

- [ ] **Step 3: Implement Task 1 changes**
  - In `pyproject.toml`: add `"starlette>=1.10.0"`, `"uvicorn>=0.56.0"` to `dependencies` and `"httpx>=0.29.0"` to `[dependency-groups].dev`; keep `packages = ["src/rika"]` (no premature `force-include` before `src/rika/static/` exists).
  - In `src/rika/db.py`: implement `create_worktree`, `get_worktree`, `update_worktree_result` (lazy `redact_secrets`, raising `LookupError` if `rowcount == 0`), `mark_worktree_cleaned` (raising `LookupError` if `rowcount == 0`), `list_events`, `list_rounds`, and `set_room_state` (validating `ALLOWED_PHASE_TRANSITIONS` when `phase` changes and `status in ("IDLE", "RUNNING", "ERROR")`).
  - In `src/rika/blackboard.py`: implement `get_worktree_root(repo_root, configured_root="")` (stripping `configured_root`, resolving relative to `repo_root`, checking `is_relative_to(real_repo)` for both custom and default roots, creating dir, returning `<base>/<repo_hash>`), `collect_round_manifest_entries`, and `build_manifest_entries`. Update `orchestrator.py` to import `collect_round_manifest_entries` and keep `_collect_manifest_entries = collect_round_manifest_entries`.
  - In `src/rika/cleanliness.py`: expose `non_rika_status_lines(lines: list[str]) -> list[str]` and retain `_non_rika_status_lines = non_rika_status_lines`.
  - In `src/rika/prompts.py`: implement `build_bakeoff_prompt` (forbidding `git commit`, branch switches, and `.rika/` edits; normalizing empty `brief_md`/`decisions_md` and ignoring `None`/whitespace `spec_addendum`).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_db.py tests/test_blackboard.py tests/test_prompts.py tests/test_orchestrator.py -v -W error --basetemp="<writable_basetemp>"`
Expected: PASS (0 warnings).

- [ ] **Step 5: Commit**
```bash
git add pyproject.toml src/rika/db.py src/rika/blackboard.py src/rika/prompts.py src/rika/cleanliness.py src/rika/orchestrator.py tests/test_db.py tests/test_blackboard.py tests/test_prompts.py
git commit -m "feat(wave3): add dependencies, DB worktree/event helpers, root/manifest helpers, and bakeoff prompt"
```

---

### Task 2: Parallel Out-of-Tree Bake-Off Runner & Cleanup (`bakeoff.py`)

**Files:**
- Create: `src/rika/bakeoff.py`
- Test: `tests/test_bakeoff.py`

**Interfaces:**
- Consumes: `rika.config`, `rika.db`, `rika.blackboard` (`atomic_write_text`, `build_manifest_entries`, `get_staging_root`, `get_worktree_root`, `redact_secrets`, `render_manifest_md`), `rika.cleanliness` (`non_rika_status_lines`), `rika.proc` (`run_subprocess`, `reap_process_tree`, `get_process_create_time`), `rika.adapters` (`StreamEvent`, `get_adapter`), `rika.prompts` (`build_bakeoff_prompt`).
- Produces:
  - `BakeoffError(RuntimeError)` (with `.exit_code: int = 1`)
  - `BakeoffCandidateResult` (`agent_name: str`, `worktree_id: int`, `branch_name: str`, `worktree_path: Path`, `status: str`, `check_exit_code: int | None`, `diff_path: Path | None`, `check_summary: str`)
  - `BakeoffRunSummary` (`run_id: str`, `base_commit: str`, `results: list[BakeoffCandidateResult]`, `warnings: list[str]`)
  - `CleanSummary` (`removed_worktrees: int`, `removed_branches: int`, `pruned_logs: int`, `warnings: list[str]`)
  - `run_bakeoff(repo_root: Path, spec: str | None = None, *, allow_dirty: bool = False, on_event: Callable[[StreamEvent], None] | None = None) -> BakeoffRunSummary`
  - `run_clean(repo_root: Path, *, clean_all: bool = False) -> CleanSummary`

- [ ] **Step 1: Write failing bake-off and cleanup tests in `tests/test_bakeoff.py`**

```python
def test_bakeoff_runs_concurrent_worktrees_captures_untracked_and_committed_diffs_and_redacts_secrets(tmp_path: Path, monkeypatch):
    # Monkeypatch LOCALAPPDATA / XDG_CACHE_HOME under tmp_path; real git repo in LOCKED phase;
    # 2 enabled fake agents:
    # - agent 1 writes tracked edit, untracked file containing "sk-live-secret1234", and runs `git commit` inside worktree;
    # - agent 2 writes tracked edit without committing;
    # Verify RIKA_AGENT_SLOT / RIKA_PORT_OFFSET injected into bootstrap_cmd, agent turn, lint_cmd, and test_cmd;
    # Verify uncreated GIT_INDEX_FILE diff captures untracked & committed edits with secrets redacted;
    # Verify worktrees.status == PASSED and MANIFEST.md includes round + bakeoff diff paths within manifest_max_chars.
    ...

def test_bakeoff_bootstrap_failure_empty_checks_lint_fail_fast_cooldown_and_clean(tmp_path: Path, monkeypatch):
    # 1) Failing or missing (OSError) bootstrap_cmd marks worktree ERROR and skips spawning that agent;
    # 2) Failing lint_cmd skips test_cmd (fail-fast) and marks worktree FAILED;
    # 3) Empty lint_cmd=[] & test_cmd=[] with OK agent turn marks worktree PASSED (check_exit_code=0);
    # 4) Dirty repo rejected without --allow-dirty, allowed with warning ONLY when dirty entries exist;
    # 5) Cooled-down agent logs COOLDOWN_SKIPPED and records ERROR worktree row without touching git worktrees;
    # 6) run_clean removes worktrees + rika/* branches, marks DB rows CLEANED, rebuilds MANIFEST.md without CLEANED diffs,
    #    and with clean_all=True prunes streams/*.ndjson and bakeoff_* staging dirs.
    ...
```

- [ ] **Step 2: Run tests to verify failure**
Run: `uv run pytest tests/test_bakeoff.py -v --basetemp="<writable_basetemp>"`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.bakeoff'`).

- [ ] **Step 3: Implement `src/rika/bakeoff.py`**
  - Verify `.rika/state.sqlite` exists, run `db.reconcile_startup_recovery(reap_process_tree)`, acquire SQLite room lease (`ttl_sec=60`, wrapping `LeaseError` in `BakeoffError(...) from exc`; 15s background `heartbeat_task` watched in `FIRST_COMPLETED` across **both** concurrent `bootstrap -> turn -> diff` AND verification checks).
  - **Pre-mutation validation (before setting `rooms.phase = 'BAKEOFF'` / `status = 'RUNNING'`):** Load config (wrapping `OSError`/`ValueError`/`KeyError`/`TOMLDecodeError` into `BakeoffError`), validate `room["phase"] in ("LOCKED", "BAKEOFF")`, verify `enabled_agents` non-empty, resolve `wt_base = get_worktree_root(repo_root, cfg.bakeoff.worktree_root)` (wrapping `ValueError`), verify git repo with valid `HEAD` (`git -C <repo_root> rev-parse --verify HEAD`, normalized `toplevel == repo_root`), and check working tree cleanliness (`git -C <repo_root> -c core.quotepath=false status --porcelain -uall` filtered via `non_rika_status_lines`) — raising `BakeoffError` if dirty and `not allow_dirty`, or adding warning only when dirty lines exist and `allow_dirty`.
  - Check pre-flight cooldowns (`db.get_agent_health(name, now_utc=now)["cooldown_until"] is not None`): if **all** enabled agents are cooled down, log `COOLDOWN_SKIPPED` and raise `BakeoffError` before changing `rooms.phase`/`status`. Otherwise assign `run_id = f"{utc_stamp}-{secrets.token_hex(3)}"` and transition `rooms.phase = 'BAKEOFF'`, `rooms.status = 'RUNNING'`. For any cooled-down subset agent, log `COOLDOWN_SKIPPED` and insert a `worktrees` row with `branch_name=""`, `path=""`, `status="ERROR"`, `check_summary="COOLDOWN_SKIPPED"`.
  - In `try/finally:` (always restoring `rooms.status = 'IDLE'` on failure if lease held, cancelling/awaiting `heartbeat_task`, releasing lease):
    1. Create worktrees for ready candidates (`slot = 0..N-1`) via `git -C <repo_root> worktree add -b rika/<run_id>/<agent> <wt_path> <base_commit>` (rolling back created worktrees on failure) and record `worktrees` rows (`status='ACTIVE'`).
    2. Build `slot_env = {**os.environ, "RIKA_AGENT_SLOT": str(slot), "RIKA_PORT_OFFSET": str(slot * 100)}`. Run `bootstrap_cmd` (if non-empty) via `run_subprocess(..., stdin_text="", cwd=wt_path, timeout_sec=float(cfg.bakeoff.command_timeout_sec), env=slot_env, on_spawn=...)` inside `try/except OSError` + `finally: unregister_process`. If `bootstrap_cmd` fails, times out, or raises `OSError`, update worktree `status='ERROR'`, log `BAKEOFF_CHECK`, and skip spawning that agent.
    3. Run `adapter.run_turn(..., cwd=wt_path, staging_dir=staging_root / f"bakeoff_{run_id}", stream_log_path=staging_root / "streams" / f"bakeoff_{run_id}_{agent}.ndjson", mode="WORKTREE_WRITE", session_id=None, timeout_sec=cfg.room.round_timeout_sec, env=slot_env, on_event=on_event, on_spawn=...)` inside `try/except Exception` (excluding `asyncio.CancelledError`) + `finally: unregister_process` (never touching `agent_sessions`). Update `agent_health` (`READY` on `OK`; `RATE_LIMITED`/`ERROR` on failure) and log turn outcome. On non-`OK` or raised exception, update worktree `status='ERROR'`.
    4. On `OK` turn, compute redacted diff using an **uncreated** path `index_file = Path(tmp_dir) / "index"` inside `tempfile.TemporaryDirectory`: run `git -C <wt_path> read-tree <base_commit>`, `git -C <wt_path> add -N .`, and `git -C <wt_path> -c core.quotepath=false diff <base_commit>` (with `GIT_INDEX_FILE=str(index_file)`, `stdin=subprocess.DEVNULL`, `encoding="utf-8"`, `errors="replace"`). If any `git` diff step raises `OSError` or exits non-zero, mark the worktree `ERROR` (`diff_path=None`), log `BAKEOFF_CHECK`, and skip verification checks. Otherwise redact with `redact_secrets` and atomically publish `.rika/artifacts/bakeoff_<run_id>_<agent>.diff`.
    5. Run verification (`lint_cmd` -> `test_cmd` fail-fast, each via `run_subprocess(..., stdin_text="", env=slot_env)` wrapped in `try/except OSError`, bounded by `command_timeout_sec`, tracked in `active_processes`, serialized via `asyncio.Lock` when `not cfg.bakeoff.test_parallel` else concurrent). Log `BAKEOFF_CHECK`, update worktree (`PASSED` if exit code `0`, else `FAILED`), rebuild `MANIFEST.md` via `build_manifest_entries(..., max_round=room["current_round"], active_diff_paths=...)` from all non-`CLEANED` worktree `.diff` files on disk + `render_manifest_md`, and set `rooms.status = 'IDLE'`.
  - Implement `run_clean(repo_root, clean_all=False)`: under room lease (`startup_recovery`, wrapping `LeaseError` in `BakeoffError(...) from exc`), remove every non-`CLEANED` worktree with non-empty `path` via `git worktree remove --force` (plus `shutil.rmtree(..., ignore_errors=True)` fallback if directory remains), run `git worktree prune`, collect `rika/*` branches from DB + `git branch --list "rika/*"` (skipping currently checked-out branch with warning, deleting with `git branch -D` and counting only actual deletions), mark all non-`CLEANED` DB `worktrees` rows `CLEANED`, rebuild `MANIFEST.md` with no `CLEANED` diffs, and if `clean_all=True`, remove all `*.ndjson` under `get_staging_root(repo_root) / "streams"` and all `bakeoff_*` subdirectories under `get_staging_root(repo_root)` (counting removed files/dirs in `pruned_logs`).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_bakeoff.py -v -W error --basetemp="<writable_basetemp>"`
Expected: PASS (0 warnings).

- [ ] **Step 5: Commit**
```bash
git add src/rika/bakeoff.py tests/test_bakeoff.py
git commit -m "feat(bakeoff): add out-of-tree parallel git worktree runner and clean command"
```

---

### Task 3: Authenticated `127.0.0.1` Starlette + SSE Server (`ui_server.py`)

**Files:**
- Create: `src/rika/ui_server.py`
- Test: `tests/test_ui_server.py`

**Interfaces:**
- Consumes: `starlette.applications.Starlette`, `starlette.routing.Route`, `starlette.routing.Mount`, `starlette.staticfiles.StaticFiles`, `starlette.responses` (`JSONResponse`, `PlainTextResponse`, `RedirectResponse`, `StreamingResponse`, `FileResponse`), `uvicorn.Config`, `uvicorn.Server`, `anyio`, `rika.config`, `rika.db`, `rika.blackboard`, `rika.orchestrator`, `rika.lock`, `rika.bakeoff`, `rika.proc`.
- Produces:
  - `UiServerError(RuntimeError)`
  - `UiServerHandle` (`host: str`, `port: int`, `launch_token: str`, `bearer_token: str`, `login_url: str`, `app: Starlette`, `server: uvicorn.Server | None = None`, plus `stop(self) -> None`)
  - `create_ui_app(repo_root: Path, *, bound_port: int, launch_token: str | None = None, bearer_token: str | None = None) -> tuple[Starlette, str, str]`
  - `serve_ui(repo_root: Path, *, port: int | None = None, on_ready: Callable[[UiServerHandle], None] | None = None) -> None`
- Exact HTTP / JSON / SSE Wire Contract:
  - `GET /auth?token=<launch_token>`: validates constant-time single-use `launch_token`, sets `rika_session=<session_token>; HttpOnly; SameSite=Strict; Path=/`, returns `303` -> `/` with `Cache-Control: no-store`.
  - `GET /api/state`: returns `200 application/json` `{ "room": {...}, "quorum": {"min_quorum": int, "effective_quorum": int}, "brief_md": str, "decisions_md": str, "manifest_md": str, "decisions": [...], "agents": [{"name": str, "adapter": str, "enabled": bool, "status": str, "turns": int, "cooldown_until": str | None, "last_error": str | None}], "rounds": [...], "events": [...], "artifacts": [{"round_no": int, "agent_name": str, "path": str}], "worktrees": [{..., "diff_path": str | None, "has_diff": bool}] }`.
  - `GET /api/artifacts/{round_no}/{agent_name}`: validates `round_no >= 1` and registered/regex `^r(\d+)_([A-Za-z0-9_-]+)\.md$` within `.rika/artifacts/` via `realpath`+`is_relative_to`; returns `200 text/plain; charset=utf-8` (or `400`/`403`/`404`).
  - `GET /api/worktrees/{worktree_id}/diff`: looks up `db.get_worktree(worktree_id)` and `.rika/artifacts/bakeoff_{run_id}_{agent_name}.diff` via `realpath`+`is_relative_to`; returns `200 text/plain; charset=utf-8` (or `404`).
  - `GET /api/stream`: `text/event-stream` (`Cache-Control: no-store`). Emits `event: snapshot\ndata: <state JSON>\n\n`, then tails `<staging_root>/streams/*.ndjson` emitting `event: stream\ndata: <redacted StreamEvent JSON>\n\n` (applying `redact_secrets`), plus periodic `event: heartbeat\ndata: {}\n\n`. Supports `?once=1` (flush snapshot + available stream tail and exit cleanly for deterministic `TestClient` tests) and stops cleanly on `await request.is_disconnected()` or server shutdown (`stop_event` set when `handle.stop()` runs).
  - `POST /api/lock` (`{"title": str, "body": str, "supersedes": str | int | None}`), `POST /api/council` (`{"task": str | None, "allow_partial": bool}`), `POST /api/critique` (`{"fresh": bool, "allow_partial": bool}`), `POST /api/retry` (`{"force": bool}`), `POST /api/bakeoff` (`{"spec": str | None, "allow_dirty": bool}`), `POST /api/clean` (`{"all": bool}`): treat empty `POST` body as `{}` (returning `400` on invalid/non-dict JSON), coerce `isinstance(val, int) and not isinstance(val, bool)` `supersedes` to `str` (rejecting booleans with `400`), execute via `anyio.to_thread.run_sync(...)`, recursively convert dataclasses/`Path` fields (`Path -> str`) for `200 application/json`, catch `(LeaseError, OrchestrationError, LockError, BakeoffError, CleanlinessError, PhaseTransitionError, ValueError, LookupError)`, and return `409` when `isinstance(exc, LeaseError) or isinstance(exc.__cause__, LeaseError)` else `400`.

- [ ] **Step 1: Write failing security & SSE server tests in `tests/test_ui_server.py`**

```python
def test_ui_security_host_auth_precedence_csrf_csp_and_path_traversal(tmp_path: Path):
    # Initialize Rika room in COUNCIL phase + artifact r1_agy.md + worktree row + diff file; create_ui_app(..., bound_port=43210);
    # Verify via starlette.testclient.TestClient (with Host="127.0.0.1:43210"):
    # - Forged Host="evil.example:43210" returns 403 on /auth, /api/state, /static/index.html;
    # - Unauthenticated GET /api/state returns 401;
    # - GET /auth?token=<launch_token> (with follow_redirects=False) sets HttpOnly; SameSite=Strict cookie, Cache-Control: no-store, Referrer-Policy: no-referrer, CSP, nosniff, and 303 -> /;
    # - Replaying consumed launch_token returns 401;
    # - Sending invalid "Authorization: Bearer wrong" WITH a valid session cookie returns 401 (no cookie fallback);
    # - Cookie POST /api/lock without Origin or wrong Origin or Sec-Fetch-Site != same-origin returns 403;
    # - Cookie GET /api/stream?once=1 with Sec-Fetch-Site: cross-site returns 403;
    # - Authorization: Bearer <bearer_token> succeeds on POST /api/lock without Origin/Sec-Fetch-Site;
    # - Path traversal /api/artifacts/1/..%2Fconfig.toml returns 400/403/404; /api/worktrees/999/diff returns 404.
    ...

def test_ui_sse_stream_and_ephemeral_port_bind(tmp_path: Path, monkeypatch):
    # Verify serve_ui with port=0 binds ephemeral port BEFORE create_ui_app (Host & Origin checks match actual bound_port),
    # exposes working handle.stop(), rejects ui.host != "127.0.0.1" and uninitialized rooms,
    # and GET /api/stream?once=1 emits event: snapshot and event: stream with secret-redacted NDJSON lines.
    ...
```

- [ ] **Step 2: Run tests to verify failure**
Run: `uv run pytest tests/test_ui_server.py -v --basetemp="<writable_basetemp>"`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.ui_server'`).

- [ ] **Step 3: Implement `src/rika/ui_server.py`**
  - In `serve_ui`: check `.rika/state.sqlite` exists (`UiServerError` if missing), load config (`UiConfig` validates `host == "127.0.0.1"`), run `db.reconcile_startup_recovery(reap_process_tree)`, validate `port` (`0 <= target_port <= 65535`), bind TCP socket first via `uvicorn.Config(lambda s, r, sd: None, host="127.0.0.1", port=target_port).bind_socket()` (catching `(OSError, SystemExit)` and raising `UiServerError`), read `bound_port = sock.getsockname()[1]`, call `create_ui_app(repo_root, bound_port=bound_port)`, build a `uvicorn.Server` subclass overriding `startup()` (`await super().startup(sockets=sockets)` then `on_ready(handle)` once listening), and run `server.run(sockets=[sock])` (closing `sock` in `finally:` if startup aborts).
  - Register the pure ASGI security middleware class via `Starlette(..., middleware=[Middleware(_SecurityMiddleware, ...)])` (preserving `isinstance(app, Starlette)` while inspecting `scope["type"] == "http"` and injecting security headers on `http.response.start` for `/`, `/static/*`, `/auth`, `/api/*`, `404`, and `405`) checking `Host`, `Authorization` precedence over cookie, `/auth` exemption, and `Origin`/`Sec-Fetch-Site` rules.
  - Serve `GET /` via `FileResponse(static_dir / "index.html")` (returning `404` JSON/plain if `index.html` does not yet exist) and mount `StaticFiles(directory=static_dir, check_dir=False)` at `/static`.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_ui_server.py -v -W error --basetemp="<writable_basetemp>"`
Expected: PASS (0 warnings).

- [ ] **Step 5: Commit**
```bash
git add src/rika/ui_server.py tests/test_ui_server.py
git commit -m "feat(ui): add authenticated 127.0.0.1 Starlette server and SSE endpoints"
```

---

### Task 4: Vanilla 3-Column Static Web UI (`src/rika/static/`)

**Files:**
- Create: `src/rika/static/index.html`
- Create: `src/rika/static/styles.css`
- Create: `src/rika/static/app.js`
- Test: `tests/test_ui_static.py`

**Interfaces:**
- Consumes exact Task 3 endpoints & JSON schemas: `GET /api/state`, `GET /api/stream` (`snapshot`, `stream`, `heartbeat`), `GET /api/artifacts/{round_no}/{agent_name}`, `GET /api/worktrees/{worktree_id}/diff`, `POST /api/council`, `POST /api/critique`, `POST /api/retry`, `POST /api/lock`, `POST /api/bakeoff`, `POST /api/clean`.

- [ ] **Step 1: Write failing static UI asset & CSP/XSS-hygiene tests in `tests/test_ui_static.py`**

```python
def test_static_ui_assets_exist_follow_csp_and_forbid_unsafe_dom():
    static_dir = Path(__file__).resolve().parents[1] / "src" / "rika" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "styles.css").read_text(encoding="utf-8")
    assert '<script src="/static/app.js"' in html
    assert '<link rel="stylesheet" href="/static/styles.css"' in html
    assert "style=" not in html and "onclick=" not in html and "<style" not in html
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", 'setAttribute("style"', "setAttribute('style'"):
        assert forbidden not in js
    assert "EventSource" in js and "textContent" in js and "/api/stream" in js
    assert len(css.strip()) > 0
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_ui_static.py -v --basetemp="<writable_basetemp>"`
Expected: FAIL (`FileNotFoundError`).

- [ ] **Step 3: Implement `index.html`, `styles.css`, and `app.js`**
  - 3-column responsive layout: Left (Room phase/status/quorum, agent health/turns/cooldowns, phase actions + `lock` form), Center (Task Brief, Locked Decisions, live SSE `snapshot`/`stream` feed), Right (Artifact & worktree diff inspector).
  - Strictly external CSS/JS, CSS class toggling (no inline `style=` or `setAttribute("style", ...)`), and exclusively `textContent` / `document.createElement` / `document.createTextNode` for all dynamic rendering.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_ui_static.py tests/test_ui_server.py -v -W error --basetemp="<writable_basetemp>"`
Expected: PASS (0 warnings).

- [ ] **Step 5: Commit**
```bash
git add src/rika/static/index.html src/rika/static/styles.css src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat(ui): add CSP-compliant vanilla 3-column SSE discussion room UI"
```

---

### Task 5: Wave 3 CLI Commands (`bakeoff`, `clean`, `ui`), Packaging, E2E & Release Gates (`cli.py`)

**Files:**
- Modify: `src/rika/cli.py`
- Test: `tests/test_wave3_cli.py`

**Interfaces:**
- Consumes: `rika.bakeoff` (`run_bakeoff`, `run_clean`, `BakeoffError`, `BakeoffRunSummary`, `CleanSummary`), `rika.ui_server` (`serve_ui`, `UiServerError`, `UiServerHandle`).
- Produces on `src/rika/cli.py`:
  - `bakeoff(spec: Annotated[str | None, typer.Argument(...)] = None, allow_dirty: Annotated[bool, typer.Option("--allow-dirty", ...)] = False)`
  - `clean(all_items: Annotated[bool, typer.Option("--all", ...)] = False)`
  - `ui(port: Annotated[int | None, typer.Option("--port", min=0, max=65535, ...)] = None)`

- [ ] **Step 1: Write failing Wave 3 CLI & E2E tests in `tests/test_wave3_cli.py`**

```python
def test_wave3_cli_help_flags_and_e2e_bakeoff_clean_flow(tmp_path: Path, monkeypatch):
    # Verify --help exposes bakeoff [--allow-dirty], clean [--all], ui [--port] without --no-* inverse flags;
    # Verify real git repo: init -> council -> lock -> bakeoff -> status (shows worktree PASSED) -> clean -> status (Active worktrees: none);
    # Verify ui prints http://127.0.0.1:<port>/auth?token=... login URL, rejects invalid --port, and handles UiServerError with exit code 1.
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_wave3_cli.py -v --basetemp="<writable_basetemp>"`
Expected: FAIL (commands `bakeoff`/`clean`/`ui` missing).

- [ ] **Step 3: Wire `bakeoff`, `clean`, and `ui` in `src/rika/cli.py`**
  - Add `BakeoffError` and `UiServerError` to `_HANDLED_CLI_ERRORS`, and update `_run_cli_action` to honor `exc.exit_code` for `(OrchestrationError, BakeoffError)`.
  - Wire `bakeoff`, `clean`, and `ui` via `_run_cli_action`, printing candidate/worktree/clean summaries and flushing `typer.echo` for the `http://127.0.0.1:<port>/auth?token=<launch_token>` login URL in `ui`'s `on_ready` callback (`sys.stdout.flush()`).

- [ ] **Step 4: Run full test suite & verify wheel packaging of `src/rika/static/`**
Run: `uv run pytest -v -W error --basetemp="<writable_basetemp>"`
Run: `uv build --wheel --out-dir "<writable_wheel_tmp>"` and verify with Python `zipfile` that `rika/static/index.html`, `rika/static/styles.css`, and `rika/static/app.js` are present inside the built `.whl`.
Expected: PASS (all Wave 1 + Wave 2 + Wave 3 tests pass, 0 warnings, static assets present in wheel).

- [ ] **Step 5: Post-Implementation Wave 3 Exit Gates (execute during Wave 3 execution)**
  - Run bounded `WORKTREE_WRITE` adapter spikes (`agy --mode accept-edits --sandbox` and `codex -s workspace-write --config sandbox_mode="workspace-write"`) and update `docs/designs/ADAPTER_NOTES.md`.
  - Start `rika ui` with `BypassSandbox: true` and run `chrome-devtools-plugin` (`browser` subagent) live E2E verification against `http://127.0.0.1:<port>/auth?token=...` (verifying 3-column render, live SSE, console error-free, CSP, and DOM text safety).
  - Run `/egm:egm-drift-report`, `superpowers:verification-before-completion`, and update `docs/CHECKPOINTS.md`.

- [ ] **Step 6: Commit**
```bash
git add src/rika/cli.py tests/test_wave3_cli.py
git commit -m "feat(cli): add rika bakeoff, clean, and ui commands"
```
