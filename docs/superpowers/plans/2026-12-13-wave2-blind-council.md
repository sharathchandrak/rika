# Wave 2 Blind Council Loop (`council`, `critique`, `retry`, `lock`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Rika's Wave 2 Blind Council orchestration loop (`db.py` + `blackboard.py` Wave 2 extensions, `cleanliness.py`, `prompts.py`, `orchestrator.py`, `lock.py`, and `rika council|critique|retry|lock` CLI commands) under strict Red-Green TDD.

**Architecture:** All multi-agent discussion rounds execute concurrently in strictly `READ_ONLY` adapter mode under an acquired SQLite room lease (with `15`s background heartbeat renewal), staging raw/turn outputs out-of-tree under `get_staging_root(repo_root)`. Pre/post SHA-256 repo cleanliness verification gates atomic `.rika/artifacts/` and `.rika/deltas/` publishing; `rika retry` preserves blind independence across both `PARTIAL_OK` and `QUORUM_NOT_MET` rounds; and `rika lock` validates single-decision budgets, commits canonical rulings to SQLite `decisions`, regenerates `DECISIONS.md`, increments `decisions_rev`, and archives active `agent_sessions`.

**Tech Stack:** Python 3.14.3 (`uv`), `typer==0.29.3` (Click-free; verified via `context7` and `.venv`), `pydantic>=2.14.4`, `psutil>=7.2.2`, `pytest>=9.2.0`, stdlib `asyncio` / `sqlite3` / `hashlib` / `shlex` / `subprocess`.

**Spec:** [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1) and [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md).

## Global Constraints

- **Strict Read-Only Discussion Ownership:** During `council`, `critique`, and `retry`, agents never write to `.rika/` or the repository; Rika alone publishes `.rika/artifacts/r<N>_<agent>.md`, `.rika/deltas/r<N>_delta.md`, `DECISIONS.md`, and `MANIFEST.md` via `atomic_write_text`.
- **Zero LLM Self-Repair:** `RIKA:BRIEF` extraction/fallback and `r<N>_delta.md` compilation must spend 0 extra LLM calls (`extract_brief`, `compile_round_delta`).
- **Room Lease Fencing & Heartbeat:** Mutating commands acquire a room lease (`60`s TTL), renew `heartbeat_at`/`expires_at` every `15`s in a background task (aborting the run if `LeaseError` occurs), re-verify `assert_lease_held` before atomic `.rika/` publishes, and pass `lease_token` to every mutating `Database` call (`BEGIN IMMEDIATE`).
- **Deterministic Character Budgets:** Reject `BRIEF.md` / `[task]` exceeding `brief_max_chars` (`2000`), reject single decisions exceeding `decisions_max_chars` (`4000`) before mutating SQLite or archives, enforce `manifest_max_chars` (`1200`) truncating oldest non-current round lines first, and cap deltas at `delta_per_agent_max_chars` (`1200`).
- **5-Condition Adaptive Resume & Watermarks:** Reuse `cli_session_id` only when `bool(cli_session_id)` AND `last_turn_status == 'OK'`, elapsed `<= session_cache_ttl_sec` (`270`s), normalized `cwd` unchanged, `session.decisions_rev == room.decisions_rev`, `turn_count < max_session_turns` (`6`), and `--fresh` is not set; inject only unread `round_deltas` (`seq > last_seen_seq`) deduplicated to latest `attempt_no` per `round_no`, and record `last_seen_seq` as the highest `seq` *delivered into* that agent's turn.
- **Typer 0.29.3 Editor Note:** `typer==0.29.3` is Click-free (`typer.edit` and `click` do not exist); `rika lock --edit` launches `$VISUAL` / `$EDITOR` / platform default (`notepad` on Windows, `vi` on POSIX) via explicit `subprocess.run` argument arrays (never `shell=True`), using `shlex.split(..., posix=(sys.platform != "win32"))`.

## Review Focus

1. **Repo Cleanliness Taint Detection & Rollback (`cleanliness.py` + `orchestrator.py`):** Modifying an already-dirty tracked file (same `git status` line, changed SHA-256) or dropping a file into `.rika/` during a `READ_ONLY` round must taint the round (`status='FAILED'`, `rooms.status='ERROR'`) and refuse to publish `.rika/artifacts/` or `.rika/deltas/` (tested in Task 2 & Task 4).
2. **Watermark Deduplication Across `rika retry` (`db.py` + `prompts.py` + `orchestrator.py`):** If Round 1 compiled `attempt_no=1` (`seq=1`) and was retried into `attempt_no=2` (`seq=2`), a resumed agent whose `last_seen_seq=0` must receive only `attempt_no=2` for `round_no=1`, while a fresh `CRITIQUE` in Round `>= 3` injects only `round_no == N - 1`'s latest attempt (tested in Task 1 & Task 6).
3. **Quorum + `straggler_grace_sec` Termination & Session Archival (`orchestrator.py`):** Once `succeeded_count >= effective_quorum`, remaining slow agents get `min(straggler_grace_sec, remaining_round_budget)` before process-tree termination, their `agent_sessions` are archived (`is_active=0`), `agent_health` records `ERROR` (`last_error='TIMEOUT'`), and the round finishes `PARTIAL_OK` (tested in Task 4).
4. **Isolated `HEAD` Worktree `rika retry` (`PARTIAL_OK` & `QUORUM_NOT_MET`) & Cold Critic Late Joiner (`orchestrator.py` + `prompts.py`):** Retrying a failed agent on a `PARTIAL_OK` Round 1 must execute in a temporary `HEAD` worktree (or clean temp dir when `HEAD` is unborn) without `.rika/artifacts/r1_*.md` or Round `N` `MANIFEST.md` entries visible; retrying `QUORUM_NOT_MET` must merge prior staged `TURN_OK` outputs and promote `current_round`/`phase` once quorum is reached; and a recovered agent joining `critique` with no prior `TURN_OK` in `round_no < N` must receive the Independent Cold Critic prompt (tested in Task 3 & Task 4).
5. **Single-Decision Budget Rejection & `DECISIONS.md` Rollover on `rika lock` (`lock.py` + `blackboard.py`):** `rika lock` must reject a single decision whose unarchived formatted output exceeds `decisions_max_chars` without modifying SQLite or `archive_path`, parse `--supersedes D-1` or `1`, roll superseded/oldest entries into `.rika/archive/decisions_archive.md`, increment `decisions_rev`, advance `rooms.phase` to `LOCKED`, and archive active `agent_sessions` while preserving `agent_health` cooldowns (tested in Task 5).

