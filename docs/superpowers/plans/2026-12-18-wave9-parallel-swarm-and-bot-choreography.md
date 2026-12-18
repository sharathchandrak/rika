# Wave 9 (`v0.7.0`) Implementation Plan — Parallel Multi-Agent Swarm Execution, Fair Scheduling & Expressive Bot Choreography

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Wave 9 (`v0.7.0`) of Project Rika: bounded Swarm concurrency controls (`max_concurrent_per_cli` `1..4`, `max_total_workers` `1..6`, `test_parallel`) across UI/HTTP/CLI, fair least-used worker scheduling + load-aware late-binding verifier selection + role-scoped circuit breakers + startup stale-`ERROR` auto-heal, disjoint per-module test-file prompt guidance, zero-token `smoke=False` agent health re-probe/reset (`POST /api/agents/health-check`, `POST /api/agents/{agent_name}/health-check`, `rika doctor --reset-health`, UI Roster `Check Health` / `Re-probe`), topbar live `SWARM RUNNING`/`SWARM PAUSING` status, Fixed Slot Bay (`VERIFYING` worker handoff vs single-owner `VERIFIER & BRANCH`), live `ORCHESTRATOR` `monitoring` with SSE replay/eviction/fault fidelity, frontend `formatActivityCaption()` + role-locked `resolveChibiBotState()`, and distinct pure-DOM SVG role chassis.

**Architecture:** Preserve `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), all SQLite DDL schemas (`0` migrations), `?mode=ro` reader compatibility, adapter `StreamEvent.detail` parsers, `6` UI `role="tab"` tabs, `5`-tool `rika mcp`, and exact `7` Python runtime dependencies. Keep legacy `.rika/config.toml` reads backward-compatible while enforcing `1..4` / `1..6` caps and `"health-check"` reservation at write, HTTP/CLI, and runtime execution boundaries. Centralize cooldown/health clearing into `settings.clear_agent_health_rows()` backed by raw-column `ReadOnlyDatabase.list_dirty_agent_names()` so active unexpired `429` cooldowns are never silently cleared by zero-token health checks, and keep all telemetry caption normalization and role-locked SVG choreography reconciled in-place in `src/rika/static/{index.html,app.js,styles.css}`.

**Tech Stack:** Python `>=3.14` (`uv --offline`), stdlib (`asyncio`, `json`, `os`, `sqlite3`, `tomllib`), `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `typer>=0.29.3`, `starlette>=1.10.0`, `uvicorn>=0.40.0`, `anyio>=4.16.0`, `psutil>=7.2.2`, `pytest>=9.2.0`, `httpx>=0.29.0`, vanilla HTML5 / CSS3 / SVG / ES6 (`src/rika/static/`). Zero new Python runtime dependencies and zero Node/Vite frontend build pipelines.

**Spec:** [2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md](../specs/2026-12-18-wave9-parallel-swarm-and-bot-choreography-design.md) (`Audited`, user-approved), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md), [LIFECYCLE_GATES.md](../../LIFECYCLE_GATES.md).

---

## Global Constraints

