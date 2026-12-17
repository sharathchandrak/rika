# Wave 8 (`v0.6.0`) Implementation Plan — Scoped Empirical Domain Memory, DAG Handoffs, Out-of-Scope Tier-1 Escalation & Chibi Mecha Workshop Bots

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Wave 8 (`v0.6.0`) of Project Rika: verification-gated SQLite `domain_memories` + atomic `.rika/MEMORY.md` mirror + path-scoped prompt injection + lazy `rika memory` CLI, two-phase async/bounded Swarm git merge + deterministic `handoff_md` / `merged_base_commit` DAG handoffs + DB-first `0.5s`-budgeted teardown SLA, pre-truncation Step-A/Step-B `[SCOPE_ESCALATION]` recovery + centralized remediation resets, and pure-DOM Chibi Mecha Workshop Bots (`Option A`) paired with all 7 live-test UI/telemetry fixes (`agy` 6-tuple deltas, line-buffered `StreamingSecretRedactor`, coalescing SSE console, synchronized stage phase, external-lease lockout, consistent SSE bundle, `"Attention"` queue rail, and updated Verifier protocol).

**Architecture:** Extend SQLite WAL additively (`domain_memories`, nullable `swarm_tasks.{handoff_md, merged_base_commit}`, `swarm_tasks.remediated_after_attempt_no`, `swarm_task_attempts.tier1_failures_json`, `swarm_runs.scope_grace_used`) while leaving `rooms`, `events`, `decisions`, `agent_sessions`, `swarm_controls`, `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), and the `5`-tool read-only `rika mcp` contract untouched. Isolate empirical domain memory projection, path-scoped prompt selection, diff symbol extraction, and zero-LLM Channel A/B merge harvesting in `src/rika/memory.py`, gated strictly on `final_tier1_status == "PASSED"`. Split `_atomic_merge_under_lock` into cancellable async Phase 1 + zero-`await` sync Phase 2 SQLite commit/rollback inside `finalize_swarm_task_merge`, enforce DB-first `cancel`/`abort` recovery with `0.25s`-bounded teardown slices inside a single `0.40s` shared teardown deadline started at `runtime.run()` `finally:`, validate working-tree & staged-index security strictly before OOS checks, line-buffer streaming deltas across chunk boundaries with 3-field `StreamingSecretRedactor`, and render reactive `viewBox="0 0 180 140"` Chibi bots via keyed in-place DOM reconciliation inside the existing `6`-tab vanilla cockpit.

**Tech Stack:** Python `>=3.14` (`uv --offline`), stdlib (`asyncio`, `functools`, `hashlib`, `inspect`, `json`, `os`, `re`, `sqlite3`, `subprocess`, `time`, `typing`), `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `typer>=0.29.3`, `starlette>=1.10.0`, `uvicorn>=0.40.0`, `anyio>=4.16.0`, `psutil>=7.2.2`, `mcp>=1.26.0`, `pytest>=9.2.0`, `httpx>=0.29.0`, vanilla HTML5 / CSS3 / SVG / ES6 (`src/rika/static/`). Zero new Python runtime dependencies and zero Node/Vite frontend build pipelines.

**Spec:** [2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md](../specs/2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md) (`Audited v17`, user-approved), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md), [LIFECYCLE_GATES.md](../../LIFECYCLE_GATES.md).

---

## Global Constraints