---

### Task 1: Wave 2 State & Blackboard Extensions (`db.py`, `blackboard.py`)

**Files:**
- Modify: `src/rika/db.py`
- Modify: `src/rika/blackboard.py`
- Test: `tests/test_db.py`
- Test: `tests/test_blackboard.py`

**Interfaces:**
- Consumes from Wave 1 `src/rika/db.py`: `Database` (`connect`, `_write_tx`, `assert_lease_held`, `get_room`, `list_decisions`, `log_event`, `_format_utc`, `_utc_now`), `LeaseError`.
- Consumes from `src/rika/blackboard.py`: `_assemble_decisions_doc`, `redact_secrets` (imported lazily inside `Database.log_event` to avoid top-level circular import since `blackboard.py` imports `Database`).
- Produces on `src/rika/blackboard.py`:
  - `format_decisions_doc(decisions: list[dict[str, Any]]) -> str` (renders unarchived `# Locked Decisions` doc via `_assemble_decisions_doc(decisions, set())` with zero disk/archive side effects, for single-decision budget validation)
- Produces on `src/rika/db.py`:
  - `PhaseTransitionError(ValueError)`
  - `ALLOWED_PHASE_TRANSITIONS: dict[str, frozenset[str]]` (`INIT -> {"COUNCIL"}`, `COUNCIL -> {"CRITIQUE", "LOCKED"}`, `CRITIQUE -> {"CRITIQUE", "LOCKED"}`, `LOCKED -> {"LOCKED", "CRITIQUE", "BAKEOFF"}`, `BAKEOFF -> {"LOCKED", "BAKEOFF"}`)
  - `Database.create_round(round_no: int, attempt_no: int, mode: Literal["COUNCIL", "CRITIQUE"], quorum_required: int, lease_token: str, room_id: str = "default") -> int` (returns `rounds.id`)
  - `Database.finish_round(round_no: int, status: Literal["PARTIAL_OK", "COMPLETED", "QUORUM_NOT_MET", "FAILED"], succeeded_count: int, lease_token: str, room_status: Literal["IDLE", "ERROR"] = "IDLE", new_phase: str | None = None, current_round: int | None = None, room_id: str = "default") -> None`
  - `Database.record_round_delta(round_no: int, attempt_no: int, delta_path: str, content_md: str, lease_token: str, room_id: str = "default") -> int`
  - `Database.get_unread_deltas(last_seen_seq: int, room_id: str = "default") -> list[dict[str, Any]]` (only rows with `seq > last_seen_seq`, deduplicated to highest `attempt_no` per `round_no`, ordered `round_no ASC`)
  - `Database.get_round_delta(round_no: int, room_id: str = "default") -> dict[str, Any] | None` (latest `attempt_no` row for `round_no`)
  - `Database.list_round_agent_outcomes(round_no: int, room_id: str = "default") -> dict[str, dict[str, Any]]` (latest per-agent row in `('TURN_OK', 'TURN_RATE_LIMITED', 'TURN_TIMEOUT', 'TURN_ERROR', 'COOLDOWN_SKIPPED')` for `round_no` where `author != 'rika'`)
  - `Database.has_prior_turn_ok(agent_name: str, before_round_no: int, room_id: str = "default") -> bool` (`SELECT 1 FROM events WHERE room_id = ? AND author = ? AND type = 'TURN_OK' AND round_no < ? LIMIT 1`)
  - `Database.lock_decision(title: str, body: str, supersedes_id: int | None, lease_token: str, room_id: str = "default") -> tuple[int, int, list[dict[str, Any]]]`
  - `Database.archive_all_sessions(lease_token: str, room_id: str = "default") -> int`
  - Update `Database.log_event(self, round_no: int | None, author: str, event_type: str, summary_md: str | None = None, artifact_path: str | None = None, exit_code: int | None = None, duration_ms: int | None = None, lease_token: str | None = None, room_id: str = "default") -> int` (keeping valid parameter ordering; when `round_no is None`, look up `rooms.current_round` inside `_write_tx`; apply `redact_secrets(summary_md)` lazily inside `log_event` when `summary_md is not None`).

- [ ] **Step 1: Write failing Wave 2 DB & blackboard tests in `tests/test_db.py` and `tests/test_blackboard.py`**

```python
def test_unread_deltas_deduplicates_retry_attempts_by_round(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema(); db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    seq1 = db.record_round_delta(1, 1, ".rika/deltas/r1_delta.md", "attempt 1", tok)
    seq2 = db.record_round_delta(1, 2, ".rika/deltas/r1_delta.md", "attempt 2", tok)
    seq3 = db.record_round_delta(2, 1, ".rika/deltas/r2_delta.md", "round 2", tok)
    unread_all = db.get_unread_deltas(0)
    assert [(r["round_no"], r["attempt_no"], r["seq"]) for r in unread_all] == [(1, 2, seq2), (2, 1, seq3)]
    assert db.get_unread_deltas(seq1) == unread_all
    assert db.get_unread_deltas(seq3) == []
    assert db.get_round_delta(1)["attempt_no"] == 2

def test_create_round_allows_rerun_after_failed_or_quorum_not_met_and_filters_rika_outcomes(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema(); db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.log_event(1, "rika", "TURN_ERROR", "system note", lease_token=tok)
    db.log_event(1, "agy", "TURN_OK", "ok", artifact_path="staged.md", lease_token=tok)
    assert list(db.list_round_agent_outcomes(1).keys()) == ["agy"]
    db.finish_round(1, "QUORUM_NOT_MET", 1, tok)
    db.create_round(1, 2, "COUNCIL", 2, tok)
    assert db.get_latest_round()["attempt_no"] == 2
    assert db.get_latest_round()["status"] == "RUNNING"

def test_lock_decision_validates_phase_supersedes_and_archives_sessions(tmp_path: Path):
    db = Database(tmp_path / "state.sqlite")
    db.init_schema(); db.ensure_default_room()
    tok = db.acquire_lease("council", os.getpid(), None)
    with pytest.raises(PhaseTransitionError):
        db.lock_decision("Too early", "Still in INIT", None, tok)
    db.create_round(1, 1, "COUNCIL", 2, tok)
    db.finish_round(1, "COMPLETED", 2, tok, new_phase="COUNCIL", current_round=1)
    db.upsert_session("agy", "sess-1", 1, 1, 0, str(tmp_path), "OK", "2026-12-13T00:00:00Z", tok)
    db.set_agent_health("codex", "RATE_LIMITED", cooldown_until="2099-01-01T00:00:00Z", last_error="429", lease_token=tok)
    with pytest.raises(LookupError):
        db.lock_decision("Bad ref", "Missing target", 99, tok)
    d_id, rev, decisions = db.lock_decision("Use WAL", "Canonical SQLite", None, tok)
    assert d_id == 1 and rev == 1 and len(decisions) == 1
    assert db.get_room()["phase"] == "LOCKED"
    assert db.get_active_session("agy") is None
    assert db.get_agent_health("codex")["status"] == "RATE_LIMITED"
```