1. **Zero new runtime dependencies & offline reproducibility:** Python `>=3.14`, `uv --offline`, exact `7` runtime packages in `pyproject.toml`, zero local LLMs, zero extra LLM calls, and zero Node/Vite frontend build pipelines.
2. **Windows 11 + PowerShell 5.1 & POSIX parity:** Use `;` and `$LASTEXITCODE` (never `&&` or `||`) in PowerShell 5.1, route pytest `--basetemp` and wheel `--out-dir` to `$env:TEMP\...`, invoke official CLIs (`agy`, `codex`, `claude`) without `shell=True`, and pass prompts via `stdin`.
3. **Preserved external & read-only contracts:** Keep `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), all SQLite table definitions (`0` DDL changes), `?mode=ro` reader compatibility, adapter `StreamEvent.detail` parsers, `6` UI `role="tab"` tabs, and the `5`-tool read-only `rika mcp` server untouched. Do **NOT** initialize `.ai-context/` (`ai-wrap`).
4. **Backward-compatible legacy reads vs bounded write/runtime caps:** Keep `SwarmConfig.max_concurrent_per_cli` / `max_total_workers` at `ge=1` and `_validate_agent_identifier()` unchanged on read so legacy `.rika/config.toml` files still load; enforce `1..4`, `1..6`, and `"health-check"` reservation strictly at write, HTTP/CLI, and runtime execution boundaries.
5. **Security, CSP & SVG/CSS invariants:** Enforce `127.0.0.1`, `Host`, `/auth` + bearer auth, `Origin`/`Sec-Fetch-Site: same-origin` CSRF, `default-src 'self'` CSP, `0` `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval(`/`.style.`/`style=`/`on*=`, `0` SVG `<defs>` IDs, all `16` Wave 8 SVG/layer classes + `--rika-delay` rules retained, ALL CSS `display:` rules strictly before `.hidden { display: none; }`, compositor-only `@keyframes` (`transform`/`opacity`, `>= 0.5s`, `body.motion-paused .rika-anim`).
6. **Fresh verification before completion:** Run `uv run --offline pytest -v -W error`, CI-env `tests/test_cli.py`, `uv lock --check --offline`, `uv build --wheel --offline`, live Chrome DevTools E2E, live multi-CLI dogfood, `/egm:egm-drift-report`, `superpowers:requesting-code-review`, SonarQube MCP check, and `docs/CHECKPOINTS.md` update before release.

## Review Focus

1. **Event-loop busy-spin & 2-CLI verifier bricking under circuit breakers:** If `run_excluded_workers` coexists with cooled-down peers, computing `all_cooled` over all `enabled` agents causes `dispatched == 0, all_cooled == False` and a 100% CPU `continue` spin without an `await`; similarly, leaking worker exclusions into `select_verifier_agent()` bricks 2-CLI verification -> pinned in Task 2 (`tests/test_swarm.py::test_worker_circuit_breaker_no_busy_spin_and_2cli_verifier_isolation`).
2. **Zero-token health checks wiping active `429 RATE_LIMITED` cooldowns or racing pre-probe snapshots:** Because `ReadOnlyDatabase.list_agent_health()` projects expired rows in memory while `agent_health` holds raw `last_error`/`cooldown_until`, `list_dirty_agent_names()` must check raw SQLite columns excluding unexpired `cooldown_until > now_utc`, and `clear_agent_health_rows()` must re-verify live `cooldown_until` under lease -> pinned in Task 1 (`tests/test_db.py::test_list_dirty_agent_names_raw_rows_and_active_cooldowns`) and Task 3 (`tests/test_settings.py::test_reprobe_agent_health_preserves_active_cooldown_and_zero_write_fast_path`).
3. **Legacy `.rika/config.toml` (`> 4`/`> 6` or `[agents.health-check]`) breaking reads or UI saves:** Legacy TOML files must load without `ValidationError`, runtime must clamp both `max_total_workers` and `max_concurrent_per_cli`, `POST /api/agents/HEALTH-CHECK` must return `400`, and UI `Save Swarm Config` must pass through untouched legacy bounds while rejecting invalid user edits -> pinned in Task 1 (`tests/test_config.py::test_legacy_swarm_caps_and_health_check_name_load_cleanly`), Task 2 (`tests/test_swarm.py::test_runtime_clamps_legacy_caps_symmetrically`), Task 3 (`tests/test_ui_server.py::test_swarm_config_get_post_and_health_check_route_precedence`), and Task 4 (`tests/test_ui_static.py`).
4. **Mid-run SSE 200-line replay eviction or failover transitions masking live `ORCHESTRATOR` `monitoring` or `fault` states:** Dropping `isReplay && isTerminal` traps `ORCHESTRATOR` in Cycle 0 `thinking`, while `rec == null` after 200-line eviction or `t.verifier_agent = None` failover resets can drop `"monitoring"` or `"fault"` states -> pinned in Task 5 (`tests/test_ui_static.py`).
5. **Recycled Fixed Slot Bay nodes leaking `data-task-id`, colliding `sessionStorage` slots, breaking `configureBtn` index `[0]`, or losing any of the 16 asserted Wave 8 SVG classes:** -> pinned in Task 4 & Task 5 (`tests/test_ui_static.py`).

---

## File Structure

| File | Responsibility in Wave 9 |
| :--- | :--- |
| `src/rika/config.py` | Export `MAX_CONCURRENT_PER_CLI_CAP = 4`, `MAX_TOTAL_WORKERS_CAP = 6`; keep `SwarmConfig` (`ge=1`) and `_validate_agent_identifier()` legacy-read compatible. |
| `src/rika/queries.py` | Add `read_swarm_config(repo_root: Path) -> dict[str, Any]` to `__all__` while keeping `collect_room_state()` (`12` keys) and `read_swarm_state()` (`5` keys) invariant. |
| `src/rika/db.py` | Add `ReadOnlyDatabase.list_dirty_agent_names()` inspecting raw `agent_health` columns (`status != 'READY' OR cooldown_until IS NOT NULL OR last_error IS NOT NULL`), excluding active unexpired `cooldown_until > now_utc` by default. |
| `src/rika/swarm.py` | Extend `update_swarm_config()` (`1..4`, `1..6`, `test_parallel`, `"health-check"` guard); symmetric runtime clamping; seeded `cli_dispatch_counts` (skipping `RATE_LIMITED`) + turn-start `_record_worker_dispatch()`; startup stale-`ERROR` auto-heal post-heartbeat; role-scoped `run_excluded_workers` / `run_excluded_verifiers` + `all_cooled` / `0.5s` anti-busy-spin; fair worker sorting `(health_rank, busy, pref_rank, dispatches, idx, name)`; load-aware late-binding `select_verifier_agent()` + `cli_avail_event`. |
| `src/rika/prompts.py` | Update `_SWARM_ORCHESTRATOR_PROTOCOL` (`## Planning Rules`) to prefer disjoint `tests/test_<module>.py` files for independent tasks and restrict shared test widening to actual breaking changes. |
| `src/rika/settings.py` | Reject `"health-check"` (case-insensitive) in `_validate_agent_update_args()` and `reprobe_agent_health()`; extract `clear_agent_health_rows()` (with `reconcile_recovery` & `preserve_active_cooldown`); add async `reprobe_agent_health()` (`smoke=False`, pre-probe `409` guard, conditional lease reset). |
| `src/rika/ui_server.py` | Consolidate `/api/swarm/config` (`GET` `Cache-Control: no-store` + extended `POST`); bound `_SwarmStartPayload.max_workers` (`le=6`); register `POST /api/agents/health-check` strictly before `POST /api/agents/{agent_name}` + `POST /api/agents/{agent_name}/health-check`; reject `"health-check"` (case-insensitive) in `update_agent_endpoint`. |
| `src/rika/cli.py` | Add `rika swarm config` (`--orchestrator`, `--verifier`, `--max-workers`, `--max-concurrent-per-cli`, `--test-parallel/--no-test-parallel`, `--json`); bound `swarm start --max-workers` (`max=6`); add `doctor --reset-health` (resolving `pinned_repo=Path.cwd()` before config load); reuse `clear_agent_health_rows()` in `status --clear-cooldown`. |
| `src/rika/static/{index.html,app.js,styles.css}` | Add `#check-health-btn`, `.agent-reprobe-btn` (after `configureBtn`), `.swarm-composer-config-row` + `#swarm-concurrency-hint`, null-safe `SWARM RUNNING`/`SWARM PAUSING` topbar, `fetchSwarmConfig({ silent: true })`, Fixed Slot Bay (`runId|slotCount`, sanitized `sessionStorage`, `!att.finished_at && outcome === "RUNNING"`, `data-task-id` cleanup), `VERIFYING` worker `handoff` vs single-owner `VERIFIER & BRANCH` (`verQueueBadge`), live `ORCHESTRATOR` `monitoring` + SSE replay/eviction/fault fidelity, `formatActivityCaption()`, role-locked `resolveChibiBotState()`, distinct SVG role chassis retaining all 16 Wave 8 classes, CSS strictly before `.hidden`. |
| `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`, `docs/*`, `README.md`, `src/rika/skills/rika/SKILL.md` | Version bump `0.6.0 -> 0.7.0`, Rev 1.7 spec/README/`SKILL.md`/roadmap updates, and `tests/*` coverage. |

---

### Task 1: Config Caps, Read-Only Swarm Config Query & Raw Dirty-Health Inspection

**Files:**
- Modify: `src/rika/config.py:19-32,102-126`
- Modify: `src/rika/queries.py:906-956,1128-1157`
- Modify: `src/rika/db.py:1257-1348`
- Test: `tests/test_config.py`, `tests/test_queries.py`, `tests/test_db.py`

**Interfaces:**
- Consumes: `rika.queries.prepare_domain_config`, `rika.db._sql_list_agent_health`, `rika.db._normalize_utc`, `rika.db._parse_utc`.
- Produces:
  - `rika.config.MAX_CONCURRENT_PER_CLI_CAP = 4`, `rika.config.MAX_TOTAL_WORKERS_CAP = 6`.
  - `rika.queries.read_swarm_config(repo_root: Path) -> dict[str, Any]` (in `queries.__all__`).
  - `rika.db.ReadOnlyDatabase.list_dirty_agent_names(self, agent_names: list[str] | None = None, *, include_active_cooldown: bool = False, now_utc: datetime | None = None, room_id: str = "default") -> set[str]`.

- [ ] **Step 1: Write failing tests for config constants/legacy read safety, `read_swarm_config`, and `list_dirty_agent_names`**

Add tests to `tests/test_config.py`, `tests/test_queries.py`, and `tests/test_db.py`:
```python
# tests/test_config.py
def test_legacy_swarm_caps_and_health_check_name_load_cleanly(tmp_path: Path) -> None:
    from rika.config import (
        MAX_CONCURRENT_PER_CLI_CAP,
        MAX_TOTAL_WORKERS_CAP,
        load_config,
        write_default_config,
    )

    assert MAX_CONCURRENT_PER_CLI_CAP == 4
    assert MAX_TOTAL_WORKERS_CAP == 6

    rika_dir = tmp_path / ".rika"
    rika_dir.mkdir()
    write_default_config(rika_dir)
    (rika_dir / "config.toml").write_text(
        "[swarm]\nmax_concurrent_per_cli = 8\nmax_total_workers = 12\n\n"
        '[agents.health-check]\nadapter = "codex"\nenabled = true\n',
        encoding="utf-8",
    )
    loaded = load_config(rika_dir)
    assert loaded.swarm.max_concurrent_per_cli == 8
    assert loaded.swarm.max_total_workers == 12
    assert "health-check" in loaded.agents


# tests/test_queries.py
def test_read_swarm_config_and_preserved_contract_keys(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.queries import collect_room_state, read_swarm_config, read_swarm_state

    init_blackboard(tmp_path)
    cfg = read_swarm_config(tmp_path)
    assert cfg["orchestrator_agent"] == "agy"
    assert cfg["verifier_agent"] == "codex"
    assert cfg["max_concurrent_per_cli"] == 1
    assert cfg["max_total_workers"] == 3
    assert cfg["test_parallel"] is False
    assert len(collect_room_state(tmp_path)) == 12
    assert len(read_swarm_state(tmp_path)) == 5


# tests/test_db.py
def test_list_dirty_agent_names_raw_rows_and_active_cooldowns(tmp_path: Path) -> None:
    import os
    from datetime import datetime, timedelta, timezone
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    db_path = tmp_path / "state.sqlite"
    db = Database(db_path)
    db.init_schema()
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.lease_session("test", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("agy", "ERROR", last_error="timeout", lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, last_error="429 old", lease_token=tok)
        db.set_agent_health("claude", "RATE_LIMITED", cooldown_until=future, last_error="429 live", lease_token=tok)

    ro = ReadOnlyDatabase(db_path)
    # Expired RATE_LIMITED + ERROR are dirty; active unexpired 429 is excluded by default
    assert ro.list_dirty_agent_names(now_utc=now) == {"agy", "codex"}
    assert ro.list_dirty_agent_names(["codex", "claude"], now_utc=now) == {"codex"}
    assert ro.list_dirty_agent_names(include_active_cooldown=True, now_utc=now) == {"agy", "codex", "claude"}
    assert ReadOnlyDatabase(tmp_path / "missing.sqlite").list_dirty_agent_names() == set()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest tests/test_config.py::test_legacy_swarm_caps_and_health_check_name_load_cleanly tests/test_queries.py::test_read_swarm_config_and_preserved_contract_keys tests/test_db.py::test_list_dirty_agent_names_raw_rows_and_active_cooldowns -v --basetemp "$env:TEMP\rika_t1"`
Expected: FAIL with `ImportError` / `AttributeError` on `MAX_CONCURRENT_PER_CLI_CAP`, `read_swarm_config`, and `list_dirty_agent_names`.

- [ ] **Step 3: Implement constants in `config.py`, `read_swarm_config()` in `queries.py`, and `list_dirty_agent_names()` in `db.py`**

1. In `src/rika/config.py`: export `MAX_CONCURRENT_PER_CLI_CAP = 4` and `MAX_TOTAL_WORKERS_CAP = 6`. Leave `SwarmConfig` (`ge=1`) and `_validate_agent_identifier()` unchanged on read.
2. In `src/rika/queries.py`: add `read_swarm_config(repo_root: Path) -> dict[str, Any]` calling `prepare_domain_config(repo_root)` (read-only containment check, zero DB writes) and returning `{**cfg.swarm.model_dump(), "test_parallel": bool(cfg.bakeoff.test_parallel)}`; add `"read_swarm_config"` to `__all__`.
3. In `src/rika/db.py`: add `ReadOnlyDatabase.list_dirty_agent_names(...)` guarding missing/0-byte DB files and missing `agent_health` table (`sqlite_master` check), querying raw rows via `_sql_list_agent_health`, and returning names where `(status != 'READY' or cooldown_until is not None or last_error is not None)` and (`include_active_cooldown` or `cooldown_until is None` or `_parse_utc(str(cooldown_until)) <= now`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --offline pytest tests/test_config.py tests/test_queries.py tests/test_db.py -v -W error --basetemp "$env:TEMP\rika_t1"`
Expected: PASS (`0` warnings, `0` failures).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/config.py src/rika/queries.py src/rika/db.py tests/test_config.py tests/test_queries.py tests/test_db.py
git commit -m "feat(swarm): add config caps, read_swarm_config query, and raw dirty-health inspection"
```

---

### Task 2: Extended `update_swarm_config`, Fair Least-Used & Load-Aware Cross-Role Scheduling, Circuit Breakers & Disjoint Test Prompt

**Files:**
- Modify: `src/rika/swarm.py:1257-1305,1351-1384,2241-2317,2915-2975,3268-3310,3614-3740,3888-3908,4119-4320,4595-4830,5226-5298,5373-5465`
- Modify: `src/rika/prompts.py:375-380`
- Test: `tests/test_swarm.py`, `tests/test_prompts.py`

**Interfaces:**
- Consumes: `rika.config.{MAX_CONCURRENT_PER_CLI_CAP, MAX_TOTAL_WORKERS_CAP}`, `rika.adapters.BaseAdapter.check_health`.
- Produces:
  - `rika.swarm.update_swarm_config(repo_root: Path, *, orchestrator_agent: str | None = None, verifier_agent: str | None = None, max_concurrent_per_cli: int | None = None, max_total_workers: int | None = None, test_parallel: bool | None = None) -> dict[str, Any]`
  - `rika.swarm.select_verifier_agent(..., *, active_cli_counts: dict[str, int] | None = None, max_concurrent_per_cli: int = 1, now_utc: datetime | None = None) -> tuple[str | None, bool]`
  - `_SwarmRuntime.{effective_per_cli_cap, cli_dispatch_counts, cli_consecutive_worker_errors, run_excluded_workers, cli_consecutive_verifier_errors, run_excluded_verifiers, cli_avail_event, _record_worker_dispatch, _auto_heal_stale_error_agents}`
  - Updated `_SWARM_ORCHESTRATOR_PROTOCOL` (`## Planning Rules`) favoring disjoint `tests/test_<module>.py` files.

- [ ] **Step 1: Write failing tests for extended `update_swarm_config`, symmetric legacy clamping, fair worker scheduling, startup auto-heal, circuit breaker + anti-busy-spin, load-aware late-binding verifier, and disjoint test prompt**

Add tests to `tests/test_swarm.py` and `tests/test_prompts.py`:
```python
# tests/test_swarm.py
def test_update_swarm_config_extended_fields_and_caps(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.swarm import SwarmError, update_swarm_config

    init_blackboard(tmp_path)
    out = update_swarm_config(
        tmp_path,
        max_concurrent_per_cli=3,
        max_total_workers=5,
        test_parallel=True,
    )
    assert out["max_concurrent_per_cli"] == 3
    assert out["max_total_workers"] == 5
    assert out["test_parallel"] is True

    with pytest.raises(SwarmError, match="max_concurrent_per_cli"):
        update_swarm_config(tmp_path, max_concurrent_per_cli=5)
    with pytest.raises(SwarmError, match="max_total_workers"):
        update_swarm_config(tmp_path, max_total_workers=7)
    with pytest.raises(SwarmError, match="test_parallel"):
        update_swarm_config(tmp_path, test_parallel="yes")  # type: ignore[arg-type]
    with pytest.raises(SwarmError, match="reserved"):
        update_swarm_config(tmp_path, orchestrator_agent="HEALTH-CHECK")


def test_fair_worker_selection_and_seeded_resume_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from rika import worktrees
    from rika.config import load_config
    from rika.db import Database
    from rika.swarm import _SwarmRuntime, prepare_swarm_start

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (object(), [n]) for n in names})
    run_id, tok, _ = prepare_swarm_start(repo, goal="Goal", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    try:
        tasks = db.upsert_swarm_tasks(
            run_id,
            [
                {"task_key": "t1", "title": "T1", "allowed_paths": ["a"]},
                {"task_key": "t2", "title": "T2", "allowed_paths": ["b"]},
                {"task_key": "t3", "title": "T3", "allowed_paths": ["c"]},
            ],
            [],
            lease_token=tok,
        )
        att = db.create_swarm_attempt(task_id=tasks[0]["id"], run_id=run_id, attempt_no=1, worker_agent="agy", start_commit="HEAD", worktree_path=".", lease_token=tok)
        db.finish_swarm_attempt(att, lease_token=tok, outcome="RATE_LIMITED")
        db.set_agent_health("codex", "ERROR", last_error="boom", lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
            cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
        )
        assert rt.cli_dispatch_counts["agy"] == 0  # RATE_LIMITED skipped
        assert rt._select_worker_agent({**tasks[1], "preferred_agent": "codex"}) in ("agy", "claude")
        rt._record_worker_dispatch("agy")
        assert rt._select_worker_agent(tasks[2]) == "claude"
    finally:
        db.release_lease(tok)


def test_runtime_clamps_legacy_caps_symmetrically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from rika import worktrees
    from rika.config import MAX_CONCURRENT_PER_CLI_CAP, MAX_TOTAL_WORKERS_CAP, load_config
    from rika.db import Database
    from rika.swarm import SwarmError, _resolve_swarm_roles_and_workers, _SwarmRuntime, prepare_swarm_start

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (object(), [n]) for n in names})
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    try:
        (rika_dir / "config.toml").write_text(
            "[swarm]\nmax_concurrent_per_cli = 8\nmax_total_workers = 12\n",
            encoding="utf-8",
        )
        cfg = load_config(rika_dir)
        _, _, clamped = _resolve_swarm_roles_and_workers(cfg, orchestrator_agent=None, verifier_agent=None, max_workers=None)
        assert clamped == MAX_TOTAL_WORKERS_CAP
        with pytest.raises(SwarmError, match="max_workers"):
            _resolve_swarm_roles_and_workers(cfg, orchestrator_agent=None, verifier_agent=None, max_workers=7)

        db.update_swarm_run(run_id, max_total_workers=12, lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
            cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
        )
        assert rt.effective_per_cli_cap == MAX_CONCURRENT_PER_CLI_CAP
        assert rt.slot_queue.qsize() == MAX_TOTAL_WORKERS_CAP
    finally:
        db.release_lease(tok)


def test_worker_circuit_breaker_no_busy_spin_and_2cli_verifier_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from datetime import datetime, timedelta, timezone
    from rika import worktrees
    from rika.config import load_config
    from rika.db import Database
    from rika.swarm import _SwarmRuntime, prepare_swarm_start, select_verifier_agent

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (object(), [n]) for n in names})
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    cfg.agents["claude"].enabled = False  # 2-CLI room: agy, codex
    future = (datetime.now(timezone.utc) + timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        db.upsert_swarm_tasks(run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["a"]}], [], lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=future, lease_token=tok)
        rt = _SwarmRuntime(
            repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
            cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
        )
        rt.run_excluded_workers.add("agy")
        dispatched, all_cooled = rt._dispatch_ready_tasks()
        assert dispatched == 0 and all_cooled is True
        db.clear_cooldown("codex", lease_token=tok)
        ver, is_cross = select_verifier_agent(cfg, db, worker_agent="codex", active_cli_counts={"agy": 0, "codex": 1}, max_concurrent_per_cli=1)
        assert (ver, is_cross) == ("agy", True)
        cfg.agents["claude"].enabled = True
        ver2, is_cross2 = select_verifier_agent(cfg, db, worker_agent="agy", active_cli_counts={"codex": 1, "claude": 0}, max_concurrent_per_cli=1)
        assert (ver2, is_cross2) == ("claude", True)

        # Role-scoped circuit breakers: 2 errors exclude only if another enabled CLI remains; success resets to 0
        rt._record_role_turn_error("worker", "agy")
        assert "agy" not in rt.run_excluded_workers
        rt._record_role_turn_success("worker", "agy")
        assert rt.cli_consecutive_worker_errors["agy"] == 0
        rt._record_role_turn_error("verifier", "codex")
        rt._record_role_turn_error("verifier", "codex")
        assert "codex" in rt.run_excluded_verifiers and "codex" not in rt.run_excluded_workers
    finally:
        db.release_lease(tok)


def test_startup_auto_heal_late_binding_verifier_and_concurrent_per_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio, json as _json
    import os
    import rika.swarm as swarm_mod
    from rika.adapters import AdapterHealth, TurnResult
    from rika.db import Database
    from rika.proc import get_process_create_time
    from rika.swarm import start_swarm, update_swarm_config

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    update_swarm_config(repo, orchestrator_agent="agy", verifier_agent="codex", max_concurrent_per_cli=2, max_total_workers=4)

    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("seed", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("claude", "ERROR", last_error="stale timeout", lease_token=tok)

    max_active: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    cur_active: dict[str, int] = {"agy": 0, "codex": 0, "claude": 0}
    heal_calls: list[tuple[str, bool]] = []

    class _FakeAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def check_health(self, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            heal_calls.append((self.name, smoke))
            if self.name == "claude":
                return AdapterHealth(agent_name="claude", found=True, binary_path="/bin/claude", version="1", authenticated=True, detail="ok")
            raise OSError("probe failed")

        async def run_turn(self, *, prompt: str, cwd: Path, staging_dir: Path, mode: str, **kwargs: Any) -> TurnResult:
            if mode == "READ_ONLY" and "Swarm Orchestrator" in prompt:
                cycle = 0 if "Cycle 0" in prompt else 1
                plan = (
                    {"action": "PLAN", "summary": "4 parallel tasks", "tasks": [
                        {"key": "a", "title": "A", "description": "A", "acceptance_criteria": ["ok"], "allowed_paths": ["src/a.py"], "depends_on": [], "priority": 1},
                        {"key": "b", "title": "B", "description": "B", "acceptance_criteria": ["ok"], "allowed_paths": ["src/b.py"], "depends_on": [], "priority": 2},
                        {"key": "c", "title": "C", "description": "C", "acceptance_criteria": ["ok"], "allowed_paths": ["src/c.py"], "depends_on": [], "priority": 3},
                        {"key": "d", "title": "D", "description": "D", "acceptance_criteria": ["ok"], "allowed_paths": ["src/d.py"], "depends_on": [], "priority": 4},
                    ], "task_updates": []}
                    if cycle == 0
                    else {"action": "FINISH", "summary": "Done", "tasks": [], "task_updates": []}
                )
                p = _write_turn_artifact(staging_dir, self.name, f"```rika-swarm-plan\n{_json.dumps(plan)}\n```")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=p, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            if mode == "WORKTREE_WRITE":
                cur_active[self.name] = cur_active.get(self.name, 0) + 1
                max_active[self.name] = max(max_active.get(self.name, 0), cur_active[self.name])
                await asyncio.sleep(0.05)
                mod = "a" if "src/a.py" in prompt else ("b" if "src/b.py" in prompt else ("c" if "src/c.py" in prompt else "d"))
                target = cwd / f"src/{mod}.py"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("X = 1\n", encoding="utf-8")
                cur_active[self.name] -= 1
                return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            p = _write_turn_artifact(staging_dir, self.name, '```rika-verdict\n{"verdict":"FINISHED","summary":"ok","fix_instructions":""}\n```')
            return TurnResult(status="OK", cli_session_id=None, artifact_path=p, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (_FakeAdapter(n), [n]) for n in names})
    summary = start_swarm(repo, goal="Parallel A, B, C, D")
    assert summary.status == "COMPLETED" and summary.finished_tasks == 4
    assert ("claude", False) in heal_calls
    assert db.get_agent_health("claude")["status"] == "READY"
    assert max(max_active.values()) == 2  # 4 concurrent tasks across 3 CLIs proves max_concurrent_per_cli=2


def test_late_binding_verifier_waits_on_cli_avail_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from rika.adapters import TurnResult
    from rika.config import load_config
    from rika.db import Database
    from rika.swarm import _SwarmRuntime, prepare_swarm_start

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    captured_verifiers: list[str] = []

    class _VerAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def run_turn(self, *, staging_dir: Path, **kwargs: Any) -> TurnResult:
            captured_verifiers.append(self.name)
            p = _write_turn_artifact(staging_dir, self.name, '```rika-verdict\n{"verdict":"FINISHED","summary":"ok","fix_instructions":""}\n```')
            return TurnResult(status="OK", cli_session_id=None, artifact_path=p, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    import rika.swarm as swarm_mod
    monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (_VerAdapter(n), [n]) for n in names})
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)

    async def _run() -> None:
        rt = _SwarmRuntime(
            repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
            cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
        )
        task = db.upsert_swarm_tasks(run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["src/"]}], [], lease_token=tok)[0]
        att_id = db.create_swarm_attempt(task_id=task["id"], run_id=run_id, attempt_no=1, worker_agent="agy", start_commit="HEAD", worktree_path=str(rt.integration_wt), lease_token=tok)
        # Saturate both cross-CLI peers (codex and claude) while agy was the worker
        rt.active_cli_counts["codex"] = 1
        rt.active_cli_counts["claude"] = 1

        async def _free_claude() -> None:
            await asyncio.sleep(0.03)
            rt.active_cli_counts["claude"] = 0
            rt.cli_avail_event.set()

        waker = asyncio.create_task(_free_claude())
        res = await rt._run_tier2_verifier_loop(
            task=task, attempt_id=att_id, attempt_no=1, worker_agent="agy",
            worker_wt=rt.integration_wt, tier1_summary="Tier 1: PASSED", diff_text="diff",
        )
        await waker
        assert res is not None and res[0] == "claude" and captured_verifiers == ["claude"]

    try:
        asyncio.run(_run())
    finally:
        db.release_lease(tok)


def test_runtime_run_sleeps_instead_of_busy_spin_when_excluded_and_cooled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from rika import worktrees
    from rika.config import load_config
    from rika.db import Database
    from rika.swarm import _SwarmRuntime, prepare_swarm_start

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(worktrees, "prepare_ready_adapters", lambda cfg, names, error_cls=RuntimeError: {n: (object(), [n]) for n in names})
    run_id, tok, _ = prepare_swarm_start(repo, goal="G", hold_lease=True)
    assert tok is not None
    rika_dir = repo / ".rika"
    db = Database(rika_dir / "state.sqlite")
    cfg = load_config(rika_dir)
    sleep_calls: list[float] = []

    async def _run() -> None:
        rt = _SwarmRuntime(
            repo_root=repo, rika_dir=rika_dir, real_rika=rika_dir.resolve(),
            cfg=cfg, db=db, run_id=run_id, lease_token=tok, wake_event=asyncio.Event(), on_event=None,
        )
        db.upsert_swarm_tasks(run_id, [{"task_key": "t1", "title": "T1", "allowed_paths": ["a"]}], [], lease_token=tok)
        rt.cycle_count = 1
        # Simulate ready task + no active_worker_tasks + dispatched=0, all_cooled=False (saturated/unavailable slots)
        rt.active_cli_counts.update({"agy": 1, "codex": 1, "claude": 1})
        orig_sleep = rt._sleep_interruptibly

        async def _spy_sleep(delay: float) -> None:
            sleep_calls.append(delay)
            rt.abort_mode = "CANCEL"
            await orig_sleep(0.01)

        monkeypatch.setattr(rt, "_sleep_interruptibly", _spy_sleep)
        summary = await rt.run()
        assert summary.status == "CANCELLED"
        assert sleep_calls and sleep_calls[0] == 0.5

    try:
        asyncio.run(_run())
    finally:
        db.release_lease(tok)


# tests/test_prompts.py
def test_swarm_orchestrator_prompt_guides_disjoint_per_module_test_files() -> None:
    from rika.prompts import build_swarm_orchestrator_prompt

    prompt = build_swarm_orchestrator_prompt(
        goal_md="Build modules A and B",
        decisions_md="",
        board_md="",
        cycle_no=0,
    )
    assert "tests/test_<module>.py" in prompt or "disjoint per-module test" in prompt.lower()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest tests/test_swarm.py -k "extended_fields or fair_worker or clamps_legacy or circuit_breaker" -v --basetemp "$env:TEMP\rika_t2"; uv run --offline pytest tests/test_prompts.py -k "disjoint_per_module" -v --basetemp "$env:TEMP\rika_t2"`
Expected: FAIL (`TypeError` on unexpected keyword `max_total_workers`/`test_parallel`, missing attributes/methods, prompt string missing).

- [ ] **Step 3: Implement Task 2 changes in `src/rika/swarm.py` and `src/rika/prompts.py`**

1. **`src/rika/swarm.py` (`update_swarm_config`, `_resolve_swarm_roles_and_workers`):**
   - Extend `update_swarm_config` with `max_total_workers: int | None = None, test_parallel: bool | None = None`, validate `1 <= max_concurrent_per_cli <= MAX_CONCURRENT_PER_CLI_CAP`, `1 <= max_total_workers <= MAX_TOTAL_WORKERS_CAP`, `isinstance(test_parallel, bool)`, and reject `agent.lower() == "health-check"` with `SwarmError(f"Agent name '{...}' is reserved.", status_code=400)`. Return `{**updated_swarm.model_dump(), "test_parallel": bool(updated_bakeoff.test_parallel)}`.
   - In `_resolve_swarm_roles_and_workers()`, reject explicit `max_workers > MAX_TOTAL_WORKERS_CAP` (`400`) and clamp `cfg.swarm.max_total_workers` with `min(int(cfg.swarm.max_total_workers), MAX_TOTAL_WORKERS_CAP)` when `max_workers is None`.
2. **`src/rika/swarm.py` (`_SwarmRuntime.__init__`, startup auto-heal, circuit breakers, worker & verifier scheduling):**
   - Clamp `max_workers = max(1, min(int(run["max_total_workers"]), MAX_TOTAL_WORKERS_CAP))` and `self.effective_per_cli_cap = max(1, min(int(self.cfg.swarm.max_concurrent_per_cli), MAX_CONCURRENT_PER_CLI_CAP))`; build `self.cli_semaphores` with `self.effective_per_cli_cap`.
   - Seed `self.cli_dispatch_counts` from `db.list_swarm_task_attempts(self.run_id)` skipping empty/`None` `worker_agent` and `outcome == "RATE_LIMITED"`, using `.get(w, 0) + 1`.
   - Add `cli_consecutive_worker_errors`, `run_excluded_workers`, `cli_consecutive_verifier_errors`, `run_excluded_verifiers`, `self._last_dispatch_saw_ready = False`, and `self.cli_avail_event = asyncio.Event()`; call `self.cli_avail_event.set()` synchronously wherever `active_cli_counts` decrements or abort/teardown latches. Add `_record_role_turn_error(role, agent)` and `_record_role_turn_success(role, agent)` helpers (resetting to `0` on `OK`, adding to `run_excluded_workers`/`run_excluded_verifiers` on `>= 2` non-`RATE_LIMITED` errors only when >=1 other enabled CLI remains non-excluded).
   - Add `async def _auto_heal_stale_error_agents(self) -> None` invoked in `run()` **after** `self.heartbeat_task = asyncio.create_task(...)` and before Cycle 0 / dispatch; run `asyncio.gather` on enabled agents with `status == "ERROR" and cooldown_until is None` using `check_health(smoke=False)`, catching `(ValueError, OSError)`, clearing via `db.clear_cooldown(name, lease_token=self.lease_token)` strictly when `found is True and authenticated is True`.
   - Add `_record_worker_dispatch(self, worker_agent: str)` called inside `_run_task_pipeline()` right after `_reserve_llm_turn()` passes.
   - Update `_select_worker_agent()` to filter `effective_workers = [n for n in enabled if n not in self.run_excluded_workers] or enabled` and sort by `(health_rank, busy, pref_rank, dispatches, idx, name)`.
   - In `_dispatch_ready_tasks()`: store `self._last_dispatch_saw_ready = saw_ready_task` (preserving the 2-tuple `(dispatched, all_cooled)` return type) and compute `all_cooled` over `effective_workers`; in `run()`: compute `_compute_cooldown_wait()` over `effective_workers`, and right before `continue` at `swarm.py:5462-5463` check `if self._last_dispatch_saw_ready and not all_cooled and not self.active_worker_tasks: await self._sleep_interruptibly(0.5)`.
   - Update `select_verifier_agent(..., active_cli_counts=None, max_concurrent_per_cli=1)` to rank healthy cross-CLI peers by `(health_rank, tier_busy, active_count, pref_rank, idx, peer)`. Inside `_run_tier2_verifier_loop()`, compute `verifier_exclude = excluded | self.run_excluded_verifiers` when `[p for p in peer_pool if p not in verifier_exclude]` is non-empty, wait on `cli_avail_event` (bounded by `_MAX_COOLDOWN_POLL_SLICE_SEC`, checking `_is_teardown_active()`) when all eligible cross-CLI peers are saturated before binding `task.verifier_agent` or incrementing `active_cli_counts`, and update `cli_consecutive_verifier_errors` / `run_excluded_verifiers`.
3. **`src/rika/prompts.py` (`_SWARM_ORCHESTRATOR_PROTOCOL`):**
   - Update `## Planning Rules` (`L378`) to guide the Orchestrator to favor disjoint per-module test files (`tests/test_<module>.py`) for independent/new features and reserve shared test-file widening strictly for breaking changes affecting existing shared suites.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --offline pytest tests/test_swarm.py tests/test_prompts.py -v -W error --basetemp "$env:TEMP\rika_t2"`
Expected: PASS (`0` warnings, `0` failures).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/swarm.py src/rika/prompts.py tests/test_swarm.py tests/test_prompts.py
git commit -m "feat(swarm): fair least-used scheduling, load-aware verifier, circuit breakers, and disjoint test guidance"
```

---

### Task 3: Zero-Token Health Re-Probe/Reset Layer, Consolidated HTTP Routes & CLI Parity

**Files:**
- Modify: `src/rika/settings.py:474-493,635-749`
- Modify: `src/rika/ui_server.py:795-838,1214-1237,1648-1660,1829-1868`
- Modify: `src/rika/cli.py:269-440,868-941,1174-1181`
- Test: `tests/test_settings.py`, `tests/test_ui_server.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `rika.db.ReadOnlyDatabase.{is_lease_active, list_dirty_agent_names}`, `rika.db.Database.clear_cooldown`, `rika.queries.read_swarm_config`, `rika.swarm.update_swarm_config`, `rika.config.{MAX_CONCURRENT_PER_CLI_CAP, MAX_TOTAL_WORKERS_CAP}`.
- Produces:
  - `rika.settings.clear_agent_health_rows(repo_root: Path, targets: list[str] | str, *, lease_command: str = "health_check", reconcile_recovery: bool = False, preserve_active_cooldown: bool = True) -> dict[str, Any]`
  - `rika.settings.reprobe_agent_health(repo_root: Path, agent_name: str | None = None) -> dict[str, Any]`
  - HTTP `GET/POST /api/swarm/config`, `POST /api/agents/health-check`, `POST /api/agents/{agent_name}/health-check`
  - CLI `rika swarm config`, `rika doctor --reset-health`

- [ ] **Step 1: Write failing tests for `clear_agent_health_rows`, `reprobe_agent_health`, HTTP endpoints, `rika swarm config`, and `rika doctor --reset-health`**

Add tests to `tests/test_settings.py`, `tests/test_ui_server.py`, and `tests/test_cli.py`:
```python
# tests/test_settings.py
def test_reprobe_agent_health_preserves_active_cooldown_and_zero_write_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio, os
    from datetime import datetime, timedelta, timezone
    from rika.adapters import AdapterHealth
    from rika.blackboard import init_blackboard
    from rika.db import Database, LeaseError
    from rika.proc import get_process_create_time
    from rika.settings import reprobe_agent_health

    init_blackboard(tmp_path)
    db = Database(tmp_path / ".rika" / "state.sqlite")
    pid = os.getpid()
    ctime = get_process_create_time(pid)
    now = datetime.now(timezone.utc)
    past = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.lease_session("t", pid, ctime) as tok:
        db.set_agent_health("agy", "ERROR", last_error="timeout", reported_model="m1", lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, last_error="old 429", lease_token=tok)
        db.set_agent_health("claude", "RATE_LIMITED", cooldown_until=future, last_error="live 429", lease_token=tok)

    class _FakeAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def check_health(self, *, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            assert smoke is False
            return AdapterHealth(agent_name=self.name, found=True, binary_path=f"/bin/{self.name}", version="1.0", authenticated=True, detail="authenticated")

    monkeypatch.setattr("rika.settings.get_adapter", lambda name, prof, default_cooldown_sec=300: _FakeAdapter(name))
    res = anyio.run(reprobe_agent_health, tmp_path, None)
    assert res["reset_count"] == 2
    assert res["agents"]["agy"]["reset"] is True
    assert res["agents"]["codex"]["reset"] is True
    assert res["agents"]["claude"]["reset"] is False
    assert db.get_agent_health("agy")["reported_model"] == "m1"
    assert db.get_agent_health("claude")["status"] == "RATE_LIMITED"  # active cooldown preserved

    # Clean DB rows -> zero-write fast path (succeeds even while another live-PID lease is active!)
    with db.lease_session("other", pid, ctime):
        res_clean = anyio.run(reprobe_agent_health, tmp_path, "agy")
        assert res_clean["reset_count"] == 0 and res_clean["agents"]["agy"]["ok"] is True

    # Pre-probe 409 when live-PID lease active + clearable dirty row; auth=False never resets
    with db.lease_session("other", pid, ctime) as tok2:
        db.set_agent_health("agy", "ERROR", last_error="err", lease_token=tok2)
        with pytest.raises(LeaseError):
            anyio.run(reprobe_agent_health, tmp_path, "agy")

    class _UnauthAdapter:
        async def check_health(self, *, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            return AdapterHealth(agent_name="agy", found=True, binary_path="/bin/agy", version="1.0", authenticated=False, detail="auth expired")

    monkeypatch.setattr("rika.settings.get_adapter", lambda name, prof, default_cooldown_sec=300: _UnauthAdapter())
    res_fail = anyio.run(reprobe_agent_health, tmp_path, "agy")
    assert res_fail["reset_count"] == 0 and res_fail["agents"]["agy"]["ok"] is False and db.get_agent_health("agy")["status"] == "ERROR"

    with pytest.raises(ValueError, match="reserved"):
        anyio.run(reprobe_agent_health, tmp_path, "HEALTH-CHECK")
    with pytest.raises(KeyError):
        anyio.run(reprobe_agent_health, tmp_path, "missing_agent")


# tests/test_ui_server.py
def test_swarm_config_get_post_and_health_check_route_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio, httpx
    from rika.blackboard import init_blackboard
    from rika.ui_server import create_ui_app

    init_blackboard(tmp_path)
    app, _, bearer = create_ui_app(tmp_path, bound_port=43299)
    hdrs = {"Authorization": f"Bearer {bearer}", "Origin": "http://127.0.0.1:43299"}

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:43299") as client:
            g = await client.get("/api/swarm/config", headers=hdrs)
            assert g.status_code == 200 and g.headers.get("cache-control") == "no-store"
            assert g.json()["max_total_workers"] == 3 and g.json()["test_parallel"] is False

            p = await client.post("/api/swarm/config", headers=hdrs, json={"max_total_workers": 5, "max_concurrent_per_cli": 2, "test_parallel": True})
            assert p.status_code == 200 and p.json()["max_total_workers"] == 5

            bad = await client.post("/api/agents/HEALTH-CHECK", headers=hdrs, json={"enabled": False})
            assert bad.status_code == 400

            hc = await client.post("/api/agents/health-check", headers=hdrs, json={})
            assert hc.status_code == 200 and "agents" in hc.json()

            hc_one = await client.post("/api/agents/claude/health-check", headers=hdrs, json={})
            assert hc_one.status_code == 200
            hc_bad_body = await client.post("/api/agents/claude/health-check", headers=hdrs, json={"extra": 1})
            assert hc_bad_body.status_code == 400

    async def _fake_reprobe(repo: Path, agent_name: str | None = None) -> dict[str, Any]:
        return {"checked_at": "2026-12-18T00:00:00Z", "reset_count": 0, "agents": {}}

    monkeypatch.setattr("rika.settings.reprobe_agent_health", _fake_reprobe)
    anyio.run(_run)


# tests/test_cli.py
def test_cli_swarm_config_and_doctor_reset_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json as _json, os
    from typer.testing import CliRunner
    from rika.adapters import AdapterHealth
    from rika.blackboard import init_blackboard
    from rika.cli import app as cli_app
    from rika.db import Database
    from rika.proc import get_process_create_time

    init_blackboard(tmp_path)
    sub = tmp_path / "pkg"
    sub.mkdir()
    runner = CliRunner()

    # CWD == repo_root required for mutating/reset CLI commands (consistent with status --clear-cooldown)
    monkeypatch.chdir(sub)
    r_sub = runner.invoke(cli_app, ["doctor", "--reset-health"])
    assert r_sub.exit_code == 1

    monkeypatch.chdir(tmp_path)
    r1 = runner.invoke(cli_app, ["swarm", "config", "--max-workers", "4", "--max-concurrent-per-cli", "2", "--test-parallel", "--json"])
    assert r1.exit_code == 0, r1.output
    data = _json.loads(r1.output)
    assert data["max_total_workers"] == 4 and data["max_concurrent_per_cli"] == 2 and data["test_parallel"] is True

    r_bad_workers = runner.invoke(cli_app, ["swarm", "start", "Goal", "--max-workers", "7"])
    assert r_bad_workers.exit_code != 0

    db = Database(tmp_path / ".rika" / "state.sqlite")
    with db.lease_session("t", os.getpid(), get_process_create_time(os.getpid())) as tok:
        db.set_agent_health("claude", "ERROR", last_error="timeout", lease_token=tok)
        db.set_agent_health("codex", "ERROR", last_error="auth err", lease_token=tok)

    async def _fake_probes(cfg: Any, smoke: bool, smoke_timeout_sec: int = 90) -> dict[str, tuple[AdapterHealth | None, str | None]]:
        return {
            "agy": (AdapterHealth(agent_name="agy", found=True, binary_path="/bin/agy", version="1", authenticated=True, detail="ok"), None),
            "claude": (AdapterHealth(agent_name="claude", found=True, binary_path="/bin/claude", version="1", authenticated=True, detail="ok"), None),
            "codex": (AdapterHealth(agent_name="codex", found=True, binary_path="/bin/codex", version="1", authenticated=False, detail="unauth"), None),
        }

    monkeypatch.setattr("rika.cli._probe_enabled_adapters", _fake_probes)
    r2 = runner.invoke(cli_app, ["doctor", "--reset-health"])
    assert r2.exit_code == 0, r2.output
    assert "Reset health to READY" in r2.output
    assert db.get_agent_health("claude")["status"] == "READY"
    assert db.get_agent_health("codex")["status"] == "ERROR"  # auth=False not cleared
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest tests/test_settings.py -k "reprobe_agent_health" -v --basetemp "$env:TEMP\rika_t3"; uv run --offline pytest tests/test_ui_server.py -k "health_check_route_precedence" -v --basetemp "$env:TEMP\rika_t3"; uv run --offline pytest tests/test_cli.py -k "swarm_config_and_doctor_reset_health" -v --basetemp "$env:TEMP\rika_t3"`
Expected: FAIL (`AttributeError` / `404` / unknown CLI command).

- [ ] **Step 3: Implement `settings.py`, `ui_server.py`, and `cli.py`**

1. **`src/rika/settings.py`:**
   - Update `_validate_agent_update_args()` to reject `agent_name.lower() == "health-check"` with `ValueError(f"Agent name '{agent_name}' is reserved.")`.
   - Implement `clear_agent_health_rows(...)` (zero-write fast path when `reconcile_recovery=False` and `list_dirty_agent_names` is empty; unconditional `reconcile_startup_recovery` + `lease_session` when `reconcile_recovery=True`; re-check live unexpired `cooldown_until > now_utc` under lease when `preserve_active_cooldown=True`; resolve `cleared_agents` from pre-clear dirty set when `"all"`).
   - Implement `async def reprobe_agent_health(repo_root: Path, agent_name: str | None = None) -> dict[str, Any]` per Spec §3.1 (rejecting `agent_name.lower() == "health-check"` with `ValueError(f"Agent name '{agent_name}' is reserved.")`; export both functions in `__all__`).
2. **`src/rika/ui_server.py`:**
   - Update `_SwarmStartPayload.max_workers` (`le=MAX_TOTAL_WORKERS_CAP`) and `_SwarmConfigPayload` (add `max_total_workers` `1..6`, `test_parallel: bool | None = None`, updated `_validate_fields` error message).
   - Replace `/api/swarm/config` route with `Route("/api/swarm/config", swarm_config_endpoint, methods=["GET", "POST"])` (`GET` returns `queries.read_swarm_config` with `Cache-Control: no-store`).
   - Update `update_agent_endpoint` to reject `agent_name.lower() == "health-check"` (`ValueError` -> `400`).
   - Add `reprobe_all_agents_endpoint` and `reprobe_agent_endpoint` (`_EmptyPayload`), registering `Route("/api/agents/health-check", ...)` strictly **before** `Route("/api/agents/{agent_name}", ...)`.
3. **`src/rika/cli.py`:**
   - Register `"update_swarm_config": ("rika.swarm", "update_swarm_config")`, `"settings": ("rika.settings", None)`, and `"SymlinkEscapeError": ("rika.fs_safety", "SymlinkEscapeError")` in `_LAZY_EXPORTS` (`cli.py:47-95`).
   - Add `rika swarm config` (`--orchestrator`, `--verifier`, `--max-workers` `1..6`, `--max-concurrent-per-cli` `1..4`, `--test-parallel/--no-test-parallel`, `--json`) with `_reject_if_nested("swarm config")`.
   - Update `swarm start --max-workers` (`min=1, max=6`).
   - Add `--reset-health` to `doctor`: when `True`, resolve `repo_root = queries_mod.resolve_repo_root(pinned_repo=Path.cwd())` **before** loading `cfg` (requiring CWD == repo root, consistent with `status --clear-cooldown`), run probes, call `_lazy("settings").clear_agent_health_rows(repo_root, passed, lease_command="doctor", reconcile_recovery=True, preserve_active_cooldown=True)`, map `(LeaseError, QueryError, SymlinkEscapeError, sqlite3.Error, OSError)` to stderr + exit `1`.
   - Refactor `status --clear-cooldown` to delegate lease+recovery+clear to `_lazy("settings").clear_agent_health_rows(..., lease_command="status", reconcile_recovery=True, preserve_active_cooldown=False)` preserving exact output & exit semantics.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --offline pytest tests/test_settings.py tests/test_ui_server.py tests/test_cli.py -v -W error --basetemp "$env:TEMP\rika_t3"`
Expected: PASS (`0` warnings, `0` failures).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/settings.py src/rika/ui_server.py src/rika/cli.py tests/test_settings.py tests/test_ui_server.py tests/test_cli.py
git commit -m "feat(health,config): add zero-token health reprobe endpoints, doctor --reset-health, and swarm config routes/CLI"
```

---

### Task 4: Topbar Live Swarm Status, Swarm Config UI Controls & Roster Health Recovery UI

**Files:**
- Modify: `src/rika/static/index.html:64-80,200-250`
- Modify: `src/rika/static/app.js:70-105,446-455,789-842,1348-1585,3196-3465,4720-4763,5030-5255,5548-5731,5971-5984`
- Modify: `src/rika/static/styles.css` (strictly above `.hidden` at line `2048`)
- Test: `tests/test_ui_static.py` (update all 7 Node VM `fetch` mocks + add Wave 9 Task 4 Node VM assertions)

**Interfaces:**
- Consumes: `GET/POST /api/swarm/config`, `POST /api/agents/health-check`, `POST /api/agents/{name}/health-check`.
- Produces: DOM IDs `#check-health-btn`, `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `#swarm-concurrency-hint`, `.agent-reprobe-btn`, `.status-live-swarm`, JS `fetchSwarmConfig()`, `reprobeAgentHealth()`, `syncHealthButtons()`, `parseBoundedIntInput()`, `updateSwarmConcurrencyHint()`, null-safe `renderRoomState(state, swarmState)`.

- [ ] **Step 1: Update existing Node VM `fetch` mocks and write failing Task 4 tests in `tests/test_ui_static.py`**

1. Add `GET /api/swarm/config` handling (`{ ok: true, status: 200, json: async () => ({ orchestrator_agent: "agy", verifier_agent: "codex", max_concurrent_per_cli: 1, max_total_workers: 3, test_parallel: false }) }`) to Tests #1–#6 (`lines ~710, 1029, 1543, 2027, 2551, 3088`), update Test #7's existing `/api/swarm/config` handler directly at **`tests/test_ui_static.py:3691-3697`** to branch on `method === "GET"` (returning `{ orchestrator_agent: "agy", verifier_agent: "codex", max_concurrent_per_cli: 1, max_total_workers: 3, test_parallel: false }`) vs `method === "POST"` (echoing `body` + defaults), extend `tests/test_ui_static.py:4274-4276` to assert the extended `POST /api/swarm/config` fields (`max_total_workers`, `max_concurrent_per_cli`, `test_parallel`) and feedback text (`workers: 3, per-CLI: 1, parallel Tier-1: off`), and add `#swarm-max-workers`, `#swarm-per-cli-cap`, `#swarm-test-parallel`, `#check-health-btn` to `test_static_ui_assets_exist_follow_csp_and_forbid_unsafe_dom` and the Swarm Node VM stubs (`lines ~3450`).
2. Add failing Task 4 assertions (either in a dedicated Node VM test or Swarm suite section) covering:
   - Topbar `renderRoomState(null, runningSwarm)` does not throw and renders `"SWARM RUNNING"` / `"SWARM PAUSING"`, reverting to `room.status` when `COMPLETED`.
   - `DOMContentLoaded` race (`fetchSwarmConfig` resolving before `fetchState` renders `lastSwarmConfig` roles accurately without overwriting with `names[0]`/`names[1]`, and `silent: true` keeps `#action-feedback` `.hidden`).
   - Strict `/^\d+$/` `parseBoundedIntInput()` rejects `0`, `7`, `1.5`, `3e0`, user-cleared empty input with `"err"` feedback (no POST), while `legacy_unchanged` lets user save `test_parallel: true` cleanly; `#swarm-concurrency-hint` displays segmented wording.
   - `#check-health-btn` & `.agent-reprobe-btn` (`collectByTag(agyLi, "button")[0]` stays `"Configure"`, `Re-probe` visible on `ERROR`/`last_error` without active `cooldown_until`, mutual exclusion with `saveBtn`/`#swarm-config-btn`/`lease_active`, `POST /api/agents/health-check` & `POST /api/agents/<name>/health-check`).

- [ ] **Step 2: Run `tests/test_ui_static.py` to verify Task 4 checks fail**

Run: `uv run --offline pytest tests/test_ui_static.py -v --basetemp "$env:TEMP\rika_t4"`
Expected: FAIL on missing `#check-health-btn`, `#swarm-max-workers`, `SWARM RUNNING`, etc.

- [ ] **Step 3: Implement Task 4 in `index.html`, `app.js`, and `styles.css`**

1. **`index.html`:** Add `#check-health-btn` in `.roster-controls`; rename `#swarm-config-btn` text to `Save Swarm Config`; add `.swarm-composer-config-row` with `#swarm-max-workers` (`1..6`, `3`), `#swarm-per-cli-cap` (`1..4`, `1`), `#swarm-test-parallel`, and `#swarm-concurrency-hint.hidden`.
2. **`app.js`:**
   - Update `renderRoomState(state, swarmState)` (called from both `applySnapshot` and `applySwarmState`) with `if (state && typeof state === "object")` guard and `SWARM RUNNING`/`SWARM PAUSING` + `.status-live-swarm`.
   - Implement `fetchSwarmConfig({ silent: true })`, `swarmConfigDirty`, `swarmConfigInFlight`, `renderSwarmRoleSelects` `lastSwarmConfig` hydration, `parseBoundedIntInput` (`/^\d+$/`, `legacy_unchanged`), `updateSwarmConcurrencyHint()`, `#swarm-config-btn` + `#swarm-form` handlers, and `formatActionFeedback("/api/swarm/config", ...)`.
   - Implement `healthCheckInFlight`, `reprobingAgents`, `syncHealthButtons()`, `syncEditorButtons()` (disable `saveBtn` during `healthCheckInFlight || Boolean(reprobingAgents[name])`, and call `syncHealthButtons()` inside `saveAgentConfig()`/`syncEditorButtons()`), `buildAgentRow`/`updateAgentRow` appending `reprobeBtn` **after** `configureBtn`, `reprobeAgentHealth()` (`try ... finally` resetting `reprobingAgents`/`healthCheckInFlight`, calling `syncHealthButtons()`, and re-syncing open editors' `saveBtn`), and `evaluateSwarmButton()` `healthCheckInFlight`/`swarmConfigInFlight` locks.
   - Call `fetchSwarmConfig({ silent: true })` on `DOMContentLoaded` and `#refresh-state-btn`.
3. **`styles.css`:** Style `.status-live-swarm`, `.swarm-composer-config-row`, `.input-num`, `.swarm-concurrency-hint`, `.agent-reprobe-btn` strictly before `.hidden { display: none; }`.

- [ ] **Step 4: Run `tests/test_ui_static.py` to verify all pass**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error --basetemp "$env:TEMP\rika_t4"`
Expected: PASS (`0` warnings, `0` failures).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/static/index.html src/rika/static/app.js src/rika/static/styles.css tests/test_ui_static.py
git commit -m "feat(ui): add live topbar swarm status, concurrency config controls, and zero-token health recovery buttons"
```

---

### Task 5: Fixed Slot Bay, Single-Owner Verifier, Live Orchestrator Monitoring, SSE Replay/Fault Fidelity & Expressive Role-Locked Bot Choreography

**Files:**
- Modify: `src/rika/static/app.js:34-55,2043-2080,2182-2395,3267-3380,3708-4224,4776-4851`
- Modify: `src/rika/static/styles.css:850-1226,1535-1690,1879-1964` (strictly before `.hidden`)
- Test: `tests/test_ui_static.py` (update lines `4369-4370` + add Task 5 choreography/bay/replay/fault/caption tests)

**Interfaces:**
- Consumes: `swarmState`, `lastSwarmConfig`, SSE `stream` / `swarm` / `snapshot` events.
- Produces: Fixed Slot Bay (`topoKey = runId|slotCount`), sanitized `sessionStorage` slot affinity, open-attempt predicate (`!att.finished_at && String(att.outcome || "").toUpperCase() === "RUNNING"`), `VERIFYING` worker `handoff` pose (`data-bot-role="worker"`, `data-bot-state="handoff"`), single-owner `VERIFIER & BRANCH` (`verQueueBadge`), live `ORCHESTRATOR` `monitoring` + `settledReason` fault preservation, `formatActivityCaption(rawDetail, activity, role)`, role-locked `resolveChibiBotState(activity, role)`, and pure-DOM distinct role chassis retaining all 16 Wave 8 SVG classes.

- [ ] **Step 1: Update `tests/test_ui_static.py:4369-4370` and write failing Task 5 tests**

1. Update lines `4369-4370` in `tests/test_ui_static.py` to assert `afterWorkerCard.getAttribute("data-bot-role") === "worker"`, `data-bot-state === "handoff"`, `data-bot-active === "false"`, and `"Handed off"` text on `.swarm-worker-card`, while `.swarm-node-verifier` owns `data-bot-role === "verifier"` and `data-bot-state === "verifying"`.
2. Add failing Node VM + CSS static contract tests verifying:
   - Fixed Slot Bay renders `slotCount` bays (`IDLE` / `RUNNING` / `VERIFYING` handoff / `DONE` / `FAULT` gated by `!isLiveRun`), `data-task-id` is set on active slots and removed on empty slots, `sessionStorage` slot map ignores corrupted/duplicate entries and preserves slot identity across `RUNNING -> VERIFYING` with identical `<svg>` DOM nodes.
   - Multiple `VERIFYING` tasks pick primary task by active `liveVerEntry` then earliest open attempt (`!att.finished_at && outcome === "RUNNING"`), displaying `verQueueBadge` `"#id active (+N queued)"`.
   - Live `ORCHESTRATOR` transitions to `monitoring` (`"Monitoring cycle N (X coding, Y verifying)"` or `"Pausing after active batch..."`) when `isReplay && isTerminal` settles Cycle 0 `thinking`, when >200-line SSE replay evicts orchestrator logs (`rec == null`), and preserves `settledReason === "fault"` across failover until a non-fault event supersedes it.
   - `resolveChibiBotState(activity, role)` locks `worker` `thinking`/`reading`/`coding` -> `"coding"`, `verifier` all 5 active states -> `"verifying"`, `orchestrator` all 5 -> `"thinking"`, while faults -> `"fault"`.
   - `formatActivityCaption()` normalizes all raw tools & generic adapter strings per role with empty-detail fallback.
   - All 16 Wave 8 SVG classes, `--rika-delay`, `0 <defs>`, compositor-only `@keyframes >= 0.5s`, and `.hidden` last rule remain intact alongside the new role chassis elements and CSS classes.

- [ ] **Step 2: Run `tests/test_ui_static.py` to verify Task 5 tests fail**

Run: `uv run --offline pytest tests/test_ui_static.py -v --basetemp "$env:TEMP\rika_t5"`
Expected: FAIL on `data-bot-role === "worker"`, `handoff`, `monitoring`, `formatActivityCaption`, etc.

- [ ] **Step 3: Implement Task 5 in `src/rika/static/app.js` and `src/rika/static/styles.css`**

1. **`src/rika/static/app.js`:**
   - Implement `formatActivityCaption(rawDetail, activity, role)` covering all read/edit/exec/MCP/reasoning/generic keys across `worker`, `verifier`, `orchestrator`, `council`, with fallback `String(activity || "").trim() || "idle"`.
   - Update `resolveChibiBotState(activity, role = "council")` for role-locked pose stabilization + `"handoff"` and `"monitoring"`.
   - Update `handleStreamTelemetry()` and `reconcileSwarmActivityWithState()` with `settledReason: "done" | "fault" | null`, `isReplay && isTerminal` settling for allowed/existing records, deletion of prior `swarmActivity` entries for `(roleKey, taskIdNum)` whenever a non-fault active telemetry event arrives (evicting stale `settledReason === "fault"` entries on failover success), and `settledReason === "fault"` preservation across failover peer transitions (`findActiveOrchestratorTelemetryAgent`, `findLiveVerifierEntry`).
   - Implement sanitized `assignSwarmSlots(runId, activeTasks, attempts, slotCount)` guarding `typeof sessionStorage !== "undefined"` inside `try/catch` (`rika.swarmSlots.<runId>`, also adding a `sessionStorage` stub in the Task 5 Node VM test) and ordering unassigned tasks by earliest open attempt (`!att.finished_at && String(att.outcome || "").toUpperCase() === "RUNNING"`).
   - Update `renderSwarmTopology()` & `updateSwarmWorkerCard()` to Fixed Slot Bay (`topoKey = runId|slotCount`), worker `handoff` vs empty-slot (`!isLiveRun && stalledCount > 0`) vs single-owner `VERIFIER & BRANCH` (`verQueueBadge`), and live `ORCHESTRATOR` `monitoring` (including `rec == null` 200-line eviction fallback).
   - Enhance `buildChibiBotSvg()` with distinct Commander, Forge Mech, Aegis Inspector, and Scholar chassis/props + `.chibi-monitor-visor` + `.chibi-handoff-visor` while retaining **all 16** existing Wave 8 SVG/layer classes (`0` `<defs>`).
2. **`src/rika/static/styles.css`:**
   - Add role chassis styles, `.chibi-monitor-visor`, `.chibi-handoff-visor`, `.swarm-worker-card.is-handoff`, `.swarm-worker-card.is-empty-slot`, `.swarm-queue-badge`, and high-amplitude compositor-only `@keyframes` (`transform`/`opacity` properties ONLY, never `stroke-width` or `filter`, with every `animation:` declaration placed inside `@media (prefers-reduced-motion: no-preference)` and `>= 0.5s` duration per `tests/test_ui_static.py:2868-2900`), keeping all `display:` declarations strictly **before** `.hidden { display: none; }` and retaining all existing `--rika-delay` and `body.motion-paused .rika-anim` rules intact.

- [ ] **Step 4: Run `tests/test_ui_static.py` to verify all pass**

Run: `uv run --offline pytest tests/test_ui_static.py -v -W error --basetemp "$env:TEMP\rika_t5"`
Expected: PASS (`0` warnings, `0` failures).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/static/app.js src/rika/static/styles.css tests/test_ui_static.py
git commit -m "feat(ui): fixed slot bay, single-owner verifier, live orchestrator monitoring, and expressive role-locked bot choreography"
```

---

### Task 6: Architecture Spec Rev 1.7, Docs, Version Bump `0.7.0` & Full Offline Verification

**Files:**
- Modify: `docs/designs/RIKA_ARCHITECTURE_SPEC.md:1-45,312-355`
- Modify: `src/rika/skills/rika/SKILL.md`
- Modify: `README.md`
- Modify: `docs/ROADMAP.md`
- Modify: `pyproject.toml`, `src/rika/__init__.py`, `uv.lock`
- Test: `tests/test_packaging.py`

**Interfaces:**
- Consumes: Final implemented CLI, HTTP, config, and UI behaviors from Tasks 1–5.
- Produces: Rev 1.7 spec documentation, `0.7.0` package version, updated `SKILL.md` & `README.md`, and verified offline wheel + test suite.

- [ ] **Step 1: Update `tests/test_packaging.py` for Wave 9 CLI docs and `0.7.0` metadata**

Append `test_wave9_docs_and_version()` to `tests/test_packaging.py`:
```python
def test_wave9_docs_and_version() -> None:
    import rika

    assert rika.__version__ == "0.7.0"
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    skill_text = (REPO_ROOT / "src" / "rika" / "skills" / "rika" / "SKILL.md").read_text(encoding="utf-8")
    assert "rika swarm config" in readme_text and "--reset-health" in readme_text
    assert "rika swarm config" in skill_text and "--reset-health" in skill_text
```

Run: `uv run --offline pytest tests/test_packaging.py::test_wave9_docs_and_version -v --basetemp "$env:TEMP\rika_t6"`
Expected: FAIL (`AssertionError: assert '0.6.0' == '0.7.0'`).

- [ ] **Step 2: Update `RIKA_ARCHITECTURE_SPEC.md` (Rev 1.7), `SKILL.md`, `README.md`, `docs/ROADMAP.md`, and bump version `0.6.0 -> 0.7.0`**

1. Bump `version = "0.7.0"` in `pyproject.toml` and `__version__ = "0.7.0"` in `src/rika/__init__.py`; refresh `uv.lock` cleanly (`uv lock --offline`).
2. Update `docs/designs/RIKA_ARCHITECTURE_SPEC.md` to Rev 1.7 summarizing Wave 9 scheduling, health recovery, Swarm config endpoints/CLI, Fixed Slot Bay, and role-locked choreography.
3. Update `src/rika/skills/rika/SKILL.md` (`< 500` lines, documenting `rika swarm config` and `rika doctor --reset-health`) and `README.md` / `docs/ROADMAP.md`.

- [ ] **Step 3: Run full offline verification suite, CI-env CLI tests, lock check, and wheel build**

Run (PowerShell 5.1):
```powershell
uv lock --check --offline; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv build --wheel --offline --out-dir "$env:TEMP\rika_wheel_w9"; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$env:FORCE_COLOR="1"; $env:GITHUB_ACTIONS="true"; uv run --offline pytest tests/test_cli.py -v -W error --basetemp "$env:TEMP\rika_ci"; Remove-Item Env:FORCE_COLOR, Env:GITHUB_ACTIONS; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --offline pytest -v -W error --basetemp "$env:TEMP\rika_full"
```
Expected: `uv lock --check --offline` exits `0`, wheel builds cleanly with `0.7.0` metadata and `7` runtime deps, CI-env `tests/test_cli.py` passes, and full `-W error` test suite passes with `0` warnings and `0` failures.

- [ ] **Step 4: Commit**

```powershell
git add pyproject.toml src/rika/__init__.py uv.lock docs/designs/RIKA_ARCHITECTURE_SPEC.md src/rika/skills/rika/SKILL.md README.md docs/ROADMAP.md tests/test_packaging.py
git commit -m "docs(release): update Spec Rev 1.7, SKILL.md, README, ROADMAP, and bump version to 0.7.0"
```