1. **Zero new runtime dependencies & offline reproducibility:** Python `>=3.14`, `uv --offline`, zero new packages added to `pyproject.toml`, zero local LLMs/embeddings, zero extra LLM calls, and zero Node/Vite frontend build pipelines.
2. **Windows 11 + PowerShell 5.1 & POSIX parity:** In PowerShell 5.1 commands use `;` and `$LASTEXITCODE` (never `&&` or `||`), route pytest `--basetemp` and wheel `--out-dir` to `$env:TEMP\...`, invoke official vendor CLIs (`agy`, `codex`, `claude`) without `shell=True`, and run all subprocess prompts over `stdin`.
3. **Preserved external & read-only contracts:** Keep `rooms`, `events`, `decisions`, `agent_sessions`, and `swarm_controls` schemas untouched; preserve `collect_room_state()` (`12` keys), `read_swarm_state()` (`5` keys), `6` UI `role="tab"` tabs (no 7th `Memory` tab or `/api/memory*` endpoints), and the `5`-tool read-only `rika mcp` server; preserve `v0.4`/`v0.5` `?mode=ro` SQLite reader compatibility. Do **NOT** initialize `.ai-context/` (`ai-wrap`).
4. **Verification-gated memory & strict authority boundary:** `decisions` -> `.rika/DECISIONS.md` (`rika lock`) remains the sole human-curated rules tier; `domain_memories` (`<= 40` rows per room, `invariant <= 24`, reserving `16` `convention` slots) populates **only** on `final_tier1_status == "PASSED"` Swarm merges (`NONE_CONFIGURED` never harvests), never invalidates `agent_sessions` or resumed Critique KV caches (`is_resumed=True` omits `repo_memory`), and never injects volatile telemetry into prompts.
5. **Security, CSP & accessibility invariants:** Strictly enforce `127.0.0.1`, `Host`, `/auth` + bearer auth, `Origin`/`Sec-Fetch-Site: same-origin` CSRF, `default-src 'self'` CSP, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval(`/`.style.`/`style=`/`on*=`, zero SVG `<defs>` IDs, ALL CSS `display:` rules strictly before `.hidden { display: none; }`, compositor-only `@keyframes` (`transform`/`opacity`, `>= 0.5s`, `--rika-delay`, `body.motion-paused .rika-anim`), and symlink containment across `.rika/`, `.gitignore`, worktrees, and Channel B test reads.
6. **Fresh command verification before completion:** Run `uv run --offline pytest -v -W error` (`0` warnings, `0` skips) and check `docs/LIFECYCLE_GATES.md` boundary gates (`egm-drift-report`, `requesting-code-review`, SonarQube MCP, live 2-run Expression-Evaluator dogfood + Chrome DevTools E2E, wheel build) before release.

## Review Focus

1. **Pre-WAL / transactional lease safety & symlink containment:** Symlinked `.gitignore`, symlinked `.rika/*`, uninitialized `0`-byte DB files, or pre-WAL/unleased DDL writes (`init_schema`, `ensure_default_room`, `init_blackboard`) could bypass or corrupt an active live-PID `"swarm"` / `"council"` lease or follow symlinked Channel B test files outside `integration_wt` -> pinned in Task 1 (`tests/test_db.py::test_pre_wal_and_transactional_lease_guards`, `tests/test_blackboard.py::test_init_blackboard_containment_preflight_and_gitignore_symlink`) and Task 2 (`tests/test_memory.py::test_channel_a_and_b_harvesting_containment_and_selection`).
2. **Two-phase merge atomicity & `0.5s` `ui_server` coordinator-abort teardown SLA:** Mid-merge cancellation, lost lease after `git merge --ff-only`, blocking `git` calls on the event loop, `CANCELLED` runs excluded by `_RECOVERABLE_RUN_STATUSES`, or exceeding `ui_server`'s `0.5s` abort budget across `runtime.run()` `finally:` + `_reap_active_swarm_subprocesses` could orphan uncommitted worktrees or hang shutdown -> pinned in Task 3 (`tests/test_swarm_git.py::test_two_phase_merge_rollback_and_post_commit_guard`, `tests/test_swarm.py::test_abort_teardown_sla_cancel_db_first_and_handoff_replay`).
3. **Security-before-OOS diff validation & Step-A/Step-B `[SCOPE_ESCALATION]` state machine:** Pre-staged `120000`/`160000` symlinks or `.rika`/`.git` paths outside `allowed_paths`, stale `tier1_failures_json` lookback across remediation boundaries, or missing `[SCOPE_ESCALATION]` prefixes truncated before `1500`-char `last_feedback` could either allow unsafe diffs to disguise as OOS escalation or silently burn all retries -> pinned in Task 4 (`tests/test_swarm_git.py::test_validate_staged_index_checks_security_before_oos_and_exempts_ignored`, `tests/test_swarm.py::test_step_a_step_b_scope_escalation_grace_cycle_and_live_verifier_agent_reset`).
4. **Cross-chunk & unclosed-PEM secret redaction in `blackboard.StreamingSecretRedactor`:** Tokens split across chunks (`sk-` + `...`), `> 80`-char `.env` / Bearer secrets straddling `64 KiB` lines, trailing `"-----BEGIN"` split openers, unclosed PEM keys on `flush()`, or `\r\n` newline leakage across `_discard_until_newline` could leak unredacted secrets in live SSE telemetry -> pinned in Task 5 (`tests/test_blackboard.py::test_streaming_secret_redactor_boundaries_and_unclosed_pem`, `tests/test_adapters.py::test_agy_6tuple_deltas_normalized_captions_and_preserved_result_text`).
5. **In-place Chibi SVG reconciliation without mid-turn DOM teardown or stale verifier attribution:** Rebuilding SVG DOM on `RUNNING -> VERIFYING` / counter ticks breaks active animations; failing to persist or `try/finally` reset `verifier_agent` during peer failover misrenders the Verifier Chibi bot; mismatched SSE polling vs `appendStreamLine` key boundaries merges wrong agent chunks -> pinned in Task 4 (`tests/test_swarm.py::test_step_a_step_b_scope_escalation_grace_cycle_and_live_verifier_agent_reset`), Task 5 (`tests/test_ui_server.py::test_sse_consistent_bundle_causality_order_and_delta_coercion`), and Task 6 (`tests/test_ui_static.py`).

---

## File Structure

| File | Responsibility in Wave 8 |
| :--- | :--- |
| `src/rika/config.py` | Add `MemoryConfig` (`enabled: bool = True`), add `BudgetConfig.{memory_max_chars, handoff_total_max_chars}`, wire `memory` onto `RikaConfig`, emit defaults in `write_default_config()`. |
| `src/rika/compiler.py` | Add `sanitize_untrusted_text(text, *, max_chars=None)` neutralizing Markdown structural breakout tokens before `_sanitize_payload`, collapsing whitespace, and stripping truncated `<rika_*`/`<!--` fragments. |
| `src/rika/swarm_schemas.py` | Reject backticks in `_normalize_single_rel_path()`, keep `_GLOB_CHARS` check in `validate_allowed_paths()`, enforce `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$` on `task_key`. |
| `src/rika/db.py` | Add `domain_memories`, nullable `swarm_tasks.{handoff_md, merged_base_commit, remediated_after_attempt_no}`, `swarm_task_attempts.tier1_failures_json`, `swarm_runs.scope_grace_used`; shared `_is_lease_active_conn` using `_is_lease_row_live`, `ReadOnlyDatabase.{is_lease_active, list_domain_memories}`, `_write_tx(reject_if_leased, auto_migrate)`, `upsert_domain_memory`, `clear_domain_memories`, `finalize_swarm_task_merge`, centralized `verifier_agent`/`cross_cli_verified` clearing, Rule 1/Rule 2 remediation, `?mode=ro` backward compatibility. |
| `src/rika/blackboard.py` | Add `_assert_contained_gitignore`, full `.rika/*` containment + pre-WAL lease check in `init_blackboard()`, and `StreamingSecretRedactor` (`_buf`, `_in_pem`, `_discard_until_newline`, `_redact_non_pem_segment`). |
| `src/rika/memory.py` *(new)* | Scoped empirical domain memory engine: capacity/prompt constants, `.rika/MEMORY.md` projection/atomic sync, path-scoped prompt selection (`load_prompt_memory`), zero-LLM Channel A/B merge harvesting (`harvest_merge_memories`), and diff symbol/handoff compilation (`extract_diff_summary_and_symbols`, `compile_task_handoff_md`). |
| `src/rika/worktrees.py` | Add `diff_tree_status_paths`, `timeout` on `run_git`, signature-guarded `git_timeout` on `remove_worktree_entry`, cancellable `run_git_async` via `proc.run_subprocess`, and `on_step_output` on `run_single_check_step`/`run_verification_checks`. |
| `src/rika/prompts.py` | Add `repo_memory` & `task_handoff` untrusted roles, shared `_UNTRUSTED_DATA_RULE` across all 6 protocols, cache-safe `repo_memory` & `task_handoff` injections, sanitized Swarm task metadata, plus Orchestrator coupled-test and Verifier no-shell protocol updates. |
| `src/rika/orchestrator.py` & `src/rika/bakeoff.py` | Pass `load_prompt_memory(repo_root, cfg, db=db)` on fresh discussion rounds and bake-off runs without touching `.rika/MEMORY.md` or `_IsolatedRetryWorkspace`. |
| `src/rika/queries.py` | Refactor shared `_collect_room_state_in_snapshot` / `_read_swarm_state_in_snapshot`; keep `collect_room_state()` (`12` keys) & `read_swarm_state()` (`5` keys) invariant; add `read_memory_state()`, `_read_consistent_ui_bundle()`, and `command == "swarm"` + independent `sqlite_master` `rounds` check in `check_swarm_phase_compatibility`. |
| `src/rika/swarm.py` | Two-phase `_atomic_merge_under_lock`, `WorktreeOpError -> SwarmError` translation vs best-effort cleanup swallowing, DB-first `_apply_cancel_to_db` + shared `0.40s` / `0.25s`-bounded teardown SLA, DAG `handoff_md` replay, `parse_tier1_failures` + security-first diff validation (working-tree & staged-index security strictly before OOS), Step-A/Step-B `[SCOPE_ESCALATION]` & `scope_grace_used`, Step-B `RUNNING` -> Step-C `VERIFYING` + live `verifier_agent` lifecycle, `prepare_swarm_start` phase/`ERROR` checks. |
| `src/rika/adapters/{base,agy}.py` | Add `StreamEvent.delta: bool = False`, 6-tuple `on_stdout_stream_events`, `StreamingSecretRedactor` wiring in `run_turn()`, and clean `agy` status/result captions preserving raw `ev.text`. |
| `src/rika/cli.py` | Route `init()` via `_run_cli_action`, lazy `_HANDLED_ERROR_SPECS` for `sqlite3.Error`/`QueryError`, and lazy `rika memory list|clear` commands. |
| `src/rika/ui_server.py` | Coerce `delta` in `_redact_stream_line`; poll `_read_consistent_ui_bundle` on every SSE tick and before live stream batches with causality order `swarm -> snapshot -> stream` and one-shot `run: null` reset emit. |
| `src/rika/static/{index.html,styles.css,app.js}` | Pure-DOM `viewBox="0 0 180 140"` Chibi Mecha Workshop Bots (`Option A`) reconciled in-place via `_topoRefs`, `appendStreamLine` delta coalescing, `resolveActiveStagePhase`, external-lease `evaluateSwarmButton` lockout, and `"Attention"` queue rail/arc (both HTML & `syncQueueFilterChips()`). |
| `pyproject.toml`, `src/rika/__init__.py`, `src/rika/skills/rika/SKILL.md`, `README.md`, `ROADMAP.md`, `docs/*` | Version bump `0.5.0 -> 0.6.0`, documentation updates (`RIKA_ARCHITECTURE_SPEC.md` Rev 1.6, `CHECKPOINTS.md`), and verification gates. |

---

### Task 1: Config, Sanitizer, Path Backtick Validation, SQLite `domain_memories` & Lease/Containment Preflight

**Files:**
- Modify: `src/rika/config.py:79-225`
- Modify: `src/rika/compiler.py:95-160`
- Modify: `src/rika/swarm_schemas.py:56-104,167-230`
- Modify: `src/rika/db.py:20-560,720-955,1070-1300,2451-2593`
- Modify: `src/rika/blackboard.py:123-147,309-351`
- Modify: `src/rika/cli.py:90-105,245-270,535-560`
- Test: `tests/test_config.py`, `tests/test_compiler.py`, `tests/test_swarm_schemas.py`, `tests/test_db.py`, `tests/test_blackboard.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `rika.fs_safety.{assert_contained_dir, assert_contained_file, atomic_write_text}`, `rika.blackboard.redact_secrets`, `rika.proc.get_process_create_time`.
- Produces:
  - `rika.config.MemoryConfig(BaseModel)` (`enabled: bool = True`, `extra="forbid"`), `RikaConfig.memory: MemoryConfig`, `BudgetConfig.memory_max_chars: int = 3500`, `BudgetConfig.handoff_total_max_chars: int = 3000`.
  - `rika.compiler.sanitize_untrusted_text(text: str, *, max_chars: int | None = None) -> str`.
  - `rika.swarm_schemas._normalize_single_rel_path()` rejecting `` ` ``; `SwarmPlanTask.key` and `SwarmTaskUpdate.task_key` matching `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$`.
  - `rika.db.ReadOnlyDatabase.is_lease_active(room_id: str = "default", now_utc: datetime | None = None) -> bool`, `ReadOnlyDatabase.list_domain_memories(kind: Literal["convention", "invariant"] | None = None, room_id: str = "default") -> list[dict[str, Any]]`.
  - `rika.db.Database._write_tx(..., reject_if_leased: bool = False, auto_migrate: bool = True)`, `Database.upsert_domain_memory(*, kind: Literal["convention", "invariant"], title: str, body: str, path_prefixes: list[str], source_ref: str = "", lease_token: str, room_id: str = "default") -> int`, `Database.clear_domain_memories(*, memory_id: int | None = None, lease_token: str, room_id: str = "default") -> int`.
  - `rika.blackboard._assert_contained_gitignore(repo_root: Path) -> Path`.

- [ ] **Step 1: Write failing tests for config, sanitizer, schema validation, SQLite `domain_memories`, lease guards, containment preflight, and `cli.py:init()` error handling**

Append to `tests/test_config.py`, `tests/test_compiler.py`, `tests/test_swarm_schemas.py`, `tests/test_db.py`, `tests/test_blackboard.py`, and `tests/test_cli.py`:
```python
# tests/test_config.py
def test_memory_config_defaults_and_backward_compatible_toml(tmp_path: Path) -> None:
    from rika.config import RikaConfig, load_config, write_default_config

    cfg = RikaConfig()
    assert cfg.memory.enabled is True
    assert cfg.budgets.memory_max_chars == 3500
    assert cfg.budgets.handoff_total_max_chars == 3000

    rika_dir = tmp_path / ".rika"
    rika_dir.mkdir()
    write_default_config(rika_dir)
    loaded = load_config(rika_dir)
    assert loaded.memory.enabled is True
    assert loaded.budgets.memory_max_chars == 3500
    assert loaded.budgets.handoff_total_max_chars == 3000

    # Legacy config.toml without [memory] or new budget keys still loads cleanly
    (rika_dir / "config.toml").write_text("[room]\nmin_quorum = 2\n", encoding="utf-8")
    legacy = load_config(rika_dir)
    assert legacy.memory.enabled is True
    assert legacy.budgets.memory_max_chars == 3500
    assert legacy.budgets.handoff_total_max_chars == 3000


# tests/test_compiler.py
def test_sanitize_untrusted_text_neutralizes_markdown_and_truncated_tags() -> None:
    from rika.compiler import sanitize_untrusted_text

    raw = (
        "# Heading\n"
        "> blockquote\n"
        "- bullet\n"
        "1. ordered\n"
        "Setext\n===\n---\n"
        "```python\nAuthorization: Bearer sk-1234567890abcdef\n```\n"
        "~~~\n</rika_untrusted_data><!-- x -->"
    )
    cleaned = sanitize_untrusted_text(raw)
    assert "\n" not in cleaned
    assert "\r" not in cleaned
    assert "```" not in cleaned
    assert "~~~" not in cleaned
    assert "sk-1234567890abcdef" not in cleaned
    assert "</rika_untrusted_data" not in cleaned
    assert "<!--" not in cleaned
    assert not cleaned.startswith("#")

    # Truncation mid-tag strips partial <rika_* / <!-- tail
    truncated = sanitize_untrusted_text(("a" * 30) + "<rika_untrusted_data", max_chars=38)
    assert len(truncated) <= 38
    assert "<rika_" not in truncated


# tests/test_swarm_schemas.py
def test_backtick_rejected_and_bracketed_routes_allowed_and_task_key_pattern() -> None:
    from pydantic import ValidationError
    from rika.swarm_schemas import (
        SwarmPlanTask,
        SwarmSchemaError,
        SwarmTaskUpdate,
        _normalize_single_rel_path,
        validate_allowed_paths,
    )

    assert _normalize_single_rel_path("src/app/`id`/page.tsx") is None
    with pytest.raises(SwarmSchemaError):
        validate_allowed_paths(["src/`bad`"])
    with pytest.raises(SwarmSchemaError, match="Glob"):
        validate_allowed_paths(["src/app/[id]/page.tsx"])
    assert _normalize_single_rel_path("src/app/[id]/page.tsx") == "src/app/[id]/page.tsx"

    with pytest.raises(ValidationError):
        SwarmPlanTask(key="bad key with space", title="T", allowed_paths=["src"])
    with pytest.raises(ValidationError):
        SwarmTaskUpdate(task_key="bad/slash", status="QUEUED")
    ok = SwarmPlanTask(key="task_1.v2:core-a", title="T", allowed_paths=["src"])
    assert ok.key == "task_1.v2:core-a"


# tests/test_db.py
def test_domain_memories_schema_upsert_eviction_and_ro_compatibility(tmp_path: Path) -> None:
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    legacy_path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(legacy_path) as conn:
        conn.execute(
            "CREATE TABLE rooms (id TEXT PRIMARY KEY, name TEXT, phase TEXT, status TEXT, "
            "current_round INTEGER, decisions_rev INTEGER, created_at TEXT, updated_at TEXT)"
        )
    ro_legacy = ReadOnlyDatabase(legacy_path)
    assert ro_legacy.list_domain_memories() == []
    assert ro_legacy.is_lease_active() is False
    assert ReadOnlyDatabase(tmp_path / "missing.sqlite").is_lease_active() is False

    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_session(
        "codex", cli_session_id="sess-1", last_seen_seq=0, turn_count=1,
        decisions_rev=0, cwd=str(tmp_path), last_turn_status="OK",
        last_turn_at="2026-12-17T12:00:00Z", lease_token=token,
    )

    with pytest.raises(ValueError):
        db.upsert_domain_memory(
            kind="convention",
            title="sk-1234567890abcdef",
            body="still invalid because title redacted to [REDACTED]",
            path_prefixes=["src"],
            lease_token=token,
        )

    mem_id_1 = db.upsert_domain_memory(
        kind="convention",
        title="Add src/ to sys.path in pytest",
        body="Use tests/conftest.py to add src/ cleanly.",
        path_prefixes=["tests", "src/"],
        source_ref="swarm:r1:t1",
        lease_token=token,
    )
    mem_id_2 = db.upsert_domain_memory(
        kind="convention",
        title="  Add   src/ to  sys.path in PYTEST ",
        body="Updated body.",
        path_prefixes=["src", "tests"],
        source_ref="swarm:r1:t2",
        lease_token=token,
    )
    assert mem_id_1 == mem_id_2
    assert db.get_active_session("codex")["cli_session_id"] == "sess-1"

    rows = ReadOnlyDatabase(tmp_path / "state.sqlite").list_domain_memories()
    assert len(rows) == 1
    assert rows[0]["hit_count"] == 2
    assert rows[0]["path_prefixes"] == ["src", "tests"]

    # Fill 26 invariants + 16 conventions -> cap invariants at 24 and total at 40 keeping 16 convention slots
    for idx in range(15):
        db.upsert_domain_memory(
            kind="convention", title=f"Convention #{idx}", body=f"Conv body {idx}",
            path_prefixes=["*"], lease_token=token,
        )
    for idx in range(26):
        db.upsert_domain_memory(
            kind="invariant", title=f"Invariant #{idx}", body=f"Inv body {idx}",
            path_prefixes=[f"src/m{idx}.py"], lease_token=token,
        )
    ro = ReadOnlyDatabase(tmp_path / "state.sqlite")
    assert len(ro.list_domain_memories(kind="convention")) == 16
    assert len(ro.list_domain_memories(kind="invariant")) == 24
    assert len(ro.list_domain_memories()) == 40
    assert db.clear_domain_memories(memory_id=mem_id_1, lease_token=token) == 1
    with pytest.raises(KeyError):
        db.clear_domain_memories(memory_id=999999, lease_token=token)
    db.release_lease(token)


def test_pre_wal_and_transactional_lease_guards(tmp_path: Path) -> None:
    from rika.db import Database, LeaseError, ReadOnlyDatabase
    from rika.proc import get_process_create_time

    zero_byte = tmp_path / "empty.sqlite"
    zero_byte.write_bytes(b"")
    assert ReadOnlyDatabase(zero_byte).is_lease_active() is False

    db_path = tmp_path / "state.sqlite"
    db = Database(db_path)
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=120)
    assert ReadOnlyDatabase(db_path).is_lease_active() is True
    with pytest.raises(LeaseError):
        db.init_schema()
    with pytest.raises(LeaseError):
        db.ensure_default_room()
    assert db.reconcile_startup_recovery(lambda _pid, _pgid, _ct: True) == []
    db.release_lease(token)


# tests/test_blackboard.py
def test_init_blackboard_containment_preflight_and_gitignore_symlink(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database, LeaseError
    from rika.fs_safety import SymlinkEscapeError
    from rika.proc import get_process_create_time

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / ".gitignore").symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks require privilege")

    with pytest.raises(SymlinkEscapeError):
        init_blackboard(repo)

    repo2 = tmp_path / "repo2"
    repo2.mkdir()
    rika_dir = init_blackboard(repo2)
    assert not (rika_dir / "MEMORY.md").exists()
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("council", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    with pytest.raises(LeaseError):
        init_blackboard(repo2)
    db.release_lease(token)


# tests/test_cli.py
def test_cli_init_handles_lease_error_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner
    from rika.blackboard import init_blackboard
    from rika.cli import app
    from rika.db import Database
    from rika.proc import get_process_create_time

    init_blackboard(tmp_path)
    db = Database(tmp_path / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        monkeypatch.chdir(tmp_path)
        result = CliRunner().invoke(app, ["init"])
        assert result.exit_code != 0
        assert "Traceback" not in result.output
    finally:
        db.release_lease(token)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t1" tests/test_config.py::test_memory_config_defaults_and_backward_compatible_toml tests/test_compiler.py::test_sanitize_untrusted_text_neutralizes_markdown_and_truncated_tags tests/test_swarm_schemas.py::test_backtick_rejected_and_bracketed_routes_allowed_and_task_key_pattern tests/test_db.py::test_domain_memories_schema_upsert_eviction_and_ro_compatibility tests/test_db.py::test_pre_wal_and_transactional_lease_guards tests/test_blackboard.py::test_init_blackboard_containment_preflight_and_gitignore_symlink tests/test_cli.py::test_cli_init_handles_lease_error_cleanly -v`
Expected: FAIL with missing attributes (`MemoryConfig`, `sanitize_untrusted_text`, `is_lease_active`, `upsert_domain_memory`, etc.).

- [ ] **Step 3: Implement Task 1 changes across `config.py`, `compiler.py`, `swarm_schemas.py`, `db.py`, `blackboard.py`, and `cli.py`**

1. In `src/rika/config.py`:
   - Add `class MemoryConfig(BaseModel): model_config = ConfigDict(extra="forbid"); enabled: bool = True`.
   - Add `memory_max_chars: int = Field(default=3500, ge=1)` and `handoff_total_max_chars: int = Field(default=3000, ge=1)` to `BudgetConfig`.
   - Add `memory: MemoryConfig = Field(default_factory=MemoryConfig)` to `RikaConfig` and serialize `[memory]\nenabled = true` + the two budget keys in `write_default_config()`.
2. In `src/rika/compiler.py`:
   - Add `_PARTIAL_UNTRUSTED_TAIL_RE = re.compile(r"(?:<(?:/?rika_untrusted_data|!--)[^>\n]*|<(?:/?(?:r(?:i(?:k(?:a(?:_(?:u(?:n(?:t(?:r(?:u(?:s(?:t(?:e(?:d(?:_(?:d(?:a(?:t(?:a)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?)?|!-{0,2}))$", re.IGNORECASE)` (matching any truncated partial `<rika_...`, `</rika_...`, or `<!`/`<!--` tail after truncation).
   - Implement `sanitize_untrusted_text(text: str, *, max_chars: int | None = None) -> str`: normalize newlines; replace Markdown structural breakout tokens line-by-line (ATX heading prefixes `^[ \t]{0,3}#{1,6}(?:\s|$)`, blockquote prefixes `^[ \t]{0,3}>+`, unordered/ordered list prefixes `^[ \t]{0,3}(?:[-*+]|\d+[.)])\s+`, setext underlines `^[ \t]{0,3}(?:={2,}|-{2,})[ \t]*$`, triple backtick/tilde fences `` ``` `` / `~~~`) with spaces **before** `_sanitize_payload(...)`; collapse whitespace (`" ".join(...split())`); apply `_truncate_unicode_safe(cleaned, max_chars)` if `max_chars is not None`; and strip trailing partial tags via `_PARTIAL_UNTRUSTED_TAIL_RE`.
3. In `src/rika/swarm_schemas.py`:
   - Reject `` "`" `` in `_normalize_single_rel_path()` while keeping `_GLOB_CHARS = frozenset("*?[]")` in `validate_allowed_paths()`.
   - Add `_TASK_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")` validator on `SwarmPlanTask.key` and `SwarmTaskUpdate.task_key`.
4. In `src/rika/db.py`:
   - Add `domain_memories` DDL to `_SCHEMA_STATEMENTS` and `_ensure_schema_migrations(conn)` (with `idx_domain_memories_room_confirmed ON domain_memories (room_id, last_confirmed_at DESC, id DESC)`).
   - Extract `_is_lease_active_conn(conn: sqlite3.Connection, room_id: str = "default", now_utc: datetime | None = None) -> bool`: return `False` if `not _table_exists(conn, "leases")`, else fetch `SELECT owner_pid, owner_create_time, expires_at FROM leases WHERE room_id = ?` and return `row is not None and _is_lease_row_live(row, _normalize_utc(now_utc))`.
   - Override `ReadOnlyDatabase.is_lease_active(self, room_id: str = "default", now_utc: datetime | None = None) -> bool` to return `False` immediately when `not self.db_path.is_file() or self.db_path.stat().st_size == 0`, else delegate to `_ReadQueryMixin.is_lease_active(...)` (or call `_is_lease_active_conn(conn, room_id, now_utc)` so absent `leases` tables on partial legacy DBs return `False`).
   - Add orthogonal `reject_if_leased: bool = False, auto_migrate: bool = True` on `Database._write_tx(...)`: skip `_ensure_schema_migrations` when `not auto_migrate`; when `lease_token is None and reject_if_leased and _is_lease_active_conn(conn, room_id)`, raise `LeaseError`. Pass `auto_migrate=False, reject_if_leased=True` in `init_schema()` + pre-WAL `ReadOnlyDatabase(self.db_path).is_lease_active(room_id)` raising `LeaseError`; pass `reject_if_leased=True` in `ensure_default_room()`; check `ReadOnlyDatabase(self.db_path).is_lease_active(room_id)` pre-WAL in `reconcile_startup_recovery()` returning `[]` silently; keep `reject_if_leased=False` on `acquire_lease`, `release_lease`, `submit_swarm_control`, `reconcile_startup_recovery`, `clear_self_swarm_lease`, and `recover_aborted_swarm_run`.
   - Add `ReadOnlyDatabase.list_domain_memories(kind=None, room_id="default") -> list[dict[str, Any]]` (check `_table_exists(conn, "domain_memories")`, order `last_confirmed_at DESC, id DESC`, decode `path_prefixes`).
   - Add `Database.upsert_domain_memory(...) -> int` (lazy import `redact_secrets`, `_sanitize_payload`, `validate_allowed_paths`; strip/redact `title`, `body`, `source_ref`; raise `ValueError` if stripped post-redaction `title` or `body` is empty or equals `"[REDACTED]"`; hash `(kind, sorted_casefolded_prefixes, collapsed_casefolded_redacted_title)` into 32-char SHA-256 `memory_key`; increment `hit_count` + update metadata on conflict; evict oldest least-confirmed excluding current row: `invariant > 24` first then total `> 40` keeping `>= 16` `convention` slots; never touch `agent_sessions` or `swarm_runs.orchestrator_session_id`) and `Database.clear_domain_memories(*, memory_id=None, lease_token, room_id="default") -> int` (`KeyError` if `memory_id` missing).
5. In `src/rika/blackboard.py`:
   - Add `_assert_contained_gitignore(repo_root: Path) -> Path` calling `assert_contained_file(repo_root / ".gitignore", Path(os.path.realpath(repo_root)), missing_is_ok=True)` and use it inside `ensure_gitignore()`.
   - In `init_blackboard(repo_root)`: run `_assert_contained_gitignore(repo_root)` **first** before creating directories or files, validate `.rika` containment (`assert_contained_dir(rika_dir, Path(os.path.realpath(repo_root)), missing_is_ok=True)`), resolve `real_rika = Path(os.path.realpath(rika_dir))`, preflight directories (`archive`, `deltas`, `artifacts`) with `assert_contained_dir(..., real_rika, missing_is_ok=True)` AND files (`state.sqlite`, `state.sqlite-wal`, `state.sqlite-shm`, `config.toml`, `BRIEF.md`, `DECISIONS.md`, `MANIFEST.md`, `MEMORY.md`, `archive/decisions_archive.md`) with `assert_contained_file(..., real_rika, missing_is_ok=True)`, THEN check pre-WAL `ReadOnlyDatabase(rika_dir / "state.sqlite").is_lease_active()` (raising `LeaseError` before writing files), and never create `MEMORY.md` inside `init_blackboard()`.
6. In `src/rika/cli.py`:
   - Register `("sqlite3", "Error", False)` and `("rika.queries", "QueryError", False)` lazily in `_HANDLED_ERROR_SPECS`.
   - Route `init()` through `_run_cli_action`.

- [ ] **Step 4: Run Task 1 tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t1" tests/test_config.py tests/test_compiler.py tests/test_swarm_schemas.py tests/test_db.py tests/test_blackboard.py tests/test_cli.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/rika/config.py src/rika/compiler.py src/rika/swarm_schemas.py src/rika/db.py src/rika/blackboard.py src/rika/cli.py tests/test_config.py tests/test_compiler.py tests/test_swarm_schemas.py tests/test_db.py tests/test_blackboard.py tests/test_cli.py
git commit -m "feat(memory): add config, sanitizer, schema, lease guards, and preflight"
```

---

### Task 2: Empirical Domain Memory Engine, `.rika/MEMORY.md`, Narrowed Harvesting, Prompt Wiring, Queries & Lazy `rika memory` CLI

**Files:**
- Create: `src/rika/memory.py`
- Modify: `src/rika/worktrees.py:645-700`
- Modify: `src/rika/prompts.py:1-534`
- Modify: `src/rika/queries.py:625-715,855-890,1030-1058`
- Modify: `src/rika/orchestrator.py:554-659`
- Modify: `src/rika/bakeoff.py:922-940`
- Modify: `src/rika/cli.py:1-90,1180-1320`
- Test: `tests/test_memory.py` (create), `tests/test_worktrees.py`, `tests/test_prompts.py`, `tests/test_queries.py`, `tests/test_orchestrator.py`, `tests/test_bakeoff.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1 `RikaConfig.memory`, `BudgetConfig.{memory_max_chars, handoff_total_max_chars}`, `compiler.sanitize_untrusted_text`, `db.{Database, ReadOnlyDatabase}`, `blackboard.{atomic_write_text, redact_secrets}`, `fs_safety.assert_contained_file`, `queries.assert_contained_*`.
- Produces:
  - `rika.worktrees.diff_tree_status_paths(worktree_path: Path, base_commit: str | None, head_commit: str | None, *, timeout: float = 1.5) -> list[tuple[str, str]]`.
  - `rika.memory`: `MAX_ACTIVE_MEMORIES = 40`, `MAX_INVARIANT_MEMORIES = 24`, `RESERVED_CONVENTION_SLOTS = 16`, `MAX_PROMPT_BULLETS = 12`, `MAX_TITLE_CHARS = 120`, `MAX_BODY_CHARS = 400`, `MAX_SOURCE_REF_CHARS = 80`, `MAX_UPSTREAM_HANDOFF_CHARS = 1200`, `MAX_MEMORY_MD_CHARS = 8000`; `project_memory_md(entries: list[dict[str, Any]], max_chars: int = 8000) -> str`; `sync_memory_md(repo_root: Path, db: Database, *, lease_token: str, room_id: str = "default", write_if_empty_existing: bool = True) -> bool`; `select_prompt_memories(entries: list[dict[str, Any]], *, target_paths: list[str] | None = None, max_chars: int = 3500, max_bullets: int = 12) -> str`; `load_prompt_memory(repo_root: Path, cfg: RikaConfig, *, target_paths: list[str] | None = None, db: ReadOnlyDatabase | Database | None = None, room_id: str = "default") -> str`; `harvest_merge_memories(*, repo_root: Path, integration_wt: Path, db: Database, cfg: RikaConfig, run_id: str, task: dict[str, Any], attempt_no: int, base_commit: str | None, head_commit: str | None, diff_text: str, merge_paths: list[tuple[str, str]], lease_token: str) -> int`; `extract_diff_summary_and_symbols(diff_text: str) -> tuple[list[str], list[str]]`; `compile_task_handoff_md(task: dict[str, Any], diff_text: str, verifier_summary: str = "", *, max_chars: int = 1200) -> str`.
  - `rika.prompts`: `_UNTRUSTED_ROLES` includes `"repo_memory"` and `"task_handoff"`; `_UNTRUSTED_DATA_RULE` included in all 6 protocols; `build_discussion_prompt(..., repo_memory: str = "")`; `build_bakeoff_prompt(..., repo_memory: str = "")`; `build_swarm_orchestrator_prompt(..., repo_memory: str = "")`; `build_swarm_worker_prompt(..., repo_memory: str = "", task_handoff: str = "")`; sanitized Swarm task metadata in worker and verifier prompts.
  - `rika.queries`: `_collect_room_state_in_snapshot(...)`, `_read_swarm_state_in_snapshot(...)`, `read_memory_state(repo_root: Path) -> dict[str, Any]`, `_read_consistent_ui_bundle(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]`.
  - `rika.cli`: lazy `rika memory list [--kind convention|invariant] [--json]` and `rika memory clear [memory_id]`.

- [ ] **Step 1: Write failing tests in `tests/test_memory.py`, `tests/test_worktrees.py`, `tests/test_prompts.py`, `tests/test_queries.py`, `tests/test_orchestrator.py`, `tests/test_bakeoff.py`, and `tests/test_cli.py`**

```python
# tests/test_worktrees.py
def test_diff_tree_status_paths_handles_renames_c_escapes_and_missing_refs(tmp_path: Path) -> None:
    from rika.worktrees import WorktreeOpError, diff_tree_status_paths

    assert diff_tree_status_paths(tmp_path, None, "abc") == []
    assert diff_tree_status_paths(tmp_path, "abc", "abc") == []

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / 'q "file".py').write_text("q = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=tmp_path, check=True, capture_output=True)
    c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "mv", "a.py", "a_renamed.py"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / 'q "file".py').write_text("q = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-a", "-m", "c2"], cwd=tmp_path, check=True, capture_output=True)
    c2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    statuses = diff_tree_status_paths(tmp_path, c1, c2)
    assert ("A", "a_renamed.py") in statuses or any(p == "a_renamed.py" for _, p in statuses)
    assert ('M', 'q "file".py') in statuses
    with pytest.raises(WorktreeOpError):
        diff_tree_status_paths(tmp_path, "0" * 40, c2)


# tests/test_memory.py
def test_channel_a_and_b_harvesting_containment_and_selection(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.config import load_config
    from rika.db import Database, ReadOnlyDatabase
    from rika.memory import (
        compile_task_handoff_md,
        extract_diff_summary_and_symbols,
        harvest_merge_memories,
        load_prompt_memory,
        sync_memory_md,
    )
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    cfg = load_config(rika_dir)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r1", goal_md="g", base_branch="main", base_commit="c0",
        integration_branch="rika/swarm/r1/integration", integration_worktree=str(tmp_path),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1,
        review_plan=False, lease_token=token,
    )
    run_id = str(run["id"])
    t1 = db.upsert_swarm_tasks(run_id, new_tasks=[{
        "task_key": "t1", "title": "Fix tests", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["tests"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    att_id = db.create_swarm_attempt(int(t1["id"]), run_id, 1, "codex", start_commit="c0", lease_token=token)
    db.finish_swarm_attempt(
        att_id, lease_token=token, outcome="REDO",
        tier1_status="FAILED", tier1_summary="ModuleNotFoundError: No module named 'app'",
    )

    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "lexer.py").write_text("class LexerError(Exception): pass\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("import sys\n", encoding="utf-8")
    (tmp_path / "tests" / "test_lexer.py").write_text("from app.lexer import LexerError\n", encoding="utf-8")

    outside = tmp_path.parent / "evil_outside.py"
    outside.write_text("from app.lexer import LexerError\n", encoding="utf-8")
    merge_paths = [("A", "tests/conftest.py"), ("M", "src/app/lexer.py"), ("M", "tests/test_lexer.py")]
    try:
        (tmp_path / "tests" / "test_symlink.py").symlink_to(outside)
        merge_paths.append(("A", "tests/test_symlink.py"))
    except OSError:
        pass

    diff_text = (
        'diff --git "a/src/app/lexer.py" "b/src/app/lexer.py"\n'
        "--- a/src/app/lexer.py\n"
        "+++ b/src/app/lexer.py\n"
        "+def tokenize(expr: str) -> list[str]:\n"
    )
    added = harvest_merge_memories(
        repo_root=tmp_path, integration_wt=tmp_path, db=db, cfg=cfg,
        run_id=run_id, task=t1, attempt_no=2, base_commit="c0", head_commit="c1",
        diff_text=diff_text, merge_paths=merge_paths, lease_token=token,
    )
    assert added >= 2
    assert sync_memory_md(tmp_path, db, lease_token=token) is True
    mem_md = (rika_dir / "MEMORY.md").read_text(encoding="utf-8")
    assert "conftest" in mem_md or "sys.path" in mem_md
    assert "test_symlink.py" not in mem_md

    cfg.memory.enabled = False
    assert load_prompt_memory(tmp_path, cfg, db=ReadOnlyDatabase(rika_dir / "state.sqlite")) == ""
    cfg.memory.enabled = True
    scoped = load_prompt_memory(tmp_path, cfg, target_paths=["src/app/lexer.py"])
    assert "src/app/lexer.py" in scoped
    assert "hit_count" not in scoped

    files, syms = extract_diff_summary_and_symbols(diff_text)
    assert files == ["src/app/lexer.py"]
    assert "def tokenize" in syms[0]
    assert "src/app/lexer.py" in compile_task_handoff_md(t1, diff_text, verifier_summary="Looks solid")
    db.release_lease(token)


# tests/test_prompts.py
def test_prompt_memory_and_handoff_prefix_cache_and_sanitization() -> None:
    from rika.prompts import (
        build_bakeoff_prompt,
        build_discussion_prompt,
        build_swarm_orchestrator_prompt,
        build_swarm_verifier_prompt,
        build_swarm_worker_prompt,
    )

    clean = build_swarm_worker_prompt(
        decisions_md="D-1", task_key="t1", title="T",
        description="D", acceptance_criteria=[], allowed_paths=["src"],
    )
    assert clean.count("</rika_untrusted_data>") == 0

    with_mem_and_handoff = build_swarm_worker_prompt(
        decisions_md="D-1", task_key="t1", title="# H1\n```js",
        description="> desc", acceptance_criteria=["1. ok"], allowed_paths=["src"],
        repo_memory="Use src/ sys.path", task_handoff="Upstream changed src/a.py",
    )
    assert with_mem_and_handoff.count("</rika_untrusted_data>") == 2
    assert 'role="repo_memory"' in with_mem_and_handoff
    assert 'role="task_handoff"' in with_mem_and_handoff
    assert "```js" not in with_mem_and_handoff.split('role="repo_memory"')[0]

    resumed = build_discussion_prompt(
        mode="CRITIQUE", round_no=2, brief_md="B", decisions_md="D",
        manifest_md="M", delta_md="Delta", is_resumed=True, repo_memory="Do not inject",
    )
    assert "Do not inject" not in resumed
    fresh = build_discussion_prompt(
        mode="CRITIQUE", round_no=2, brief_md="B", decisions_md="D",
        manifest_md="M", delta_md="Delta", is_resumed=False, repo_memory="Inject fresh",
    )
    assert "Inject fresh" in fresh
    assert fresh.index("## Artifact Manifest (MANIFEST.md)") < fresh.index('role="repo_memory"') < fresh.index("## Round 2 Task (CRITIQUE)")
    assert "Inject bake" in build_bakeoff_prompt(brief_md="B", decisions_md="D", repo_memory="Inject bake")
    assert build_swarm_orchestrator_prompt(goal_md="G", decisions_md="D", board_md="B", cycle_no=0, repo_memory="Orch mem").count("</rika_untrusted_data>") == 2
    assert "# Inject" not in build_swarm_verifier_prompt(task_key="t1", title="# Inject", acceptance_criteria=["- item"], tier1_summary="PASS", diff_text="d").split("## Tier 1")[0]


# tests/test_queries.py
def test_consistent_ui_bundle_and_read_memory_state(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.proc import get_process_create_time
    from rika.queries import _read_consistent_ui_bundle, collect_room_state, read_memory_state, read_swarm_state

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(kind="convention", title="C1", body="B1", path_prefixes=["*"], lease_token=token)
    db.release_lease(token)

    assert len(collect_room_state(tmp_path)) == 12
    assert len(read_swarm_state(tmp_path)) == 5
    mem_state = read_memory_state(tmp_path)
    assert mem_state["count"] == 1 and mem_state["enabled"] is True
    room, swarm = _read_consistent_ui_bundle(tmp_path)
    assert len(room) == 12 and len(swarm) == 5


# tests/test_orchestrator.py
def test_orchestrator_injects_domain_memory_on_fresh_round_and_skips_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.config import load_config, save_config
    from rika.orchestrator import run_council, run_critique
    from rika.proc import get_process_create_time

    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(kind="convention", title="Always add src/ to sys.path", body="Use conftest.py", path_prefixes=["*"], lease_token=token)
    db.release_lease(token)

    cfg = load_config(repo / ".rika")
    cfg.agents["claude"] = AgentProfileConfig(adapter="claude", enabled=False)
    save_config(repo / ".rika", cfg)
    prompts_seen: Path = tmp_path / "prompts"
    prompts_seen.mkdir()
    fake_agy = _make_agy_script(
        tmp_path,
        f"Path({repr(str(prompts_seen))}).joinpath(f'agy_{{\"res\" if is_resume else \"fresh\"}}.txt').write_text(prompt, encoding='utf-8'); print(json.dumps({{'event':'result','result':{{'conversation_id':session_id,'status':'SUCCESS','response':{_brief_reply('S1','C1')!r}}}}}), flush=True)",
    )
    fake_codex = _make_codex_script(
        tmp_path,
        f"out_path.write_text({_brief_reply('S2','C2')!r}, encoding='utf-8'); print(json.dumps({{'type':'thread.started','thread_id':session_id}})); print(json.dumps({{'type':'item.completed','item':{{'type':'agent_message','text':{_brief_reply('S2','C2')!r}}}}}))",
    )
    _patch_fake_binaries(monkeypatch, {"agy": fake_agy, "codex": fake_codex})
    run_council(repo, task="Design app")
    run_critique(repo)
    assert "Always add src/ to sys.path" in (prompts_seen / "agy_fresh.txt").read_text(encoding="utf-8")
    assert "Always add src/ to sys.path" not in (prompts_seen / "agy_res.txt").read_text(encoding="utf-8")


# tests/test_bakeoff.py
def test_bakeoff_injects_domain_memory_and_never_creates_or_touches_memory_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.bakeoff as bakeoff_mod
    from rika.adapters import TurnResult
    from rika.bakeoff import run_bakeoff
    from rika.proc import get_process_create_time

    repo, _ = _prepare_locked_git_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.upsert_domain_memory(kind="convention", title="Use src/ sys.path", body="conftest body", path_prefixes=["*"], lease_token=token)
    db.release_lease(token)
    assert not (repo / ".rika" / "MEMORY.md").exists()
    seen_prompt: list[str] = []

    class _MemInspectAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(self, prompt: str, *args: object, **kwargs: object) -> TurnResult:
            del args, kwargs
            seen_prompt.append(prompt)
            return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    monkeypatch.setattr(
        bakeoff_mod.worktrees,
        "prepare_ready_adapters",
        lambda cfg, ready, **kw: {n: (_MemInspectAdapter(n), n) for n in ready},
    )
    run_bakeoff(repo)
    assert seen_prompt and "Use src/ sys.path" in seen_prompt[0]
    assert not (repo / ".rika" / "MEMORY.md").exists()


# tests/test_cli.py
def test_cli_memory_list_and_clear_lazy_and_nested_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner
    from rika.blackboard import init_blackboard
    from rika.cli import app
    from rika.db import Database
    from rika.memory import sync_memory_md
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("memory", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    mid = db.upsert_domain_memory(kind="convention", title="Conv A", body="Body A", path_prefixes=["*"], lease_token=token)
    sync_memory_md(tmp_path, db, lease_token=token)
    db.release_lease(token)

    monkeypatch.chdir(tmp_path)
    res_list = CliRunner().invoke(app, ["memory", "list", "--json"])
    assert res_list.exit_code == 0 and "Conv A" in res_list.output
    res_clear = CliRunner().invoke(app, ["memory", "clear", str(mid)])
    assert res_clear.exit_code == 0
    assert (rika_dir / "MEMORY.md").read_text(encoding="utf-8") == "# Domain Memory\n\n(none)\n"

    monkeypatch.setenv("RIKA_NESTED", "1")
    assert CliRunner().invoke(app, ["memory", "clear"]).exit_code == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t2" tests/test_memory.py tests/test_worktrees.py::test_diff_tree_status_paths_handles_renames_c_escapes_and_missing_refs tests/test_prompts.py::test_prompt_memory_and_handoff_prefix_cache_and_sanitization tests/test_queries.py::test_consistent_ui_bundle_and_read_memory_state tests/test_orchestrator.py::test_orchestrator_injects_domain_memory_on_fresh_round_and_skips_resumed tests/test_bakeoff.py::test_bakeoff_injects_domain_memory_and_never_creates_or_touches_memory_md tests/test_cli.py::test_cli_memory_list_and_clear_lazy_and_nested_guard -v`
Expected: FAIL (`ImportError: cannot import name ...`).

- [ ] **Step 3: Implement `worktrees.diff_tree_status_paths`, `src/rika/memory.py`, `prompts.py`, `queries.py`, `orchestrator.py`, `bakeoff.py`, and lazy `cli.py` `memory` commands**

1. In `src/rika/worktrees.py`:
   - Add `diff_tree_status_paths(worktree_path: Path, base_commit: str | None, head_commit: str | None, *, timeout: float = 1.5) -> list[tuple[str, str]]`: short-circuit `[]` when missing or equal; execute `git -c core.quotepath=false -c diff.renames=false diff-tree --no-commit-id --name-status --no-renames -z -r <base> <head>` via `run_git(..., text=False)` (wiring `timeout=timeout` in Task 3 or together); raise `WorktreeOpError` on non-zero returncode; iterate NUL tokens consuming 2 path tokens for `R*`/`C*` and keeping destination path.
2. Create `src/rika/memory.py`:
   - Define constants (`MAX_ACTIVE_MEMORIES = 40`, `MAX_INVARIANT_MEMORIES = 24`, `RESERVED_CONVENTION_SLOTS = 16`, `MAX_PROMPT_BULLETS = 12`, `MAX_TITLE_CHARS = 120`, `MAX_BODY_CHARS = 400`, `MAX_SOURCE_REF_CHARS = 80`, `MAX_UPSTREAM_HANDOFF_CHARS = 1200`, `MAX_MEMORY_MD_CHARS = 8000`).
   - Implement `project_memory_md` and `sync_memory_md` enforcing lease check (`db.verify_lease_held(lease_token, room_id=room_id)`), containment (`queries.assert_contained_regular_file(rika_dir / "MEMORY.md", real_rika, missing_is_ok=True)`), and `atomic_write_text` (`# Domain Memory\n\n(none)\n` when empty and existing).
   - Implement `select_prompt_memories` & `load_prompt_memory` returning `""` when `not cfg.memory.enabled`, uniform tier `0` interleaved `convention`/`invariant` sorted `last_confirmed_at DESC, id DESC` when `target_paths` is empty/`None`/`["*"]`, else excluding disjoint entries and ranking exact -> dir prefix -> `["*"]`, omitting volatile counts/dates, clamped to `max_chars`.
   - Implement `harvest_merge_memories` with explicit deterministic templates:
     - **Channel A (`kind="convention"`):** Scan all earlier failed Tier-1 attempts in `run_id` (`db.list_swarm_task_attempts(run_id)`) for module-resolution/import signatures (`ModuleNotFoundError`, `No module named`, `Cannot find module`, `Cannot find package`, `ERR_MODULE_NOT_FOUND`, `sys.path`, `PYTHONPATH`, `conftest`, or path-setup `ImportError` excluding `cannot import name ...`); when triggered AND current merge modifies runner/setup files (`conftest*.py`, `pyproject.toml`, `tsconfig*.json`, `pytest.ini`, `setup.cfg`) or adds (`+`) path/setup lines (`sys.path`, `conftest`, `pythonpath`, `PYTHONPATH`, `NODE_PATH`), emit `kind="convention"`, `title=f"Path/import setup via {setup_rel}"`, `body=f"Prior Tier-1 module/import failure fixed via {setup_rel} ({setup_snippet}); follow this path/test configuration."`, `source_ref=f"swarm:{run_id}:t{task['id']}_a{attempt_no}"`, and `path_prefixes=[test_dir_prefix]` (nested `conftest`) or `["*"]`.
     - **Channel B (`kind="invariant"`):** Exclude `D`/`T`, old rename paths, docs, shared harnesses (`conftest*`), and manifests from `merge_paths`; pair (i) same-commit import-matched pairs (fallback `1x1`/0-match) and (ii) split-task `depends_on` pairs using differing commit refs, skipping generic stems (`__init__.py`, `index.*`, `utils.*`, `config.*`, `types.*`, `constants.*`), validating each candidate `test_path` via `fs_safety.assert_contained_file(integration_wt / test_path, Path(os.path.realpath(integration_wt)), missing_is_ok=True)` (skipping only that file on `SymlinkEscapeError`/`OSError`) and inspecting top `<= 16 KiB`/`120` lines + `+` diff lines; emit `<= 3` sorted `(impl_path, test_path)` pairs with `title=f"Coupled test invariant: {impl_path} <-> {test_path}"`, `body=f"{impl_path} is verified by {test_path} ({symbols_note}); widen allowed_paths to include both on breaking changes."`, `source_ref=f"swarm:{run_id}:t{task['id']}_a{attempt_no}"`, `path_prefixes=sorted({impl_path, test_path})`.
   - Implement `extract_diff_summary_and_symbols(diff_text: str) -> tuple[list[str], list[str]]` (parsing `+++ b/...` / `--- a/...` headers with Git C-unquoting) and `compile_task_handoff_md(task, diff_text, verifier_summary="", *, max_chars=1200) -> str`.
3. In `src/rika/prompts.py`:
   - Add `"repo_memory"` and `"task_handoff"` to `_UNTRUSTED_ROLES`, `wrap_untrusted_data`, and `_wrap_bounded_untrusted`.
   - Add shared `_UNTRUSTED_DATA_RULE` (no literal closing tag inside constant) to all 6 child prompt protocols (`_SYSTEM_PROTOCOL`, `_RESUMED_PROTOCOL_REMINDER`, `_BAKEOFF_PROTOCOL`, `_SWARM_ORCHESTRATOR_PROTOCOL`, `_SWARM_WORKER_PROTOCOL`, `_SWARM_VERIFIER_PROTOCOL`).
   - Wire `repo_memory: str = ""` into `build_discussion_prompt` (`not is_resumed and round_no >= 1`), `build_bakeoff_prompt`, `build_swarm_orchestrator_prompt`, and `build_swarm_worker_prompt`, and `task_handoff: str = ""` into `build_swarm_worker_prompt`. Sanitize Swarm task metadata via `compiler.sanitize_untrusted_text`.
4. In `src/rika/orchestrator.py` & `src/rika/bakeoff.py`:
   - Pass `repo_memory=load_prompt_memory(repo_root, cfg, db=db)` into `build_discussion_prompt` (`not decision.use_resume`) and `build_bakeoff_prompt` without touching `.rika/MEMORY.md` or `_IsolatedRetryWorkspace`.
5. In `src/rika/queries.py`:
   - Extract `_collect_room_state_in_snapshot(...)` and `_read_swarm_state_in_snapshot(...)` from `collect_room_state()` (`12` keys preserved) and `read_swarm_state()` (`5` keys preserved); implement `read_memory_state(repo_root: Path) -> dict[str, Any]` and `_read_consistent_ui_bundle(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]` invoking both internal helpers inside a single `ReadOnlyDatabase(db_path).snapshot()` context.
6. In `src/rika/cli.py`:
   - Add lazy `memory_app` subgroup (`list [--kind] [--json]`, `clear [memory_id]`) with `_reject_if_nested()`, `"memory"` lease acquisition + release, and `sync_memory_md()`.

- [ ] **Step 4: Run Task 2 tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t2" tests/test_memory.py tests/test_worktrees.py tests/test_prompts.py tests/test_queries.py tests/test_orchestrator.py tests/test_bakeoff.py tests/test_cli.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/rika/memory.py src/rika/worktrees.py src/rika/prompts.py src/rika/queries.py src/rika/orchestrator.py src/rika/bakeoff.py src/rika/cli.py tests/test_memory.py tests/test_worktrees.py tests/test_prompts.py tests/test_queries.py tests/test_orchestrator.py tests/test_bakeoff.py tests/test_cli.py
git commit -m "feat(memory): add empirical domain memory engine, prompt scoping, queries, and CLI"
```

---

### Task 3: Async/Bounded Git, Two-Phase Merge Critical Section, DAG Handoffs & DB-First Teardown SLA

**Files:**
- Modify: `src/rika/worktrees.py:120-160,716-770`
- Modify: `src/rika/db.py:206-235,459-479,540-585,2700-2920`
- Modify: `src/rika/swarm.py:70-120,690-770,1370-1520,2550-2640,3670-3960,4080-4887`
- Test: `tests/test_worktrees.py`, `tests/test_db.py`, `tests/test_swarm_git.py`, `tests/test_swarm.py`

**Interfaces:**
- Consumes: Task 1 `BudgetConfig.handoff_total_max_chars`, Task 2 `worktrees.diff_tree_status_paths`, `memory.{compile_task_handoff_md, harvest_merge_memories, sync_memory_md}`, `prompts.build_swarm_worker_prompt(..., task_handoff=...)`.
- Produces:
  - `rika.worktrees`: `run_git(..., timeout: float | None = None)`, `remove_worktree_entry(..., git_timeout: float | None = None)`, `async run_git_async(cwd: Path, args: list[str], *, timeout: float = 60.0, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]`.
  - `rika.db`: `swarm_tasks.{handoff_md, merged_base_commit}` (`?mode=ro`-defaulted `None`, `"handoff_md"` excluded from `queries._SWARM_UNREDACTED_KEYS`), `Database.finalize_swarm_task_merge(*, run_id: str, task_id: int, attempt_id: int, merged_base_commit: str, merged_commit: str, handoff_md: str, tier1_status: str, tier1_summary: str, verifier_agent: str | None, cross_cli_verified: bool | None, tier2_summary: str | None, diff_path: str | None, lease_token: str) -> bool`.
  - `rika.swarm`: Two-phase `_SwarmRuntime._atomic_merge_under_lock(..., diff_text: str = "") -> bool` (no `asyncio.shield`/`active_merge_task`/`_MERGE_REAP_TIMEOUT_SEC`), `reconcile_swarm_git_recovery(..., allow_cancelled: bool = False, fast_teardown: bool = False)`, DB-first `_apply_cancel_to_db`, `_abort_and_finalize`, `_finalize_interrupted`, `cancel_swarm`, shared `runtime.teardown_start` started at `runtime.run()` `finally:` enforcing `0.25s` worker drain + `min(0.25, max(0.0, 0.40 - elapsed))` reap + `skip_git_recovery` when `elapsed >= 0.30` (within `ui_server`'s `0.5s` cap), and `_build_task_handoff_context()`.

- [ ] **Step 1: Write failing tests in `tests/test_worktrees.py`, `tests/test_db.py`, `tests/test_swarm_git.py`, and `tests/test_swarm.py`**

```python
# tests/test_worktrees.py
@pytest.mark.asyncio
async def test_run_git_async_timeout_and_cancel_and_inspect_signature_remove(tmp_path: Path) -> None:
    from rika.worktrees import WorktreeOpError, remove_worktree_entry, run_git_async

    called: list[bool] = []
    def _no_timeout_git(cwd: Path, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "timeout" not in kwargs
        called.append(True)
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    wt = tmp_path / "wt"
    wt.mkdir()
    remove_worktree_entry(tmp_path, wt, "r1", [], run_git_fn=_no_timeout_git, git_timeout=1.5)
    assert called == [True]

    res = await run_git_async(tmp_path, ["--version"], timeout=5.0)
    assert res.returncode == 0
    with pytest.raises(WorktreeOpError):
        await run_git_async(tmp_path / "nonexistent", ["status"], timeout=0.5)


# tests/test_db.py
def test_finalize_swarm_task_merge_atomic_and_unredacted_keys(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database, ReadOnlyDatabase
    from rika.proc import get_process_create_time
    from rika.queries import _SWARM_UNREDACTED_KEYS

    assert "handoff_md" not in _SWARM_UNREDACTED_KEYS
    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r1", goal_md="g", base_branch="main", base_commit="c0",
        integration_branch="rika/swarm/r1/integration", integration_worktree=str(tmp_path),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1,
        review_plan=False, lease_token=token,
    )
    run_id = str(run["id"])
    t1 = db.upsert_swarm_tasks(run_id, new_tasks=[{
        "task_key": "t1", "title": "T1", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["src"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    tid = int(t1["id"])
    att_id = db.create_swarm_attempt(tid, run_id, 1, "codex", start_commit="c0", lease_token=token)

    assert db.finalize_swarm_task_merge(
        run_id=run_id, task_id=tid, attempt_id=att_id, merged_base_commit="c0", merged_commit="c1",
        handoff_md="Changed src/a.py", tier1_status="PASSED", tier1_summary="ok",
        verifier_agent="agy", cross_cli_verified=True, tier2_summary="ok",
        diff_path=".rika/artifacts/d.diff", lease_token=token,
    ) is False

    db.update_swarm_task(tid, status="VERIFYING", lease_token=token)
    assert db.finalize_swarm_task_merge(
        run_id=run_id, task_id=tid, attempt_id=att_id, merged_base_commit="c0", merged_commit="c1",
        handoff_md="Changed src/a.py", tier1_status="PASSED", tier1_summary="ok",
        verifier_agent="agy", cross_cli_verified=True, tier2_summary="ok",
        diff_path=".rika/artifacts/d.diff", lease_token=token,
    ) is True
    got = ReadOnlyDatabase(rika_dir / "state.sqlite").get_swarm_task(tid)
    assert got["status"] == "FINISHED"
    assert got["handoff_md"] == "Changed src/a.py"
    assert got["merged_base_commit"] == "c0"
    db.release_lease(token)


# tests/test_swarm_git.py
def test_two_phase_merge_rollback_and_post_commit_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod
    from rika.blackboard import get_worktree_root
    from rika.swarm_schemas import SwarmVerdictBlock

    repo = _init_repo(tmp_path, monkeypatch)
    cfg = load_config(repo / ".rika")
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    wt_base = get_worktree_root(repo, cfg.bakeoff.worktree_root)
    int_wt = wt_base / "swarm_swm" / "integration"
    worker_wt = wt_base / "swarm_swm" / "t1_a1"
    int_wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", "rika/swarm/swm/integration", str(int_wt), base_sha)
    _git(repo, "worktree", "add", "-b", "rika/swarm/swm/t1_a1", str(worker_wt), base_sha)
    (worker_wt / "src" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    _git(worker_wt, "commit", "-a", "-m", "worker edit")
    worker_sha = _git(worker_wt, "rev-parse", "HEAD").stdout.strip()

    db.create_swarm_run(
        run_id="swm", goal_md="g", base_branch="main", base_commit=base_sha,
        integration_branch="rika/swarm/swm/integration", integration_worktree=str(int_wt),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1,
        review_plan=False, lease_token=token,
    )
    t1 = db.upsert_swarm_tasks("swm", new_tasks=[{
        "task_key": "t1", "title": "T1", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["src/app.py"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    tid = int(t1["id"])
    db.update_swarm_task(tid, status="VERIFYING", lease_token=token)
    att_id = db.create_swarm_attempt(tid, "swm", 1, "codex", start_commit=base_sha, worktree_path=str(worker_wt), lease_token=token)

    runtime = swarm_mod._SwarmRuntime(
        repo_root=repo, rika_dir=repo / ".rika", real_rika=Path(os.path.realpath(repo / ".rika")),
        cfg=cfg, db=db, run_id="swm", lease_token=token, wake_event=asyncio.Event(), on_event=None,
    )
    verdict = SwarmVerdictBlock(verdict="FINISHED", summary="good")

    # Precondition finalize=False rolls integration worktree HEAD back to base_sha
    with monkeypatch.context() as mp:
        mp.setattr(db, "finalize_swarm_task_merge", lambda **kw: False)
        ok = asyncio.run(runtime._atomic_merge_under_lock(
            task_id=tid, attempt_id=att_id, attempt_no=1, retry_count=0,
            worker_wt=worker_wt, worker_branch="rika/swarm/swm/t1_a1",
            verifier_agent="agy", is_cross_cli=True, verdict=verdict,
            last_seen_int_head=base_sha, tier1_status="PASSED", tier1_summary="ok",
            diff_rel=".rika/artifacts/d.diff", slot_env={}, ver_log_path=tmp_path / "ver.log",
            diff_text="+VALUE = 99\n",
        ))
        assert ok is False
        assert _git(int_wt, "rev-parse", "HEAD").stdout.strip() == base_sha

    # Post-commit non-fatal memory error keeps merge committed and returns True
    with monkeypatch.context() as mp:
        mp.setattr(swarm_mod, "sync_memory_md", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk hiccup")))
        ok2 = asyncio.run(runtime._atomic_merge_under_lock(
            task_id=tid, attempt_id=att_id, attempt_no=1, retry_count=0,
            worker_wt=worker_wt, worker_branch="rika/swarm/swm/t1_a1",
            verifier_agent="agy", is_cross_cli=True, verdict=verdict,
            last_seen_int_head=base_sha, tier1_status="PASSED", tier1_summary="ok",
            diff_rel=".rika/artifacts/d.diff", slot_env={}, ver_log_path=tmp_path / "ver.log",
            diff_text="+VALUE = 99\n",
        ))
        assert ok2 is True
        assert db.get_swarm_task(tid)["status"] == "FINISHED"
    db.release_lease(token)


# tests/test_swarm.py
@pytest.mark.asyncio
async def test_abort_teardown_sla_cancel_db_first_and_handoff_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    _update_toml(repo, lambda c: setattr(c.bakeoff, "test_cmd", []))

    # 1) DB-first cancel persists CANCELLED before git recovery fails, and allow_cancelled enables subsequent recovery
    db = Database(repo / ".rika" / "state.sqlite")
    cancel_run_id, _, _ = prepare_swarm_start(repo, goal="Cancel SLA")
    token = db.acquire_lease("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.update_swarm_run(cancel_run_id, status="PAUSED", lease_token=token)
    db.release_lease(token)

    orig_recover = swarm_mod.reconcile_swarm_git_recovery
    with monkeypatch.context() as mp:
        mp.setattr(swarm_mod, "reconcile_swarm_git_recovery", lambda *a, **kw: (_ for _ in ()).throw(swarm_mod.SwarmError("git glitch")))
        res = cancel_swarm(repo)
        assert res["status"] == "CANCELLED"
        assert db.get_swarm_run(cancel_run_id)["status"] == "CANCELLED"
    tok_c = db.acquire_lease("swarm_ctrl", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    try:
        orig_recover(repo, load_config(repo / ".rika"), db, lease_token=tok_c, allow_cancelled=True, fast_teardown=True)
    finally:
        db.release_lease(tok_c)

    # 2) Live coordinator cancellation obeys 0.25s drain + 0.40s deadline cushion and sets skip_git_recovery when exceeded
    worker_started = asyncio.Event()
    recovery_flags: list[bool] = []
    orig_abort_recover = swarm_mod._recover_aborted_coordinator_state

    def _spy_abort_recover(*args: Any, **kwargs: Any) -> None:
        recovery_flags.append(bool(kwargs.get("skip_git_recovery", False)))
        return orig_abort_recover(*args, **kwargs)

    class _SlowWorkerAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(self, *args: Any, role=None, staging_dir=None, **kwargs: Any) -> TurnResult:
            if role == "orchestrator":
                art = staging_dir / "plan.md"
                art.write_text('```rika-swarm-plan\n{"action":"PLAN","summary":"S","tasks":[{"key":"t1","title":"Slow","allowed_paths":["src/s.py"]}]}\n```', encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=art, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            worker_started.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                await asyncio.sleep(0.32)
                raise
            return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    clean_swarm(repo)
    abort_run_id, _, _ = prepare_swarm_start(repo, goal="Abort SLA")
    with monkeypatch.context() as mp:
        mp.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, ready, **kw: {n: (_SlowWorkerAdapter(n), n) for n in ready})
        mp.setattr(swarm_mod, "_recover_aborted_coordinator_state", _spy_abort_recover)
        coord_task = asyncio.create_task(execute_swarm_coordinator(repo, abort_run_id))
        await asyncio.wait_for(worker_started.wait(), timeout=5.0)
        coord_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await coord_task
        assert db.get_swarm_run(abort_run_id)["status"] == "INTERRUPTED"
        assert recovery_flags and recovery_flags[-1] is True

    # 3) Downstream handoff replay passes bounded handoff_md into dependent worker prompt
    seen_worker_prompts: list[str] = []
    orch_calls = 0

    class _HandoffAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(self, prompt: str, cwd: Path, staging_dir: Path, stream_log_path: Path, mode: Literal["READ_ONLY", "WORKTREE_WRITE"], session_id=None, timeout_sec=300, env=None, on_event=None, on_spawn=None, task_id=None, role=None) -> TurnResult:
            nonlocal orch_calls
            if role == "orchestrator":
                orch_calls += 1
                payload = {"action": "PLAN", "summary": "DAG", "tasks": [
                    {"key": "t1", "title": "Base", "allowed_paths": ["src/m1.py"]},
                    {"key": "t2", "title": "Dependent", "allowed_paths": ["src/m2.py"], "depends_on": ["t1"]},
                ]} if orch_calls == 1 else {"action": "FINISH", "summary": "Done"}
                art = staging_dir / f"r_{orch_calls}.md"
                art.write_text(f"```rika-swarm-plan\n{json.dumps(payload)}\n```", encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=art, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            if role == "worker":
                seen_worker_prompts.append(prompt)
                mod_name = "m1.py" if "(`t1`)" in prompt else "m2.py"
                (cwd / "src").mkdir(parents=True, exist_ok=True)
                (cwd / "src" / mod_name).write_text(f"def fn_{mod_name[:-3]}(): return 1\n", encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            art = staging_dir / f"v_{task_id}.md"
            art.write_text('```rika-verdict\n{"verdict": "FINISHED", "summary": "Clean"}\n```', encoding="utf-8")
            return TurnResult(status="OK", cli_session_id=None, artifact_path=art, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    clean_swarm(repo)
    monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, ready, **kw: {n: (_HandoffAdapter(n), n) for n in ready})
    dag_run_id, _, _ = prepare_swarm_start(repo, goal="Handoff DAG")
    summary = await execute_swarm_coordinator(repo, dag_run_id)
    assert summary.finished_tasks == 2
    assert len(seen_worker_prompts) == 2
    assert 'role="task_handoff"' in seen_worker_prompts[1]
    assert "src/m1.py" in seen_worker_prompts[1]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t3" tests/test_worktrees.py::test_run_git_async_timeout_and_cancel_and_inspect_signature_remove tests/test_db.py::test_finalize_swarm_task_merge_atomic_and_unredacted_keys tests/test_swarm_git.py::test_two_phase_merge_rollback_and_post_commit_guard tests/test_swarm.py::test_abort_teardown_sla_cancel_db_first_and_handoff_replay -v`
Expected: FAIL with missing parameters/methods (`timeout`, `git_timeout`, `run_git_async`, `finalize_swarm_task_merge`, etc.).

- [ ] **Step 3: Implement async/bounded git helpers, DB merge finalizer + columns, two-phase merge critical section, DB-first teardown SLA, and bounded DAG handoffs**

1. In `src/rika/worktrees.py`:
   - Add `timeout: float | None = None` on `run_git(...)`, catching `subprocess.TimeoutExpired` -> `WorktreeOpError`.
   - Add `git_timeout: float | None = None` on `remove_worktree_entry(...)`: inspect `run_git_fn` via `inspect.signature` and pass `timeout=git_timeout` only if `git_timeout is not None` and accepted; catch `(OSError, WorktreeOpError)`.
   - Add `async def run_git_async(cwd: Path, args: list[str], *, timeout: float = 60.0, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]` calling `run_subprocess(["git", "-C", str(cwd), *args], stdin_text="", cwd=cwd, timeout_sec=timeout, env=env)`, translating `OSError`/timeout to `WorktreeOpError` and ensuring process-tree cleanup on `CancelledError`.
2. In `src/rika/db.py`:
   - Add `handoff_md TEXT` and `merged_base_commit TEXT` to `swarm_tasks` (`_SCHEMA_STATEMENTS`, `_ensure_schema_migrations`, `_SWARM_TASK_UPDATABLE_FIELDS`, `_decode_swarm_task_row` defaulting `None`). Verify `"handoff_md"` stays absent from `queries._SWARM_UNREDACTED_KEYS`.
   - Implement `Database.finalize_swarm_task_merge(...) -> bool` inside `_write_tx`: check run is in `("RUNNING", "PAUSING")` and task `status == "VERIFYING"`; if not, return `False`; else atomically finish attempt (`outcome="OK"`, `tier1_status`, `tier1_summary`, `verifier_agent`, `tier2_verdict="FINISHED"`, `tier2_summary`) and update task (`status="FINISHED"`, `handoff_md`, `merged_base_commit`, `merged_commit`, `last_diff_path`, `verifier_agent`, `cross_cli_verified`, `last_feedback`), returning `True`.
3. In `src/rika/swarm.py`:
   - Translate `WorktreeOpError -> SwarmError` on active git operations (`_reset_git_worktree_clean`, `_atomic_merge_under_lock`, `_try_rebase_onto_integration`, `_write_redacted_swarm_diff`, `_run_task_pipeline` setup), while swallowing `(WorktreeOpError, SwarmError, OSError)` in best-effort cleanup (`_run_task_pipeline` `finally:` `worktree prune`/`branch -D` and `reconcile_swarm_git_recovery` `worktree prune`).
   - Delete `self.active_merge_task`, `asyncio.shield`, and `_MERGE_REAP_TIMEOUT_SEC`. Keep `_atomic_merge_under_lock` as `async def _atomic_merge_under_lock(..., diff_text: str = "") -> bool` awaited directly under `self.merge_lock`:
     - **Phase 1 (Cancellable):** Drift rebase (`5.0s`), `rebase --abort` (`1.5s`), diff refresh (`5.0s`) via `worktrees.run_git_async`, then `await self._run_tier1_checks(...)` capturing `final_diff_rel, _, final_diff_text`.
     - **Phase 2 (Zero-`await` Sync Critical Section):** Re-check teardown state; compute `merge_paths = worktrees.diff_tree_status_paths(wt, base_commit, commit_sha, timeout=1.5)` once; compile `handoff_md = compile_task_handoff_md(...)`; run `git merge --ff-only` (`timeout=1.5`); call `db.finalize_swarm_task_merge(...)`; if merge fails or finalize returns `False`, run `git reset --hard <pre_merge_head>` (`timeout=1.5`, never after `LeaseError`); latch `merge_committed = True`; increment `cycle_merged_count`; run `_write_board()`, `harvest_merge_memories(..., merge_paths=merge_paths)` (strictly when `cfg.memory.enabled and final_tier1_status == "PASSED"`), and `sync_memory_md(...)` in independent non-fatal `try/except Exception` guards that re-raise only `LeaseError`.
   - Latch `self._aborted_cleanup` on all abort/heartbeat/teardown/unwind entries; verify teardown state after every `await` in `_run_task_pipeline` (unconditionally after Tier-2 before verdict inspection, and inside `merge_lock`); guard exception demotion with `if not merge_committed:`.
   - Remove `reconcile_swarm_git_recovery(...)` from `_apply_cancel_to_db(...)`. Add `allow_cancelled: bool = False, fast_teardown: bool = False` on `reconcile_swarm_git_recovery`: accept `status == "CANCELLED"` strictly when `allow_cancelled and run.get("cleaned_at") is None and run.get("promoted_at") is None`; plumb `timeout=1.5` and `git_timeout=1.5, retries=1, retry_delay_sec=0.0` when `fast_teardown=True`.
   - Persist SQLite terminal state + controls **before** best-effort `reconcile_swarm_git_recovery(..., fast_teardown=True)` (`try/except (SwarmError, WorktreeOpError, OSError)`, re-raising only `LeaseError`) in `_abort_and_finalize` (`allow_cancelled=True` when `CANCEL`), `_finalize_interrupted`, and `cancel_swarm` (`allow_cancelled=True`).
   - Declare `self.teardown_start: float | None = None`, `self.worker_drain_timed_out: bool = False`, and `self.teardown_cancelled: bool = False` in `_SwarmRuntime.__init__`, assign `self.teardown_start = time.monotonic()` at the top of `runtime.run()` `finally:`, and bound task teardown strictly: cancel/drain `heartbeat_task` first inside a nested guard, then cancel pending workers bounded via `asyncio.wait(..., timeout=0.25)` attaching straggler done-callbacks that call `task.exception()` when `not task.cancelled()` (so `-W error` never sees unretrieved task exceptions), and record `self.worker_drain_timed_out` and `self.teardown_cancelled`.
   - In `execute_swarm_coordinator` abort recovery: read `teardown_start = (runtime.teardown_start if runtime and runtime.teardown_start is not None else time.monotonic())`; never swallow `asyncio.CancelledError`; skip async subprocess reap when `teardown_cancelled or worker_drain_timed_out` (else bound `_reap_active_swarm_subprocesses` to `min(0.25, max(0.0, 0.40 - (time.monotonic() - teardown_start)))`, tracking `reap_cancelled`/`reap_timed_out`); compute `skip_git_recovery = (teardown_cancelled or worker_drain_timed_out or reap_cancelled or reap_timed_out or (time.monotonic() - teardown_start) >= 0.30)`; pass `fast_teardown=True, skip_git_recovery=skip_git_recovery` into `_recover_aborted_coordinator_state` (active `RUNNING`/`PAUSING` run only); release lease in `finally:`.
   - Implement `_build_task_handoff_context(task, all_tasks, *, budget: int) -> str` selecting newest (`id DESC`) `FINISHED` immediate `depends_on` upstreams fitting `budget` (`handoff_total_max_chars = 3000`), rendering in declaration order, substituting `"[Manually overridden to FINISHED; no automated merge diff]"` when empty on manual `OVERRIDE -> FINISHED`, appending a bounded omission note when space allows, and clamping `<= budget`.

- [ ] **Step 4: Run Task 3 tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t3" tests/test_worktrees.py tests/test_db.py tests/test_swarm_git.py tests/test_swarm.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/rika/worktrees.py src/rika/db.py src/rika/swarm.py tests/test_worktrees.py tests/test_db.py tests/test_swarm_git.py tests/test_swarm.py
git commit -m "feat(swarm): two-phase merge critical section, async git, handoffs, and DB-first teardown SLA"
```

---

### Task 4: Pre-Truncation Tier-1 Parser, Security-First Diff Validation, Step-A/Step-B `[SCOPE_ESCALATION]`, Centralized Remediation & Phase Guards

**Files:**
- Modify: `src/rika/worktrees.py:495-645`
- Modify: `src/rika/db.py:206-270,459-479,540-585,2451-2593,2780-2920,3244-3320`
- Modify: `src/rika/swarm.py:138-148,209-398,460-590,1750-1900,3200-3670,4530-4680`
- Modify: `src/rika/queries.py:958-1029`
- Modify: `src/rika/prompts.py:302-375`
- Test: `tests/test_worktrees.py`, `tests/test_db.py`, `tests/test_swarm_git.py`, `tests/test_swarm.py`, `tests/test_queries.py`, `tests/test_prompts.py`

**Interfaces:**
- Consumes: Task 1–3 SQLite + `swarm.py` pipeline, `fs_safety.{assert_contained_file, is_link_or_junction}`, `swarm_schemas.{validate_allowed_paths, path_within_allowed_prefixes}`.
- Produces:
  - `rika.worktrees`: `on_step_output: Callable[[str, RunOutput | None], None] | None = None` on `run_single_check_step` and `run_verification_checks`.
  - `rika.db`: `swarm_task_attempts.tier1_failures_json`, `swarm_tasks.remediated_after_attempt_no`, `swarm_runs.scope_grace_used`, centralized `verifier_agent = None, cross_cli_verified = None` clearing on `update_swarm_task(..., remediate: bool = False)`, `upsert_swarm_tasks`, and bulk `INTERRUPTED` SQL updates.
  - `rika.swarm`: `parse_tier1_failures(text: str, worktree_path: Path) -> list[tuple[str, str]]`, `filter_oos_failures(pairs: list[tuple[str, str]], allowed_paths: list[str]) -> list[tuple[str, str]]`, `parse_porcelain_z_paths(raw_bytes: bytes, *, include_ignored: bool = False)`, security-before-OOS working-tree + `_validate_staged_index_entries`, Step-A/Step-B `[SCOPE_ESCALATION]` + `[OUT_OF_SCOPE_TEST_HINT]`, `scope_grace_used` grace cycle, Step-B `RUNNING` -> Step-C `VERIFYING` + live `verifier_agent` `try/finally` lifecycle, and `prepare_swarm_start` phase/`ERROR` checks.
  - `rika.queries`: `check_swarm_phase_compatibility(db, *, command, error_cls=QueryError, room_id="default")` with `command == "swarm"` checks (`rounds` `status = 'RUNNING'` check before `if not has_swarm_runs: return`).

- [ ] **Step 1: Write failing tests in `tests/test_worktrees.py`, `tests/test_db.py`, `tests/test_swarm_git.py`, `tests/test_swarm.py`, `tests/test_queries.py`, and `tests/test_prompts.py`**

```python
# tests/test_worktrees.py
@pytest.mark.asyncio
async def test_run_verification_checks_on_step_output_captures_untruncated_output(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.proc import RunOutput, get_process_create_time
    from rika.worktrees import run_verification_checks

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    captured: list[tuple[str, str | None]] = []

    async def _fake_step(label: str, argv: list[str], *, on_step_output=None, **kwargs):
        out = RunOutput(exit_code=1, timed_out=False, stdout=("x" * 3000) + "\nFAILED tests/test_a.py::test_1\n", stderr="", duration_ms=5, pid=1, pgid=None)
        if on_step_output:
            on_step_output(label, out)
        return (False, 1, f"{label} failed", 5)

    await run_verification_checks(
        cwd=tmp_path, agent_name="codex", stream_log_path=None,
        lint_cmd=None, test_cmd=["pytest"], check_timeout_sec=10.0,
        slot_env={}, check_lock=None, db=db, lease_token=token,
        check_step_fn=_fake_step,
        on_step_output=lambda lbl, out: captured.append((lbl, out.stdout if out else None)),
    )
    assert captured and "FAILED tests/test_a.py::test_1" in (captured[0][1] or "")
    db.release_lease(token)


# tests/test_db.py
def test_centralized_remediation_and_verifier_attribution_resets(tmp_path: Path) -> None:
    from rika.blackboard import init_blackboard
    from rika.db import Database
    from rika.proc import get_process_create_time

    rika_dir = init_blackboard(tmp_path)
    db = Database(rika_dir / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    run = db.create_swarm_run(
        run_id="r1", goal_md="g", base_branch="main", base_commit="c0",
        integration_branch="rika/swarm/r1/integration", integration_worktree=str(tmp_path),
        orchestrator_agent="agy", verifier_agent="codex", max_total_workers=1, review_plan=False, lease_token=token,
    )
    t1 = db.upsert_swarm_tasks("r1", new_tasks=[{
        "task_key": "t1", "title": "T1", "description": "", "acceptance_criteria": [],
        "allowed_paths": ["src/a.py"], "depends_on": [], "preferred_agent": None, "priority": 100,
    }], updates=[], lease_token=token)[0]
    tid = int(t1["id"])
    db.create_swarm_attempt(tid, "r1", 1, "codex", start_commit="c0", lease_token=token)
    db.update_swarm_task(tid, status="UNFINISHED", retry_count=2, verifier_agent="agy", cross_cli_verified=True, lease_token=token)

    # Rule 1 widening resets retry_count, updates remediated_after_attempt_no, clears verifier attribution
    updated = db.upsert_swarm_tasks("r1", new_tasks=[], updates=[{
        "task_key": "t1", "status": "QUEUED", "allowed_paths": ["src/a.py", "tests/test_a.py"],
    }], lease_token=token)[0]
    assert updated["retry_count"] == 0
    assert updated["remediated_after_attempt_no"] == 1
    assert updated["verifier_agent"] is None and updated["cross_cli_verified"] is None
    db.release_lease(token)


# tests/test_swarm_git.py
def test_validate_staged_index_checks_security_before_oos_and_exempts_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.swarm import parse_porcelain_z_paths, validate_and_commit_worker_diff

    repo = _init_repo(tmp_path, monkeypatch)
    db = Database(repo / ".rika" / "state.sqlite")
    token = db.acquire_lease("swarm", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    c0 = _git(repo, "rev-parse", "HEAD").stdout.strip()

    # Pre-staged out-of-scope symlink (120000) MUST trigger security rejection even when working tree also has OOS changes
    (repo / "src" / "other.py").write_text("OTHER = 2\n", encoding="utf-8")
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input="/etc/passwd", text=True, check=True, capture_output=True).stdout.strip()
    _git(repo, "update-index", "--add", "--cacheinfo", "120000", blob, "outside_link")

    res = validate_and_commit_worker_diff(
        repo_root=repo, worktree_path=repo, start_commit=c0,
        allowed_paths=["src/app.py"], run_id="r1", task_id=1, attempt_no=1,
        db=db, lease_token=token,
    )
    assert res.ok is False
    assert "120000" in (res.error or "") or "symlink" in (res.error or "").lower()
    assert res.violating_paths == ()
    assert res.empty_diff is False
    assert parse_porcelain_z_paths(b"?? src/__pycache__/x.pyc\x00", include_ignored=True) == ["src/__pycache__/x.pyc"]
    db.release_lease(token)


# tests/test_queries.py
def test_check_swarm_phase_compatibility_checks_running_rounds_without_swarm_runs_table(tmp_path: Path) -> None:
    from rika.db import Database
    from rika.proc import get_process_create_time
    from rika.queries import QueryError, check_swarm_phase_compatibility

    db = Database(tmp_path / "state.sqlite")
    db.init_schema()
    db.ensure_default_room()
    token = db.acquire_lease("council", os.getpid(), get_process_create_time(os.getpid()), ttl_sec=60)
    db.create_round(1, 1, "COUNCIL", quorum_required=2, lease_token=token)
    with db.connect() as conn:
        conn.execute("DROP TABLE IF EXISTS swarm_runs")
        conn.commit()
    with pytest.raises(QueryError, match="RUNNING"):
        check_swarm_phase_compatibility(db, command="swarm")
    db.release_lease(token)


# tests/test_prompts.py
def test_orchestrator_and_verifier_protocols_include_coupled_test_and_no_shell_rules() -> None:
    from rika.prompts import _SWARM_ORCHESTRATOR_PROTOCOL, _SWARM_VERIFIER_PROTOCOL

    assert "coupled" in _SWARM_ORCHESTRATOR_PROTOCOL.lower() or "widen" in _SWARM_ORCHESTRATOR_PROTOCOL.lower()
    assert '"allowed_paths"' in _SWARM_ORCHESTRATOR_PROTOCOL.split("task_updates", 1)[1]
    assert "Tier 1" in _SWARM_VERIFIER_PROTOCOL and "shell" in _SWARM_VERIFIER_PROTOCOL.lower()


# tests/test_swarm.py
@pytest.mark.asyncio
async def test_step_a_step_b_scope_escalation_grace_cycle_and_live_verifier_agent_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import swarm as swarm_mod

    repo = _init_swarm_repo(tmp_path, monkeypatch)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_lex.py").write_text("assert False\n", encoding="utf-8")
    _git(repo, "add", "tests/test_lex.py")
    _git(repo, "commit", "-m", "add test_lex")
    # Configure real failing pytest command emitting > 2500 chars before FAILED tests/test_lex.py::test_care
    test_script = tmp_path / "run_check.py"
    test_script.write_text(
        "import sys\nprint('ok ' * 900)\nprint('FAILED tests/test_lex.py::test_care')\nsys.exit(1)\n",
        encoding="utf-8",
    )
    _update_toml(
        repo,
        lambda c: (
            setattr(c.bakeoff, "test_cmd", [sys.executable, str(test_script)]),
            setattr(c.swarm, "max_retries_per_task", 2),
            setattr(c.swarm, "no_progress_cycle_limit", 1),
        ),
    )

    orch_cycle = 0
    saw_grace_used: list[int] = []
    seen_ver_statuses: list[tuple[str, str | None]] = []

    class _ScopeAdapter:
        def __init__(self, name: str) -> None:
            self.agent_name = name

        async def run_turn(self, prompt: str, cwd: Path, staging_dir: Path, stream_log_path: Path, mode: Literal["READ_ONLY", "WORKTREE_WRITE"], session_id=None, timeout_sec=300, env=None, on_event=None, on_spawn=None, task_id=None, role=None) -> TurnResult:
            nonlocal orch_cycle
            if role == "orchestrator":
                orch_cycle += 1
                if orch_cycle == 1:
                    payload = {"action": "PLAN", "summary": "Start", "tasks": [{"key": "t1", "title": "Lex", "allowed_paths": ["src/lex.py"]}]}
                elif "SCOPE_ESCALATION" in prompt:
                    run_now = Database(repo / ".rika" / "state.sqlite").get_swarm_run(scope_run_id)
                    saw_grace_used.append(int(run_now["scope_grace_used"]))
                    payload = {"action": "CONTINUE", "summary": "Widen", "task_updates": [{"task_key": "t1", "status": "QUEUED", "allowed_paths": ["src/lex.py", "tests/test_lex.py"]}]}
                else:
                    payload = {"action": "FINISH", "summary": "Done"}
                art = staging_dir / f"o_{orch_cycle}.md"
                art.write_text(f"```rika-swarm-plan\n{json.dumps(payload)}\n```", encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=art, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            if role == "worker":
                if orch_cycle == 1 and "Attempt Feedback" not in prompt:
                    (cwd / "src" / "lex.py").write_text("X = 1\n", encoding="utf-8")
                elif orch_cycle == 1:
                    pass  # Attempt 2 empty diff -> immediate UNFINISHED [SCOPE_ESCALATION]
                else:
                    (cwd / "tests" / "test_lex.py").write_text("assert True\n", encoding="utf-8")
                    test_script.write_text("print('PASS')\n", encoding="utf-8")
                return TurnResult(status="OK", cli_session_id=None, artifact_path=None, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)
            row = Database(repo / ".rika" / "state.sqlite").get_swarm_task(int(task_id))
            seen_ver_statuses.append((str(row["status"]), row.get("verifier_agent")))
            art = staging_dir / f"v_{task_id}.md"
            art.write_text('```rika-verdict\n{"verdict": "FINISHED", "summary": "Verified"}\n```', encoding="utf-8")
            return TurnResult(status="OK", cli_session_id=None, artifact_path=art, exit_code=0, stderr_snippet="", cooldown_sec=None, duration_ms=5)

    monkeypatch.setattr(swarm_mod.worktrees, "prepare_ready_adapters", lambda cfg, ready, **kw: {n: (_ScopeAdapter(n), n) for n in ready})
    scope_run_id, _, _ = prepare_swarm_start(repo, goal="Escalate OOS test")
    summary = await execute_swarm_coordinator(repo, scope_run_id)
    assert summary.status == "COMPLETED" and summary.finished_tasks == 1
    assert any(st == "VERIFYING" and va is not None for st, va in seen_ver_statuses)
    assert saw_grace_used == [1]
    assert Database(repo / ".rika" / "state.sqlite").get_swarm_run(summary.run_id)["scope_grace_used"] == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t4" tests/test_worktrees.py::test_run_verification_checks_on_step_output_captures_untruncated_output tests/test_db.py::test_centralized_remediation_and_verifier_attribution_resets tests/test_swarm_git.py::test_validate_staged_index_checks_security_before_oos_and_exempts_ignored tests/test_swarm.py::test_step_a_step_b_scope_escalation_grace_cycle_and_live_verifier_agent_reset tests/test_queries.py::test_check_swarm_phase_compatibility_checks_running_rounds_without_swarm_runs_table tests/test_prompts.py::test_orchestrator_and_verifier_protocols_include_coupled_test_and_no_shell_rules -v`
Expected: FAIL.

- [ ] **Step 3: Implement pre-truncation checks, `parse_tier1_failures`, security-first diff validation, Step-A/Step-B `[SCOPE_ESCALATION]`, centralized remediation/verifier resets, Step-B->Step-C `VERIFYING` + `verifier_agent` lifecycle, and phase/`ERROR` checks**

1. In `src/rika/worktrees.py`:
   - Add `on_step_output: Callable[[str, RunOutput | None], None] | None = None` to `run_single_check_step` and `run_verification_checks` (forwarded in `step_kwargs`; invoked with `(label, None)` on `OSError`, `(label, out)` on failure/timeout, omitted on pass). Keep `format_cmd_failure` untouched.
2. In `src/rika/db.py`:
   - Add `tier1_failures_json TEXT` (`swarm_task_attempts`), `remediated_after_attempt_no INTEGER NOT NULL DEFAULT 0` (`swarm_tasks`), and `scope_grace_used INTEGER NOT NULL DEFAULT 0` (`swarm_runs`) across `_SCHEMA_STATEMENTS`, `_ensure_schema_migrations`, updatable sets, and `?mode=ro` decoders.
   - Implement centralized `verifier_agent = None, cross_cli_verified = None` clearing AND Rule 1 widening checks in BOTH `Database.update_swarm_task(..., remediate: bool = False)` and `Database.upsert_swarm_tasks`:
     - In `Database.update_swarm_task`: clear `verifier_agent = None, cross_cli_verified = None` on target `QUEUED`, `RUNNING`, `INTERRUPTED`, or `CANCELLED` when `old_status in ("QUEUED", "RUNNING", "VERIFYING", "INTERRUPTED")` (preserving post-verdict attribution on `FINISHED`/`UNFINISHED`/`INVALID` and when cancelling `REDO`/`UNFINISHED`/`INVALID`). When `allowed_paths_json` changes and both `old_status` and effective target status are in `("QUEUED", "REDO", "UNFINISHED", "INTERRUPTED")` with differing `frozenset` prefixes (Rule 1, including UI/CLI `edit_swarm_task` & `_apply_pending_edit`), OR when `remediate=True` and `old_status in ("REDO", "UNFINISHED", "INTERRUPTED", "INVALID", "CANCELLED")` transitions to `"QUEUED"`, reset `retry_count = 0` and set `remediated_after_attempt_no = max_attempt_no` while clearing `verifier_agent = None, cross_cli_verified = None`.
     - In `Database.upsert_swarm_tasks`: clear `verifier_agent = None, cross_cli_verified = None` on target `QUEUED`; enforce Rule 1 (`allowed_paths` `frozenset` diff when live and target status in `QUEUED | REDO | UNFINISHED | INTERRUPTED` -> reset `retry_count = 0`, `remediated_after_attempt_no = max_attempt_no`, `verifier_agent = None`, `cross_cli_verified = None`), Rule 2 (non-widening `UNFINISHED -> QUEUED` resets `retry_count = 0` + clears verifier attribution while keeping `remediated_after_attempt_no`), and plain `REDO -> QUEUED` (keeps both unchanged while clearing verifier attribution). Clear `verifier_agent = NULL, cross_cli_verified = NULL` in bulk `INTERRUPTED` SQL updates.
3. In `src/rika/swarm.py`:
   - Implement `parse_tier1_failures(text: str, worktree_path: Path) -> list[tuple[str, str]]` (strip ANSI CSI escapes, normalize `\`, strip worktree prefixes, match `FAILED <path>::<node>`, `ERROR collecting <path>`, `File "<path>", line N`, `<path>:<line>(?::\d+)?:`, suppress `"line_error"` if file already has `::node` or `"collect"`, skip `.venv`, `venv`, `node_modules`, `.pytest_cache`, `__pycache__`, `.git`, `.rika` case-insensitively, require `is_link_or_junction` false across parents + `assert_contained_file` regular existing file, cap at `50` sorted unique pairs) and `filter_oos_failures(pairs, allowed_paths)`.
   - Capture failing check output into a `<= 65_536`-char head+tail attempt buffer via `on_step_output`; strip leading `PASS` summaries; force `tier1_failures_json = "[]"` on `[POST_REBASE_RETEST]`.
   - Extend `WorkerDiffCommitResult` with `empty_diff: bool = False` and `violating_paths: tuple[str, ...] = ()`.
   - Add `include_ignored: bool = False` to `parse_porcelain_z_paths`.
   - Split working-tree security checks from `allowed_paths` OOS checks inside `validate_and_commit_worker_diff` + `_validate_staged_index_entries`:
     1. Inspect ALL working-tree `parse_porcelain_z_paths(status_proc.stdout, include_ignored=True)` paths with `_inspect_worktree_path_security(worktree_path, rel)` (`_has_forbidden_segment`, symlinks/junctions, nested `.git`) FIRST.
     2. Check pre-staged index security inside `_validate_staged_index_entries(worktree_path, allowed_paths, env=None, require_non_empty=False)` where security checks (`_has_forbidden_segment` and `_FORBIDDEN_INDEX_MODES` `120000`/`160000`) run across ALL touched entries (`changed_names`, `raw_entries`, `ls-files --stage`) strictly **before** collecting any non-ignored OOS paths (`not _is_ignored_artifact_rel_path(p) and not path_within_allowed_prefixes(p, allowed_paths)`). Return pre-staged OOS paths alongside working-tree OOS paths so Step 3 populates `violating_paths` uniformly if any non-ignored OOS entry was pre-staged.
     3. Collect working-tree `allowed_paths` violations across non-ignored paths (`not _is_ignored_artifact_rel_path(rel)`), merge with any pre-staged OOS paths into `oos_paths`, return `WorkerDiffCommitResult(ok=False, error=..., empty_diff=False, violating_paths=tuple(sorted(oos_paths)))` if non-empty, else run temp-index staging + `_validate_staged_index_entries(..., require_non_empty=True)`. Security/meta/HEAD failures clear `empty_diff=False, violating_paths=()`; clean empty diff sets `empty_diff=True`.
   - Implement Step-A/Step-B `[SCOPE_ESCALATION]` & `[OUT_OF_SCOPE_TEST_HINT]` prefix helper (preserving non-`None` `last_diff_path` on diff-less Step-A rejections; bounding prefix `<= 200` chars), `scope_grace_used` in `_SwarmRuntime.run` (deferring `no_progress_count` check until after `_run_orchestrator_cycle()` returns remediation), explicit `remediate=(to_status == "QUEUED")` at BOTH `override_swarm_task` and `_apply_pending_override`, explicit `remediate=False` in `prepare_swarm_resume()` (resetting `scope_grace_used = 0` only alongside `no_progress_count = 0`), Step-B `RUNNING` -> Step-C `VERIFYING` + live `verifier_agent` write/`try/finally` reset + `_build_override_update_fields` cleanup, and in `prepare_swarm_start`: acquire lease FIRST, call `queries.check_swarm_phase_compatibility(db, command="swarm", error_cls=functools.partial(SwarmError, status_code=409))`, reject `room["status"] == "ERROR"` (`SwarmError(..., status_code=400)`), and move `_resolve_goal_markdown` strictly AFTER those phase/`ERROR` checks.
4. In `src/rika/queries.py`:
   - Update `check_swarm_phase_compatibility` for `command == "swarm"` ensuring local `sqlite_master` `rounds` check executes independently before `if not has_swarm_runs: return`.
5. In `src/rika/prompts.py`:
   - Update `_SWARM_ORCHESTRATOR_PROTOCOL` (coupled existing tests -> widen `allowed_paths` on breaking tasks, additive tests -> `depends_on`; document `allowed_paths` + `depends_on` in `task_updates`) and `_SWARM_VERIFIER_PROTOCOL` (forbid unavailable-shell complaints and false `REDO` when Tier 1 passed).

- [ ] **Step 4: Run Task 4 tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t4" tests/test_worktrees.py tests/test_db.py tests/test_swarm_git.py tests/test_swarm.py tests/test_queries.py tests/test_prompts.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/rika/worktrees.py src/rika/db.py src/rika/swarm.py src/rika/queries.py src/rika/prompts.py tests/test_worktrees.py tests/test_db.py tests/test_swarm_git.py tests/test_swarm.py tests/test_queries.py tests/test_prompts.py
git commit -m "feat(swarm): OOS Tier-1 escalation, security-first diff checks, and centralized remediation"
```

---

### Task 5: `agy` 6-Tuple Telemetry, Line-Buffered `blackboard.StreamingSecretRedactor`, Consistent UI Bundle & Causality-Ordered SSE

**Files:**
- Modify: `src/rika/blackboard.py:27-73`
- Modify: `src/rika/adapters/base.py:108-140,540-620`
- Modify: `src/rika/adapters/agy.py:140-295`
- Modify: `src/rika/ui_server.py:510-575,1030-1155`
- Test: `tests/test_blackboard.py`, `tests/test_adapters.py`, `tests/test_ui_server.py`

**Interfaces:**
- Consumes: Task 2 `queries._read_consistent_ui_bundle`, `blackboard.{_PEM_PRIVATE_KEY_BEGIN_RE, _PEM_PRIVATE_KEY_END_RE, redact_secrets}`.
- Produces:
  - `rika.blackboard.StreamingSecretRedactor` (`_buf`, `_in_pem`, `_discard_until_newline`; `feed(chunk: str) -> str`, `flush() -> str`, `_redact_non_pem_segment(text: str) -> str`).
  - `rika.adapters.base.StreamEvent.delta: bool = False`, 6-tuple `on_stdout_stream_events` support in `CliAdapterBase.run_turn`.
  - `rika.adapters.agy._AgyTurnParser.on_stdout_stream_events(...) -> list[tuple[..., bool]]` (with `on_stdout_events` delegating and slicing `[:5]`) normalizing captions (`Processing prompt`, `Reasoning...`, `Drafting output`, `Turn completed`) while preserving raw `ev.text = f"result status={status or 'UNKNOWN'}"`.
  - `rika.ui_server`: `delta` boolean coercion in `_redact_stream_line`, `stream_endpoint` consistent polling (`swarm -> snapshot -> stream`) + one-shot `run: null` emit.

- [ ] **Step 1: Write failing tests in `tests/test_blackboard.py`, `tests/test_adapters.py`, and `tests/test_ui_server.py`**

```python
# tests/test_blackboard.py
def test_streaming_secret_redactor_boundaries_and_unclosed_pem() -> None:
    from rika.blackboard import StreamingSecretRedactor

    r = StreamingSecretRedactor()
    assert r.feed("token=sk-") == ""
    out2 = r.feed("1234567890abcdef\nOPENAI_KEY=\"supersecretvalue\n")
    assert "sk-1234567890abcdef" not in out2
    assert "OPENAI_KEY=[REDACTED]" in out2
    assert "supersecretvalue" not in out2

    big = r.feed(("x" * 65_540) + "-----BEGIN RSA PRIV")
    assert "... [truncated]" in big or len(big) > 0
    rest = r.feed("ATE KEY-----\nSECRET_KEY_BODY_MATERIAL\n")
    assert "SECRET_KEY_BODY_MATERIAL" not in rest
    flushed = r.flush()
    assert "SECRET_KEY_BODY_MATERIAL" not in flushed
    assert "PRIVATE KEY" not in flushed


# tests/test_adapters.py
def test_agy_6tuple_deltas_normalized_captions_and_preserved_result_text() -> None:
    from rika.adapters.agy import _AgyTurnParser

    p = _AgyTurnParser()
    ev_in = p.on_stdout_stream_events('{"event":"step_update","step_update":{"step_type":"user_input","state":"DONE"}}', mode="READ_ONLY")
    assert ev_in[0][3] == "Processing prompt" and ev_in[0][5] is False
    ev_th = p.on_stdout_stream_events('{"event":"step_update","step_update":{"step_type":"thought","state":"DONE"}}', mode="READ_ONLY")
    assert ev_th[0][3] == "Reasoning..." and ev_th[0][5] is False
    ev_td = p.on_stdout_stream_events('{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"hello"}}', mode="READ_ONLY")
    assert ev_td[0][0] == "stdout" and ev_td[0][3] == "Drafting output" and ev_td[0][5] is True
    ev_ok = p.on_stdout_stream_events('{"event":"result","result":{"status":"SUCCESS"}}', mode="READ_ONLY")
    assert ev_ok[0][1] == "result status=SUCCESS" and ev_ok[0][3] == "Turn completed" and ev_ok[0][5] is False
    ev_err = p.on_stdout_stream_events('{"event":"result","result":{"status":"ERROR","error":"Quota hit"}}', mode="READ_ONLY")
    assert ev_err[0][2] == "error" and "Quota hit" in (ev_err[0][3] or "")


# tests/test_ui_server.py
@pytest.mark.asyncio
async def test_sse_consistent_bundle_causality_order_and_delta_coercion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika import ui_server
    from rika.ui_server import _redact_stream_line, create_ui_app

    # 1) _redact_stream_line coerces truthy/falsy/absent delta strictly to bool
    payload_true = json.loads(_redact_stream_line(json.dumps({"agent_name": "agy", "kind": "stdout", "text": "hi", "delta": True}), replay=False))
    payload_truthy = json.loads(_redact_stream_line(json.dumps({"agent_name": "agy", "kind": "stdout", "text": "hi", "delta": "yes"}), replay=False))
    payload_false = json.loads(_redact_stream_line(json.dumps({"agent_name": "agy", "kind": "stdout", "text": "hi", "delta": False}), replay=False))
    payload_absent = json.loads(_redact_stream_line(json.dumps({"agent_name": "agy", "kind": "stdout", "text": "hi"}), replay=False))
    assert payload_true["delta"] is True and payload_truthy["delta"] is True
    assert payload_false["delta"] is False and payload_absent["delta"] is False

    # 2) stream_endpoint once=1 emits snapshot -> swarm (if run present) -> stream (replay=True)
    _setup_cache_env(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_council_room(repo)
    staging = get_staging_root(repo) / "streams"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "council_r1_a1_agy.ndjson").write_text('{"agent_name":"agy","kind":"stdout","text":"chunk","delta":true}\n', encoding="utf-8")
    app, _, bearer_token = create_ui_app(repo, bound_port=43215)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:43215",
        trust_env=False,
    ) as client:
        resp = await client.get(
            "/api/stream?once=1",
            headers={"Authorization": f"Bearer {bearer_token}"},
        )
        assert resp.status_code == 200
        events = [ln.split(": ", 1)[1] for ln in resp.text.splitlines() if ln.startswith("event: ")]
        assert events[0] == "snapshot"
        assert "stream" in events and events.index("snapshot") < events.index("stream")

        # 3) Persistent SSE polling invokes _read_consistent_ui_bundle even when new_lines is empty
        poll_calls = 0
        from rika.queries import _read_consistent_ui_bundle as _orig_bundle
        def _spy_bundle(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
            nonlocal poll_calls
            poll_calls += 1
            room, sw = _orig_bundle(root)
            if poll_calls >= 2:
                sw = {**sw, "run": None}
                room = {**room, "room": {**room["room"], "current_round": 2}}
            return room, sw
        monkeypatch.setattr(ui_server.queries, "_read_consistent_ui_bundle", _spy_bundle)
        monkeypatch.setattr(ui_server, "_STREAM_POLL_STEPS", 1)
        monkeypatch.setattr(ui_server, "_STREAM_POLL_STEP_SEC", 0.005)
        monkeypatch.setattr(ui_server, "_STATE_POLL_INTERVAL_SEC", 0.0)
        collected: list[str] = []
        async with client.stream("GET", "/api/stream", headers={"Authorization": f"Bearer {bearer_token}"}) as sresp:
            async for line in sresp.aiter_lines():
                if line.startswith("event: "):
                    collected.append(line.split(": ", 1)[1])
                if poll_calls >= 2 and "snapshot" in collected[1:]:
                    break
        assert poll_calls >= 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t5" tests/test_blackboard.py::test_streaming_secret_redactor_boundaries_and_unclosed_pem tests/test_adapters.py::test_agy_6tuple_deltas_normalized_captions_and_preserved_result_text tests/test_ui_server.py::test_sse_consistent_bundle_causality_order_and_delta_coercion -v`
Expected: FAIL (`ImportError: cannot import name 'StreamingSecretRedactor'`, `AttributeError: '_AgyTurnParser' object has no attribute 'on_stdout_stream_events'`).

- [ ] **Step 3: Implement `StreamingSecretRedactor`, `StreamEvent.delta` + `run_turn` redactor flush hooks, `agy` 6-tuple parser + clean captions, and consistent `stream_endpoint`**

1. In `src/rika/blackboard.py`:
   - Implement `_redact_non_pem_segment(text: str) -> str`: mask anchored unclosed-quote `.env` assignments (`<key>=[REDACTED]` stripping the opening quote and skipping values already starting with `[REDACTED]`) strictly before calling `redact_secrets()`.
   - Implement `StreamingSecretRedactor` with exact 3 fields (`_buf: str = ""`, `_in_pem: bool = False`, `_discard_until_newline: bool = False`) matching Spec §5.2 item 1 across `< 65_536` `\n` lines, `>= 65_536` overflow (`_discard_until_newline` discarding overflow until `\n` + emitting `"\n"`, preserving trailing `<= 80`-char split `"-----"`/`"-"` opener prefix), uniform PEM `BEGIN..END`/unclosed-`BEGIN` state machine, and `flush()`.
2. In `src/rika/adapters/base.py`:
   - Add `delta: bool = False` on `StreamEvent`.
   - In `CliAdapterBase.run_turn`: instantiate `StreamingSecretRedactor()`, resolve `on_stdout_stream_events` (6-tuple) fallback to `on_stdout_events` (5-tuple + `False`), feed `delta=True` stdout through the redactor preserving whitespace deltas (`not text.strip()` does NOT drop non-empty deltas), flush redactor (emitting `StreamEvent(kind="stdout", text=flushed, activity=None, detail=None, sub_activity=None, delta=True)` if non-empty) strictly before non-delta `stdout`, before terminal `done`/`error`, and at EOF, without flushing on `stderr`/`status`/`tool`.
3. In `src/rika/adapters/agy.py`:
   - Implement `on_stdout_stream_events` returning 6-tuples `(..., delta)` where `delta=True` strictly on `text_delta`; normalize `user_input` (`"Processing prompt"`), `thought` (`"Reasoning..."`), `text_delta` (`"Drafting output"`), and `is_ok` (`detail="Turn completed"` while keeping `ev.text = f"result status={status or 'UNKNOWN'}"`). Delegate `on_stdout_events` cleanly to `on_stdout_stream_events` slicing `[:5]`.
4. In `src/rika/ui_server.py`:
   - Preserve `delta = bool(out.get("delta", False))` in `_redact_stream_line`.
   - Update `stream_endpoint` to call `queries._read_consistent_ui_bundle(resolved_repo)`: initial `snapshot -> swarm (if run) -> stream (replay=True)`; poll consistent bundle on every tick (even when `new_lines` is empty) AND before any non-empty `new_lines` batch, emitting strictly `swarm -> snapshot -> stream`, swallowing `_SSE_POLL_ERRORS` cleanly on poll ticks, and emitting a one-shot `event: swarm` (`run: null`) on transition from active/existing run to `None`.

- [ ] **Step 4: Run Task 5 tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t5" tests/test_blackboard.py tests/test_adapters.py tests/test_ui_server.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 5**

```powershell
git add src/rika/blackboard.py src/rika/adapters/base.py src/rika/adapters/agy.py src/rika/ui_server.py tests/test_blackboard.py tests/test_adapters.py tests/test_ui_server.py
git commit -m "feat(telemetry): add agy 6-tuple deltas, StreamingSecretRedactor, and consistent SSE order"
```

---

### Task 6: Chibi Mecha Workshop Bots (`Option A`) & Live-Test UI Polish Fixes

**Files:**
- Modify: `src/rika/static/index.html:160-250,350-370`
- Modify: `src/rika/static/styles.css`
- Modify: `src/rika/static/app.js:1983-4278`
- Modify: `tests/test_ui_static.py:2800-2900,3148-3185,3935-3955,4080-4190`

**Interfaces:**
- Consumes: Task 4 `swarm_tasks.{status == "VERIFYING", verifier_agent}` + Task 5 `StreamEvent.delta` + synchronized `swarm -> snapshot -> stream` SSE events.
- Produces: Pure-DOM `buildChibiBotSvg()`, `_topoRefs` in-place keyed topology reconciler (`resolveChibiBotState`, `resolveAgentAdapter`, Verifier precedence chain, `swarmActivity` failover/cleanup), `resolveActiveStagePhase(snapshot)`, delta-coalescing `appendStreamLine()`, external-lease `evaluateSwarmButton()` lockout + dual-refresh on `2xx`/`409`, `"Attention"` queue filter/arc (`syncQueueFilterChips()` + `buildSwarmRedoArc`).

- [ ] **Step 1: Update `.orb-*`/`leasedState`/`"Attention"` assertions and add failing Chibi/UI-polish tests in `tests/test_ui_static.py`**

Update `tests/test_ui_static.py`:
- Replace `.orb-*` CSS checks (`2805-2828` and `2895`) and Node VM orb assertions (`3150-3182`) with Chibi SVG assertions (`.chibi-bot-svg`, `viewBox="0 0 180 140"`, `0` `<defs>` IDs, compositor-only `@keyframes`, `display:` before `.hidden`).
- Update `leasedState` (`3939-3949`) so external lease (`run.status !== "RUNNING" && run.status !== "PAUSING"` with `lease_active = true`) locks mutating `data-swarm-action` controls while live run leaves `"pause"`/`"pause-now"`/`"cancel"` enabled.
- Extend the Node VM test in `tests/test_ui_static.py` (inside `test_app_js_option_c_swarm_cockpit_controls_role_keying_and_draft_preservation`, executed via `_run_app_js_in_node(node_script)`) with concrete runnable assertions using `collectByClass`/`collectByTag`:
```javascript
  // Wave 8 Chibi SVGs & in-place _topoRefs identity
  const allSvgs = collectByTag(elements["cyber-dojo-stage"], "svg").concat(collectByTag(elements["swarm-topology"], "svg"));
  for (const svgEl of allSvgs) {
    if (svgEl.classList && svgEl.classList.contains("chibi-bot-svg")) {
      assert.strictEqual(svgEl.getAttribute("viewBox"), "0 0 180 140");
      assert.strictEqual(collectByTag(svgEl, "defs").length, 0);
    }
  }
  const initialWorkerSvg = collectByClass(elements["swarm-topology"], "swarm-worker-card").map((c) => collectByClass(c, "chibi-bot-svg")[0])[0];
  currentSwarmState.tasks[0].status = "VERIFYING";
  currentSwarmState.tasks[0].verifier_agent = "claude";
  currentSwarmState.run.cycle_count += 1;
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  const afterWorkerSvg = collectByClass(elements["swarm-topology"], "swarm-worker-card").map((c) => collectByClass(c, "chibi-bot-svg")[0])[0];
  assert.strictEqual(afterWorkerSvg, initialWorkerSvg, "SVG DOM must reconcile in place");

  // Wave 8 delta stream coalescing, 512-char wrap, clear-stream reset
  const feedEl = elements["sse-stream-feed"];
  const beforeLen = feedEl.children.length;
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "hel", delta: true, timestamp: "12:00:00Z", replay: false }) });
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "lo\n", delta: true, timestamp: "12:00:01Z", replay: false }) });
  assert.strictEqual(feedEl.children.length, beforeLen + 1);
  assert.ok(feedEl.children[feedEl.children.length - 1].textContent.includes("hello"));
  latestEventSource.emit("stream", { data: JSON.stringify({ agent_name: "agy", kind: "stdout", text: "x".repeat(600), delta: true, timestamp: "12:00:02Z", replay: false }) });
  assert.strictEqual(feedEl.children.length >= beforeLen + 3, true);

  // Wave 8 resolveActiveStagePhase, "Attention" label & arc
  const runningCritSnap = JSON.parse(JSON.stringify(currentState));
  runningCritSnap.room.phase = "COUNCIL";
  runningCritSnap.rounds.push({ round_no: 2, mode: "CRITIQUE", status: "RUNNING" });
  latestEventSource.emit("swarm", { data: JSON.stringify({ run: null, tasks: currentSwarmState.tasks, controls: currentSwarmState.controls, attempts: currentSwarmState.attempts, board_md: currentSwarmState.board_md }) });
  latestEventSource.emit("snapshot", { data: JSON.stringify(runningCritSnap) });
  assert.ok(elements["stage-phase-banner"].textContent.includes("CRITIQUE"));
  assert.ok(elements["swarm-filter-redo"].textContent.startsWith("Attention"));
  latestEventSource.emit("swarm", { data: JSON.stringify(currentSwarmState) });
  const redoLbl = collectByClass(elements["swarm-topology"], "swarm-redo-label")[0];
  assert.ok(redoLbl.textContent.includes("RE-DO / ATTENTION") && redoLbl.textContent.includes("stalled:"));
```

- [ ] **Step 2: Run `tests/test_ui_static.py` to verify new/updated tests fail**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t6" tests/test_ui_static.py -v`
Expected: FAIL on updated Chibi/UI-polish assertions.

- [ ] **Step 3: Implement `index.html`, `styles.css`, `app.js`, and `tests/test_ui_static.py`**

1. In `src/rika/static/index.html`:
   - Keep exact `6` `role="tab"` tabs intact (`Artifacts | Bake-Off | Swarm | Decisions | History | Brief`).
   - Rename `#swarm-filter-redo` text (`index.html:358`) to `"Attention (0)"` keeping `data-swarm-filter="REDO"`.
2. In `src/rika/static/styles.css`:
   - Prune `.orb-*` CSS classes and add `.chibi-bot-svg`, role layers (`.chibi-role-*`), adapter trims (`[data-adapter]`), and reactive states (`[data-bot-state]`, `[data-bot-active="true"]`).
   - Gate animated motions on `[data-bot-active="true"] .rika-anim`, static fault visor on `[data-bot-state="fault"]`, and smoke/sparks strictly on `.card-fault-active` (preserving `cooldown` vs settled `error` invariants).
   - Keep `>= 8` compositor-only `@keyframes` (`transform`/`opacity`, `>= 0.5s`, `--rika-delay`, `body.motion-paused .rika-anim`) inside `@media (prefers-reduced-motion: no-preference)`.
   - Place ALL `display:` rules strictly **above** `.hidden { display: none; }`.
3. In `src/rika/static/app.js`:
   - Replace `buildMechaOrbSvg()` with pure-DOM `buildChibiBotSvg()` (`createElementNS`, `viewBox="0 0 180 140"`, `0` `<defs>` IDs, `0` `innerHTML`/`style.*`, toggled role layers) wired across `.cyber-card`, `.swarm-node-orchestrator`, `.swarm-node-verifier` (adding bot host + ticker + pre-allocated `.hidden` badges), and `.swarm-worker-card`.
   - Implement exact 11->6 `ActivityState` mapping (`idle`, `thinking`, `coding`, `verifying`, `fault`, `done`), `data-adapter` resolution from `lastSnapshot.agents` (`"neutral"` fallback), in-place keyed `renderSwarmTopology` + `_topoRefs` (`(runId, baseOrchAgent, baseVerAgent, activeTaskIds | "standby")`), `renderSwarmTopology(lastSwarmState)` call inside `applySnapshot()`, Verifier Precedence Chain (`liveEntry.agentName -> primaryTask.verifier_agent -> run.verifier_agent -> standbyVerAgent`), standby card states, `swarmActivity` reset on `run.id` change, failover retirement, and live/replay ownership checks per Spec §5.1.
   - Implement `resolveActiveStagePhase(snapshot)` shared across `deriveStageModel()`, `renderStage()`, and `syncStageBanner()`.
   - Implement `appendStreamLine` delta coalescing (checking `lastStreamLineEl && lastStreamLineEl.parentNode === feed`), `512`-char wrap, newline closing, and pointer reset inside `#clear-stream-btn` and `MAX_STREAM_LINES` eviction.
   - Update `evaluateSwarmButton` (`"diff"` first, `!state` / `actionInFlight`, external lease `Boolean(state.lease_active) && !isLiveRun`, `room.status === "ERROR"`), refresh `[fetchState(), fetchSwarmState()]` on `2xx`/`409`.
   - Update BOTH `syncQueueFilterChips()` (`label: "Attention"`) AND `buildSwarmRedoArc(redoCount, stalledCount, pendingControlCount)` (`"RE-DO / ATTENTION (redo: X | stalled: Y | pending: Z)"`).

- [ ] **Step 4: Run Task 6 + UI server tests to verify they pass**

Run: `uv run --offline pytest --basetemp "$env:TEMP\rika-w8-t6" tests/test_ui_static.py tests/test_ui_server.py -v -W error`
Expected: PASS (`0` failures, `0` warnings).

- [ ] **Step 5: Commit Task 6**

```powershell
git add src/rika/static/index.html src/rika/static/styles.css src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat(ui): add Chibi Mecha Workshop Bots and live-test telemetry/cockpit fixes"
```

---

### Task 7: Docs, Version Bump (`0.6.0`), `SKILL.md`, Verification Gates, Live Dogfood & Release Packaging

**Files:**
- Modify: `pyproject.toml`, `src/rika/__init__.py`
- Modify: `src/rika/skills/rika/SKILL.md`, `README.md`, `ROADMAP.md`, `docs/designs/RIKA_ARCHITECTURE_SPEC.md`, `docs/CHECKPOINTS.md`
- Test: `tests/test_skill.py` + full test suite

- [ ] **Step 1: Bump version `0.5.0 -> 0.6.0` and update documentation (`src/rika/skills/rika/SKILL.md`, `README.md`, `ROADMAP.md`, `RIKA_ARCHITECTURE_SPEC.md` Rev 1.6)**

- Update `version = "0.6.0"` in `pyproject.toml` and `__version__ = "0.6.0"` in `src/rika/__init__.py`.
- Document `.rika/MEMORY.md` and `rika memory list|clear` in `src/rika/skills/rika/SKILL.md` (keeping `< 500` lines and passing all `tests/test_skill.py` assertions).
- Update `README.md`, `ROADMAP.md`, and `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.6: Wave 8 empirical domain memory, DAG handoffs, Step-A/Step-B OOS escalation, Chibi Workshop Bots).

- [ ] **Step 2: Run full offline suite & `uv lock --check --offline`**

Run:
```powershell
uv lock --check --offline
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --offline pytest -v -W error --basetemp "$env:TEMP\rika-w8-full"
```
Expected: `uv lock --check --offline` exits `0`; ALL tests pass with `0` failures, `0` warnings, `0` skips.

- [ ] **Step 3: Execute mandatory Wave 8 boundary gates (`docs/LIFECYCLE_GATES.md`)**

1. **Drift Report & Code Review:** Run `egm` drift comparison against `RIKA_ARCHITECTURE_SPEC.md` + Wave 8 spec (`0` unapproved drifts) and `superpowers:requesting-code-review`.
2. **SonarQube MCP Gate:** Inspect Rika codebase quality/security via `sonarqube` MCP server (`search_sonar_issues_in_projects`, `search_security_hotspots`, `get_project_quality_gate_status`) or `sonar` CLI if permitted (`0` open Blocker/Critical issues).
3. **Wheel Build & Global Tool Smoke:**
```powershell
uv build --wheel --offline --out-dir "$env:TEMP\rika-wheel-v060"
```
4. **Live 2-Run Expression-Evaluator Dogfood & Chrome DevTools E2E (`browser` subagent):**
   - Run 1 (Council -> Critique -> Lock -> 3-task Swarm) and Run 2 (`^` & unary minus) on a clean temporary repo in `$env:TEMP\rika-live-v060`, verifying Run 1 -> Run 2 domain memory injection, upstream `handoff_md`, Step-A/Step-B `[SCOPE_ESCALATION]` behavior, and clean Chibi UI animations / coalescing / banner / `"Attention"` telemetry in Chrome DevTools (`0` console/CSP/page errors), then clean up temp repo.

- [ ] **Step 4: Record Wave 8 Checkpoint & Final Release Commit**

- Update `docs/CHECKPOINTS.md` with exact Wave 8 (`v0.6.0`) test counts, wheel path/status, SonarQube result, live dogfood verification summary, and clean exit status.
- Commit cleanly on `main`:
```powershell
git add pyproject.toml src/rika/__init__.py src/rika/skills/rika/SKILL.md README.md ROADMAP.md docs/
git commit -m "chore(release): finalize Wave 8 (v0.6.0) docs, version bump, and checkpoints"
```

---

## Plan Self-Review Checklist
1. **Spec Coverage (`2026-12-17-wave8-persistent-memory-and-chibi-bots-design.md` v17):**
   - Deliverable 1 (§2.1–2.7): Covered across Tasks 1–2 (`MemoryConfig`, `BudgetConfig`, `sanitize_untrusted_text`, backtick/`task_key` rules, `domain_memories`, `_is_lease_active_conn` via `_is_lease_row_live`, containment preflight, `.rika/MEMORY.md`, explicit Channel A/B harvesting templates + Step-0 `diff_tree_status_paths`, `prompts.py` prefix/role placements, `queries.py` shared-snapshot `_read_consistent_ui_bundle`/`read_memory_state`, lazy `rika memory` + `cli.py:init()`).
   - Deliverable 2 (§3): Covered in Task 3 (additive `handoff_md`/`merged_base_commit`, async `run_git_async`/`timeout`/`inspect.signature` `git_timeout`, two-phase `_atomic_merge_under_lock` without `asyncio.shield` + `finalize_swarm_task_merge`, `WorktreeOpError -> SwarmError` vs cleanup swallowing, DB-first `_apply_cancel_to_db`/`_abort_and_finalize`/`cancel_swarm` + `allow_cancelled` + `fast_teardown`, shared `runtime.teardown_start` for `0.25s` drain + `0.40s` deadline cushion v17 Minor #1, `3000`-char `task_handoff` replay).
   - Deliverable 3 (§4): Covered in Task 4 (`on_step_output`, `tier1_failures_json`, `remediated_after_attempt_no`, `scope_grace_used`, `parse_tier1_failures`/`filter_oos_failures`, security-before-OOS working-tree + index validation v17 Minor #2 + ignored OOS exemption, Step-A/Step-B `[SCOPE_ESCALATION]`/`REDO`/`QUEUED` matrix, centralized verifier clearing + Rule 1/Rule 2, `prepare_swarm_start` + `sqlite_master` `rounds` check, Orchestrator & Verifier prompt updates).
   - Deliverable 4 (§5.1–5.2): Covered in Tasks 4, 5, and 6 (Step-B `RUNNING` -> Step-C `VERIFYING` + live `verifier_agent` write/`try/finally` reset, `agy` 6-tuple deltas + clean captions, 3-field `StreamingSecretRedactor`, consistent causality-ordered SSE + `run: null` emit, pure-DOM `viewBox="0 0 180 140"` Chibi bots + `_topoRefs` in-place reconciliation, `resolveActiveStagePhase`, `appendStreamLine` coalescing, `evaluateSwarmButton` external-lease lockout, `"Attention"` rail & `syncQueueFilterChips()`).
   - Release & Gates (§6): Covered in Task 7 (`0.6.0` bump, `src/rika/skills/rika/SKILL.md`, `README.md`, `ROADMAP.md`, `RIKA_ARCHITECTURE_SPEC.md`, `CHECKPOINTS.md`, offline `pytest -W error`, `egm-drift-report`, `requesting-code-review`, SonarQube MCP, wheel build, live 2-run + Chrome DevTools dogfood).
2. **Type & Interface Consistency:** Verified against `src/rika/db.py` (`upsert_session`, `get_active_session`, `create_swarm_run`, `create_swarm_attempt`, `create_round`, `_is_lease_row_live`, `tier2_summary`), `src/rika/queries.py` (`_collect_room_state_in_snapshot`, `_read_swarm_state_in_snapshot`), `src/rika/swarm.py` (`_inspect_worktree_path_security` before OOS), and `src/rika/static/` (`syncQueueFilterChips`).
3. **Review Focus Coverage:** All 5 high-risk failure modes are explicitly pinned to concrete runnable tests inside Tasks 1–6.