And in `tests/test_blackboard.py`:
```python
def test_format_decisions_doc_measures_without_archiving_or_truncating(tmp_path: Path):
    doc = format_decisions_doc([{"id": 1, "title": "Big", "body": "x" * 5000, "supersedes_id": None, "locked_at": "2026-12-13T00:00:00Z"}])
    assert len(doc) > 5000
    assert "[archived]" not in doc
```

- [ ] **Step 2: Run tests to verify failure**
Run: `uv run pytest tests/test_db.py tests/test_blackboard.py -k "unread_deltas or create_round or lock_decision or format_decisions_doc" -v`
Expected: FAIL (`AttributeError` / `ImportError`).

- [ ] **Step 3: Implement `format_decisions_doc` in `src/rika/blackboard.py` and Wave 2 `Database` methods in `src/rika/db.py`**
  - In `create_round`: check any existing `rounds` row for `(room_id, round_no)`. If absent, `INSERT`; if present and `status in ("FAILED", "QUORUM_NOT_MET", "PARTIAL_OK")` (and `attempt_no > existing["attempt_no"]`), `UPDATE` `attempt_no`, `mode`, `quorum_required`, `status='RUNNING'`, `succeeded_count=0`, `started_at=now`, `finished_at=NULL`; otherwise raise `ValueError`. Always set `rooms.status='RUNNING'` and return `rounds.id`.
  - In `finish_round`: validate `new_phase` (if `new_phase is not None` and `new_phase != current_phase`, require `new_phase in ALLOWED_PHASE_TRANSITIONS[current_phase]`, else raise `PhaseTransitionError`), update `rounds`, and update `rooms`.
  - Factor connection-scoped private helpers `_archive_all_sessions(conn, room_id, archived_at) -> int` and `_insert_event(conn, ...)` (applying lazy `from rika.blackboard import redact_secrets` to `summary_md` when non-`None`) shared by `archive_all_sessions`, `log_event`, and `lock_decision` so `lock_decision` never calls `self._write_tx()` re-entrantly inside an open `BEGIN IMMEDIATE`.
  - In `lock_decision`: require `"LOCKED"` valid from `current_phase` (allowing `LOCKED -> LOCKED`), validate `supersedes_id` (`>= 1` and existing in `decisions` for `room_id`, else raise `LookupError`), insert decision, increment `decisions_rev`, transition `rooms.phase = 'LOCKED'`, call `_archive_all_sessions(...)`, and call `_insert_event(...)` (`author='rika'`, `event_type='DECISION_LOCKED'`, `round_no=None` resolving to `rooms.current_round`).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_db.py tests/test_blackboard.py -v -W error`
Expected: PASS (all existing + new tests pass, 0 warnings).

- [ ] **Step 5: Commit**
```bash
git add src/rika/db.py src/rika/blackboard.py tests/test_db.py tests/test_blackboard.py
git commit -m "feat(db): add Wave 2 round, delta, outcome, and decision lock helpers"
```

---

### Task 2: Repo Cleanliness Snapshot & Guard (`cleanliness.py`)

**Files:**
- Create: `src/rika/cleanliness.py`
- Test: `tests/test_cleanliness.py`

**Interfaces:**
- Consumes: `subprocess`, `hashlib`, `os`, `pathlib.Path`, `dataclasses`.
- Produces:
  - `CleanlinessError(RuntimeError)`
  - `WorkspaceSnapshot` (`is_git_repo: bool`, `rika_hashes: dict[str, str]`, `worktree_hashes: dict[str, str]`, `git_status_lines: list[str]`)
  - `capture_cleanliness_snapshot(workspace_root: Path, include_rika: bool = True) -> WorkspaceSnapshot`
  - `verify_cleanliness_unchanged(before: WorkspaceSnapshot, workspace_root: Path, include_rika: bool = True) -> list[str]`

- [ ] **Step 1: Write failing cleanliness snapshot & dirty-hash tests in `tests/test_cleanliness.py`**

```python
def test_cleanliness_detects_modified_already_dirty_file_hash(tmp_path: Path):
    # Initialize git repo, create dirty tracked file + untracked file (including leading-space ' M path' line), capture snapshot;
    # mutate dirty file content (git status --porcelain line stays identical) -> verify_cleanliness_unchanged returns non-empty drift list
    ...

def test_cleanliness_detects_rika_mutation_ignores_sqlite_and_handles_non_git_dir(tmp_path: Path):
    # 1) Git repo with .rika/BRIEF.md + .rika/state.sqlite-wal -> modifying state.sqlite* is ignored, dropping .rika/artifacts/rogue.md is detected
    # 2) Non-git directory -> create/modify file -> detected
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_cleanliness.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.cleanliness'`).

- [ ] **Step 3: Implement `src/rika/cleanliness.py`**
  - Detect git repo via `git -C <root> rev-parse --show-toplevel` with `encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL` (treating non-zero exit when `"not a git repository" in stderr.lower()` or `(workspace_root / ".git").exists()` is `False`, or `FileNotFoundError` when `git` is missing in a non-git dir, as `is_git_repo=False`; only raising `CleanlinessError` if `git` fails inside an actual git repo). Require `os.path.normcase(os.path.realpath(toplevel)) == os.path.normcase(os.path.realpath(workspace_root))` for `is_git_repo=True`; otherwise treat subdirs/non-git dirs via the non-git walk so porcelain repo-relative paths always resolve against `workspace_root`.
  - When inside git repo: run `git -C <root> -c core.quotepath=false status --porcelain -uall` with `encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL` (raise `CleanlinessError` on non-zero exit). **Never call `.strip()` on full `stdout` or `.lstrip()` on output lines** (`" M file.py"` on line 1 has a meaningful leading space): split raw lines with `.splitlines()`, keep non-empty lines, and slice `line[3:]` (parsing `R ` / `C ` `"old -> new"` pairs to extract both paths if present). Hash existing regular non-symlink files via `path.is_file() and not path.is_symlink()` into `worktree_hashes`.
  - When not a git repo: walk `workspace_root` skipping `.git/`, `.rika/`, `__pycache__/`, `.venv/`, hashing all regular non-symlink files into `worktree_hashes`.
  - When `include_rika=True` and `(workspace_root / ".rika").is_dir()`: hash all regular files under `.rika/` **except** `state.sqlite`, `state.sqlite-wal`, and `state.sqlite-shm` (which Rika's 15s lease heartbeat mutates during `READ_ONLY` rounds) into `rika_hashes` using normalized relative POSIX paths.
  - `verify_cleanliness_unchanged` captures an after-snapshot and returns human-readable drift descriptions (`[]` when clean).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_cleanliness.py -v -W error`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/cleanliness.py tests/test_cleanliness.py
git commit -m "feat(cleanliness): add SHA-256 pre/post READ_ONLY workspace guard"
```

---

### Task 3: Prompt Builder & Adaptive Session Continuity (`prompts.py`)

**Files:**
- Create: `src/rika/prompts.py`
- Test: `tests/test_prompts.py`

**Interfaces:**
- Consumes: `datetime`, `pathlib`, `os`, `dataclasses`, `typing.Literal`.
- Produces:
  - `SessionDecision` (`use_resume: bool`, `cli_session_id: str | None`, `last_seen_seq: int`, `turn_count: int`, `reason: str`)
  - `evaluate_session_resume(session: dict[str, Any] | None, *, room_decisions_rev: int, current_cwd: Path, session_cache_ttl_sec: int, max_session_turns: int, force_fresh: bool = False, now_utc: datetime | None = None) -> SessionDecision`
  - `build_discussion_prompt(*, mode: Literal["COUNCIL", "CRITIQUE"], round_no: int, brief_md: str, decisions_md: str, manifest_md: str, delta_md: str | None = None, is_resumed: bool = False, is_cold_critic: bool = False) -> str`

- [ ] **Step 1: Write failing prompt ordering, resume policy, and cold-critic tests in `tests/test_prompts.py`**

```python
def test_evaluate_session_resume_enforces_all_conditions_and_cli_session_id(tmp_path: Path):
    # Verify OK + non-empty cli_session_id + within 270s + same normalized cwd + matching decisions_rev + turn_count < 6 -> use_resume=True
    # Verify each failure mode (cli_session_id=None, status!=OK, elapsed>270s, cwd changed, decisions_rev mismatch, turn_count>=6, force_fresh=True) -> use_resume=False
    ...

def test_fresh_and_resumed_prompts_order_sections_and_expose_manifest_and_cold_critic():
    prompt = build_discussion_prompt(
        mode="CRITIQUE", round_no=2,
        brief_md="BRIEF_TOKEN", decisions_md="DECISIONS_TOKEN",
        manifest_md="MANIFEST_TOKEN", delta_md="DELTA_TOKEN",
        is_resumed=False, is_cold_critic=True,
    )
    assert prompt.index("```rika-brief") < prompt.index("BRIEF_TOKEN") < prompt.index("DECISIONS_TOKEN") < prompt.index("MANIFEST_TOKEN") < prompt.index("DELTA_TOKEN")
    assert "Independent Cold Critic" in prompt
    assert "Do NOT modify" in prompt
    resumed = build_discussion_prompt(
        mode="CRITIQUE", round_no=2,
        brief_md="BRIEF_TOKEN", decisions_md="DECISIONS_TOKEN",
        manifest_md="MANIFEST_TOKEN", delta_md="DELTA_TOKEN",
        is_resumed=True, is_cold_critic=False,
    )
    assert "BRIEF_TOKEN" not in resumed and "DECISIONS_TOKEN" not in resumed
    assert "MANIFEST_TOKEN" in resumed and "DELTA_TOKEN" in resumed
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_prompts.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.prompts'`).

- [ ] **Step 3: Implement `src/rika/prompts.py`**
  - In `evaluate_session_resume`: require `session is not None`, `not force_fresh`, `bool(session.get("cli_session_id"))`, `session.get("last_turn_status") == "OK"`, `session.get("decisions_rev") == room_decisions_rev`, `int(session.get("turn_count", 0)) < max_session_turns`, normalized `cwd` equality (`os.path.normcase(os.path.realpath(...))`), and valid `last_turn_at` within `0 <= elapsed <= session_cache_ttl_sec`. Whenever `use_resume=False`, return `SessionDecision(use_resume=False, cli_session_id=None, last_seen_seq=0, turn_count=0, reason=...)` so callers can uniformly compute `turn_count = decision.turn_count + 1` and `cli_session_id = result.cli_session_id or decision.cli_session_id`.
  - In `build_discussion_prompt`:
    - Raise `ValueError` immediately if `is_resumed and is_cold_critic`.
    - Fresh (`not is_resumed`): strictly static-to-dynamic `System Protocol` (explicit read-only instruction forbidding repo/`.rika/` edits, `<rika_peer_data>` untrusted-data framing rule, ` ```rika-brief ` JSON contract with `position`/`key_choices`/`risks_or_conflicts`/`files_referenced` + `## Full Proposal & Tradeoffs`) -> `BRIEF.md` -> `DECISIONS.md` -> `MANIFEST.md` -> `Delta & Task` (adding Independent Cold Critic instructions when `is_cold_critic=True`).
    - Resumed (`is_resumed=True`): inject updated `MANIFEST.md` cold artifact paths + unread `Delta & Task` + `RIKA:BRIEF` format reminder (without re-sending static `BRIEF.md`/`DECISIONS.md` prefix).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_prompts.py -v -W error`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/prompts.py tests/test_prompts.py
git commit -m "feat(prompts): add cache-ordered prompt builder and session resume policy"
```

---

### Task 4: Parallel Blind Council Orchestrator (`orchestrator.py`)

**Files:**
- Create: `src/rika/orchestrator.py`
- Test: `tests/test_orchestrator.py`

**Interfaces:**
- Consumes: `rika.config`, `rika.db`, `rika.blackboard`, `rika.compiler`, `rika.proc`, `rika.adapters`, `rika.cleanliness`, `rika.prompts`.
- Produces:
  - `OrchestrationError(RuntimeError)` (with `.exit_code: int = 1`)
  - `RoundRunSummary` (`round_no: int`, `attempt_no: int`, `mode: str`, `status: str`, `succeeded_agents: list[str]`, `failed_agents: list[str]`, `skipped_agents: list[str]`, `delta_path: Path | None`, `warnings: list[str]`)
  - `run_council(repo_root: Path, task: str | None = None, *, allow_partial: bool = False, on_event: Callable[[StreamEvent], None] | None = None) -> RoundRunSummary`
  - `run_critique(repo_root: Path, *, fresh: bool = False, allow_partial: bool = False, on_event: Callable[[StreamEvent], None] | None = None) -> RoundRunSummary`
  - `run_retry(repo_root: Path, *, force: bool = False, on_event: Callable[[StreamEvent], None] | None = None) -> RoundRunSummary`

- [ ] **Step 1: Write failing orchestrator tests in `tests/test_orchestrator.py`**

```python
def test_council_quorum_straggler_grace_and_atomic_publish(tmp_path: Path, monkeypatch):
    # 3 enabled fake-CLI agents: agy & codex succeed quickly, slow claude sleeps > straggler_grace_sec
    # Assert claude is terminated after straggler_grace_sec, session archived, health=ERROR(last_error="TIMEOUT"),
    # round status == PARTIAL_OK, .rika/artifacts/r1_{agy,codex}.md & .rika/deltas/r1_delta.md published, MANIFEST.md updated
    ...

def test_council_cleanliness_taint_marks_failed_and_refuses_publish(tmp_path: Path, monkeypatch):
    # Fake CLI modifies a tracked file during READ_ONLY council -> round FAILED, rooms.status == ERROR, no delta/artifacts published
    ...

def test_retry_partial_ok_uses_isolated_head_worktree_and_recompiles_delta(tmp_path: Path, monkeypatch):
    # Git repo with initial commit; run council with 2 OK + 1 ERROR -> PARTIAL_OK;
    # run_retry verifies retried agent's cwd has no .rika/artifacts/r1_*.md, succeeds, compiles attempt_no=2 into round_deltas;
    # also verify 0-new-success retry on PARTIAL_OK preserves existing PARTIAL_OK artifacts and raises OrchestrationError
    ...

def test_retry_quorum_not_met_merges_staged_turn_ok_and_promotes_round(tmp_path: Path, monkeypatch):
    # Council with 1 OK + 2 ERROR -> QUORUM_NOT_MET (current_round stays 0, phase stays INIT, no delta on disk);
    # run_retry recovers 2nd agent -> merges prior staged TURN_OK + new TURN_OK, publishes r1_delta.md, advances current_round=1 & phase=COUNCIL
    ...

def test_critique_cold_critic_phase_guards_and_zero_success_rollback(tmp_path: Path, monkeypatch):
    # Agent that missed Round 1 recovers for critique -> prompt contains Independent Cold Critic;
    # 0-success council raises OrchestrationError without advancing current_round or writing r1_delta.md;
    # calling council after Round 1 with task raises OrchestrationError; calling critique in INIT raises OrchestrationError
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_orchestrator.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.orchestrator'`).

- [ ] **Step 3: Implement `src/rika/orchestrator.py`**
  - **Startup, Lease & Preconditions:** Verify `.rika/state.sqlite` exists, run `db.reconcile_startup_recovery(reap_process_tree)`, and **acquire the room lease (`ttl_sec=60`) before validating phase preconditions or writing `BRIEF.md`** (preventing concurrent races). Start a background `asyncio` heartbeat task renewing `db.renew_lease(lease_token)` every `15`s and watch `heartbeat_task` inside the main `asyncio.wait(..., return_when=FIRST_COMPLETED)` loop: if `heartbeat_task` fails with `LeaseError`, immediately cancel all active agent tasks and abort with `OrchestrationError`. Cancel/await `heartbeat_task` in `finally:` before `db.release_lease(lease_token)` (catching `LeaseError` on release).
  - **Phase, Attempt & Brief Rules (validate preconditions BEFORE mutating `BRIEF.md`):**
    - Require `len(enabled_agents) > 0` (`OrchestrationError` if 0), and clamp `effective_quorum = min(cfg.room.min_quorum, len(enabled_agents))` with a warning.
    - `council`: require `room["phase"] == "INIT"` and `room["current_round"] == 0` (rejecting `task` overwrite with `OrchestrationError` if `current_round >= 1`). Target `round_no = 1`.
    - `critique`: require `room["phase"] in ("COUNCIL", "CRITIQUE", "LOCKED")`. Target `round_no = room["current_round"] + 1`.
    - For both `council` and `critique`, inspect `latest_round = db.get_latest_round()`: if `latest_round` has `round_no == target_round_no` and `status == "FAILED"`, set `attempt_no = latest_round["attempt_no"] + 1`; if `status == "QUORUM_NOT_MET"`, raise `OrchestrationError("Round already exists with QUORUM_NOT_MET; run 'rika retry'.")`; otherwise `attempt_no = 1`.
    - Only after the checks above pass in `council`: if `task` is supplied, reject `not task.strip()` or `len(task) > cfg.budgets.brief_max_chars` and atomically write `task` verbatim to `BRIEF.md` before taking the pre-round snapshot; if `task is None`, read `BRIEF.md` and reject `not brief_md.strip()` or `len(brief_md) > cfg.budgets.brief_max_chars`.
    - `retry`: require `latest_round` exists with `status in ("PARTIAL_OK", "QUORUM_NOT_MET")`. Block retry only when `room["phase"] == "BAKEOFF"` or `(room["phase"] == "LOCKED" and latest_round["status"] == "PARTIAL_OK")` (allowing `QUORUM_NOT_MET` retries for a `CRITIQUE` opened from `LOCKED`!). Compute `prior_outcomes = db.list_round_agent_outcomes(round_no)`, `prior_ok_outcomes = {k: v for k, v in prior_outcomes.items() if v["type"] == "TURN_OK"}`, `prior_ok_count = len(prior_ok_outcomes)` (never trust `latest_round["succeeded_count"]` after recovery), and `retry_targets = [name for name in enabled_agents if name not in prior_ok_outcomes]` (reject empty `retry_targets` *before* calling `create_round`). Set `attempt_no = latest_round["attempt_no"] + 1`.
  - **Pre-Flight Cooldown & Prompt Assembly:** Check `db.get_agent_health(name, now_utc=now)["cooldown_until"] is not None` (never compare an unparsed `str` against a `datetime`); skip cooled-down agents (unless `force=True` in `run_retry`) and log `COOLDOWN_SKIPPED`. Note `status == "ERROR"` without an active `cooldown_until` is NOT skipped. On `retry`, perform this pre-flight cooldown filtering on `retry_targets` **before** calling `db.create_round` (so if all `retry_targets` are skipped by cooldown, `rounds.attempt_no`/`status` and `rooms.status='IDLE'` remain untouched; log `COOLDOWN_SKIPPED` against `latest_round["round_no"]` and raise `OrchestrationError`). For `CRITIQUE` (both `run_critique` and `run_retry` when `mode == "CRITIQUE"` / `round_no >= 2`), set `is_cold_critic = not db.has_prior_turn_ok(name, before_round_no=round_no)` (forcing `is_resumed=False`). Otherwise evaluate `evaluate_session_resume` (`force_fresh = fresh or is_cold_critic`); whenever an existing active session fails eligibility, call `db.archive_session(name, lease_token=lease_token)`. For fresh `CRITIQUE` (including Cold Critic and `CRITIQUE` retry), inject only `db.get_round_delta(round_no - 1)["content_md"]`; for resumed `CRITIQUE`, inject compiled unread deltas from `db.get_unread_deltas(decision.last_seen_seq)`. Record `delivered_seq` per agent (`0` for `COUNCIL`; `max([d["seq"] for d in deltas], default=decision.last_seen_seq)` for resumed `CRITIQUE`, or `delta_row["seq"]` for fresh `CRITIQUE`) — **never** use post-round `get_latest_delta_seq()`!
  - **Concurrent Execution & Straggler Grace:** Use `asyncio.create_task` + `asyncio.wait(..., return_when=asyncio.FIRST_COMPLETED)` (NOT `TaskGroup`), wrapping each turn in `try/finally` to call `db.unregister_process(pid, lease_token=lease_token)` (catching `(LeaseError, sqlite3.Error)` so cleanup never masks primary errors) and registering `active_processes` in `on_spawn` with `executable = (resolve_binary(profile) or [profile.adapter])[0]`. Stream log path: `<staging_root>/streams/<mode.lower()>_r<N>_a<attempt>_<agent>.ndjson`. Track `grace_killed_agents: set[str]` and `deadline_killed_agents: set[str]` so both orchestrator-cancelled stragglers (`straggler_grace_sec`) and tasks cancelled on `round_deadline` expiry convert `CancelledError` to synthetic `TIMEOUT` (`agent_health('ERROR', last_error='TIMEOUT')`, `db.archive_session`), while external cancellations propagate. Always `await asyncio.gather(*tasks, return_exceptions=True)` so `run_subprocess` teardown finishes before cleanliness checks or `git worktree remove`. Activate straggler grace ONLY when `total_succeeded_so_far >= effective_quorum` while other agent tasks remain running (specifically: `succeeded_count >= effective_quorum` in `council`/`critique`, or `prior_ok_count + new_ok_count >= effective_quorum` in `retry` for both `QUORUM_NOT_MET` and `PARTIAL_OK` — never trigger prematurely when `prior_ok_count + new_ok_count < effective_quorum` after `--allow-partial`). Enforce `min(loop_time + straggler_grace_sec, round_deadline)` (handling `straggler_grace_sec == 0` immediately).
  - **Cleanliness Barrier & Atomic Publish:** Verify `verify_cleanliness_unchanged` on `repo_root` (and any `retry` temp workspace) **before** persisting `TURN_OK` or writing `.rika/` files. If tainted: archive active sessions, log `TURN_ERROR` (`author="rika"`), call `finish_round(..., status="FAILED", room_status="ERROR")`, and raise `OrchestrationError`. Otherwise:
    - Check publish eligibility: `quorum_met = (prior_status == "PARTIAL_OK" and new_ok_count >= 1) or (total_succeeded >= effective_quorum) or (allow_partial and total_succeeded >= 1)` (preserving `PARTIAL_OK` on `retry` after `--allow-partial` even when `total_succeeded < effective_quorum`).
    - On `0` new successes during `retry` of an existing `PARTIAL_OK` round: log failure/skip events, update `agent_health`, archive failed/timed-out/skipped agents' sessions, restore `db.finish_round(round_no, "PARTIAL_OK", prior_ok_count, lease_token, room_status="IDLE")` preserving existing `.rika/artifacts/` and `r<N>_delta.md`, and raise `OrchestrationError`.
    - Otherwise when `not quorum_met` (`0` total successes, or `< effective_quorum` without `--allow-partial`): log turn events (recording `TURN_OK` `artifact_path = str(staging_turn_path)` so `retry` can recover it!), update `agent_sessions` for any `TURN_OK` agents (`last_seen_seq = delivered_seq`) and archive failed/timed-out/skipped agents' sessions, update `agent_health`, finish round as `FAILED` (`0` successes) or `QUORUM_NOT_MET` (`> 0`), write NO `r<N>_delta.md`, do NOT advance `current_round`/`phase`, and raise `OrchestrationError`.
    - When `quorum_met` (`COMPLETED` if all non-disabled agents succeeded with no skips/failures, else `PARTIAL_OK`): redact & `extract_brief` (logging `SCHEMA_WARNING` on fallback), compile `r<N>_delta.md` via `compile_round_delta` (deterministic agent order matching `cfg.agents` + any extras), re-verify `db.assert_lease_held`, atomically publish `.rika/artifacts/r<N>_<agent>.md` and `.rika/deltas/r<N>_delta.md`, rebuild `MANIFEST.md` from all published `.rika/artifacts/r<k>_<agent>.md` (`k <= N`, matching `^r(\d+)_(.+)\.md$` sorted numerically by `(int(k), agent)` oldest-first) via `render_manifest_md`, call `db.record_round_delta`, log `TURN_OK` (with `artifact_path = f".rika/artifacts/r{round_no}_{agent}.md"`) + `ROUND_COMPILED` **and** log `TURN_RATE_LIMITED` / `TURN_TIMEOUT` / `TURN_ERROR` / `COOLDOWN_SKIPPED` + call `db.archive_session(name, lease_token=lease_token)` for every non-`TURN_OK` agent in the round, update `agent_sessions` for `TURN_OK` agents with `last_seen_seq = delivered_seq` (except on `PARTIAL_OK` worktree `retry`, where `db.archive_session(name, lease_token=lease_token)` is called so no active session points to a deleted temp path), update `agent_health`, and call `db.finish_round` advancing `current_round=round_no` and `new_phase=mode` (for `retry` from `LOCKED` on `QUORUM_NOT_MET`, `new_phase="CRITIQUE"`).
  - **Isolated `run_retry`:** On `PARTIAL_OK` rounds where `.rika/artifacts/r<N>_*.md` already exists, use the same `normcase(realpath(toplevel)) == normcase(realpath(repo_root))` git-repo check (with `encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL` on all `git` subprocess calls) and `git -C <repo_root> rev-parse --verify HEAD` to detect git/non-unborn-`HEAD`, create a fresh child path `wt_dir = tmp_parent / "wt"` via `git worktree add --detach <wt_dir> HEAD` (or clean empty `TemporaryDirectory` if `HEAD` is unborn or non-git), inject a filtered `MANIFEST.md` containing only rounds `< N`, merge prior `TURN_OK` peer texts (read from `.rika/artifacts/r<N>_<agent>.md` if present, else resolved from `outcome["artifact_path"]`) with newly succeeded ones to recompile `r<N>_delta.md`, and run an **outer** `try/finally` (only after all active agent tasks + `run_subprocess` pipe/Job-Object teardown have awaited) that executes `git worktree remove --force` + `git worktree prune` (`check=False`, `encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL`) before `shutil.rmtree(tmp_parent, ignore_errors=True)`. On `QUORUM_NOT_MET`, run in `repo_root` and merge prior staged `TURN_OK` artifacts from `prior_ok_outcomes` (resolving relative paths against `repo_root`).

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_orchestrator.py -v -W error`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/orchestrator.py tests/test_orchestrator.py
git commit -m "feat(orchestrator): add parallel Blind Council, critique, and isolated retry"
```

---

### Task 5: Canonical Decision Locking (`lock.py`)

**Files:**
- Create: `src/rika/lock.py`
- Test: `tests/test_lock.py`

**Interfaces:**
- Consumes: `rika.config`, `rika.db`, `rika.blackboard` (`atomic_write_text`, `format_decisions_doc`, `render_decisions_md`, `redact_secrets`), `rika.proc` (`reap_process_tree`, `get_process_create_time`), `subprocess`, `shlex`, `tempfile`, `sys`.
- Produces:
  - `LockError(RuntimeError)`
  - `LockResult` (`decision_id: int`, `decisions_rev: int`, `phase: str`, `decisions_md_path: Path`)
  - `parse_lock_edit_template(text: str) -> tuple[str, int | None, str]`
  - `launch_editor_for_lock(initial_content: str) -> str`
  - `run_lock(repo_root: Path, *, title: str | None = None, body: str | None = None, supersedes: str | None = None, edit: bool = False) -> LockResult`

- [ ] **Step 1: Write failing decision lock, budget rejection, and `--edit` tests in `tests/test_lock.py`**

```python
def test_lock_commits_regenerates_decisions_md_and_rolls_over_archive(tmp_path: Path):
    # Initialize room, complete Round 1, lock multiple decisions exceeding decisions_max_chars -> archive written,
    # --supersedes D-1 parsed cleanly, decisions_rev incremented, phase == LOCKED, active sessions archived
    ...

def test_lock_rejects_oversized_single_decision_without_touching_archive_and_supports_edit(tmp_path: Path, monkeypatch):
    # Single decision formatted via format_decisions_doc > decisions_max_chars raises LockError without mutating DB or creating decisions_archive.md;
    # edit=True monkeypatching launch_editor_for_lock parses title, supersedes_id, and body (preserving '---' horizontal rules inside body) and locks cleanly;
    # verify Windows shlex.split(..., posix=False) preserves backslashes in $EDITOR path
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_lock.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'rika.lock'`).

- [ ] **Step 3: Implement `src/rika/lock.py`**
  - Verify `.rika/state.sqlite` exists, run `db.reconcile_startup_recovery(reap_process_tree)`, and validate phase eligibility (`room["phase"] == "LOCKED" or "LOCKED" in ALLOWED_PHASE_TRANSITIONS.get(room["phase"], frozenset())`) **before** opening `$EDITOR` in `--edit` mode (raising `LockError` on invalid phase such as `INIT`).
  - Validate flags: if `not edit` and (`not title or not title.strip() or not body or not body.strip()`), raise `LockError`; reject `\n` or `\r` inside `title`. Define shared `parse_supersedes_id(raw: str | None) -> int | None` accepting `"D-1"`, `"d-1"`, or `"1"` -> positive `int` (mapping blank/`None` to `None`, raising `LockError` on invalid format or `< 1`).
  - Implement `parse_lock_edit_template(text)` splitting on the **first** `---` separator line (raising `LockError` if missing), parsing `title:` and `supersedes_id:` header lines via `split(":", 1)` + `parse_supersedes_id(...)`, treating everything after the first `---` as `body` (preserving any `---` inside Markdown body), and rejecting empty/whitespace `title` or newlines in `title` or empty/whitespace `body`. Pre-populate any CLI-supplied `--title`/`--body`/`--supersedes` into the `--edit` template after validating `--supersedes`.
  - Implement `launch_editor_for_lock(initial_content)`: resolve `(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "").strip()` or (`"notepad"` on `win32`, `"vi"` on POSIX), split via `shlex.split(editor, posix=(sys.platform != "win32"))` (catching `ValueError`, rejecting empty `cmd_parts`, stripping surrounding quotes on tokens, and resolving `cmd_parts[0] = shutil.which(cmd_parts[0]) or cmd_parts[0]`), write and **close** the UTF-8 `.md` temp file before invoking `subprocess.run([*cmd_parts, str(tmp_path)], check=True)`, wrap `(OSError, subprocess.SubprocessError)` in `LockError`, and unlink temp file in `finally:`.
  - Apply `redact_secrets()` to `title` and `body`, then pre-validate single-decision size using `len(format_decisions_doc([{"id": 9999, "title": title, "body": body, "supersedes_id": supersedes_id, "locked_at": "2026-12-13T00:00:00Z"}])) <= cfg.budgets.decisions_max_chars` **before** acquiring/mutating SQLite or touching `decisions_archive.md`.
  - Acquire room lease, call `db.lock_decision(title, body, supersedes_id, lease_token=tok)` (mapping `PhaseTransitionError`/`LookupError` to `LockError`), re-verify `assert_lease_held`, atomically write `.rika/DECISIONS.md` via `render_decisions_md(decisions, max_chars=cfg.budgets.decisions_max_chars, archive_path=rika_dir / "archive" / "decisions_archive.md")`, and release lease in `finally:`.

- [ ] **Step 4: Run tests to verify pass**
Run: `uv run pytest tests/test_lock.py -v -W error`
Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add src/rika/lock.py tests/test_lock.py
git commit -m "feat(lock): add canonical decision locking, archive rollover, and editor template"
```

---

### Task 6: Wave 2 CLI Commands & End-to-End Integration (`cli.py`)

**Files:**
- Modify: `src/rika/cli.py`
- Test: `tests/test_wave2_cli.py`

**Interfaces:**
- Consumes: `rika.orchestrator` (`run_council`, `run_critique`, `run_retry`, `OrchestrationError`), `rika.lock` (`run_lock`, `LockError`), `rika.db` (`LeaseError`, `PhaseTransitionError`), `typer.Argument`, `typer.Option`, `typing.Annotated`.
- Produces on `src/rika/cli.py`:
  - `council(task: Annotated[str | None, typer.Argument(help=...)] = None, allow_partial: Annotated[bool, typer.Option("--allow-partial", help=...)] = False)`
  - `critique(fresh: Annotated[bool, typer.Option("--fresh", help=...)] = False, allow_partial: Annotated[bool, typer.Option("--allow-partial", help=...)] = False)`
  - `retry(force: Annotated[bool, typer.Option("--force", help=...)] = False)`
  - `lock(title: Annotated[str | None, typer.Option("--title", help=...)] = None, body: Annotated[str | None, typer.Option("--body", help=...)] = None, supersedes: Annotated[str | None, typer.Option("--supersedes", help=...)] = None, edit: Annotated[bool, typer.Option("--edit", help=...)] = False)`

- [ ] **Step 1: Write failing Wave 2 CLI & E2E integration tests in `tests/test_wave2_cli.py`**

```python
def test_e2e_init_council_critique_retry_lock_flow(tmp_path: Path, monkeypatch):
    # Real git repo + CliRunner invoking init -> council "Design cache" (2 OK, 1 RATE_LIMITED) ->
    # status -> retry --force (recovers 3rd agent, compiles attempt 2) ->
    # critique (verifies watermark deduplication & peer delta framing) ->
    # lock --title "Use SQLite WAL" --body "Agreed" -> status (phase=LOCKED, decisions_rev=1, turns=0 active)
    ...
```

- [ ] **Step 2: Run test to verify failure**
Run: `uv run pytest tests/test_wave2_cli.py -v`
Expected: FAIL (commands `council`/`critique`/`retry`/`lock` missing).

- [ ] **Step 3: Wire `council`, `critique`, `retry`, `lock` in `src/rika/cli.py`**
  - Declare explicit option names (`"--allow-partial"`, `"--fresh"`, `"--force"`, `"--edit"`) with `Annotated` (verified via `context7` for `typer==0.29.3`) so no `--no-*` inverse flags are generated.
  - Surface concise round/lock summary (`round`, `attempt`, `status`, `succeeded`, `failed`, `skipped`, `delta_path`, `warnings`; or `decision_id`, `decisions_rev`, `phase`) and catch `(OrchestrationError, CleanlinessError, LockError, LeaseError, PhaseTransitionError, OSError, ValueError, tomllib.TOMLDecodeError, KeyError)` exiting cleanly with code `1`.

- [ ] **Step 4: Run full test suite**
Run: `uv run pytest -v -W error`
Expected: PASS (all Wave 1 + Wave 2 tests pass with zero warnings).

- [ ] **Step 5: Commit**
```bash
git add src/rika/cli.py tests/test_wave2_cli.py
git commit -m "feat(cli): add rika council, critique, retry, and lock commands"
```
