# 2026-12-13 — Wave 2 Spec-vs-Code Drift Report

**Scope:** `c:/Own Projects/Sandboxes/rika` (branch `wave2-blind-council`: `src/rika/db.py`, `src/rika/blackboard.py`, `src/rika/cleanliness.py`, `src/rika/prompts.py`, `src/rika/orchestrator.py`, `src/rika/lock.py`, `src/rika/cli.py`, plus Wave 1 cross-checks) audited via `egm-codebase-details` against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), and [2026-12-13_WAVE1_DRIFT_REPORT.md](2026-12-13_WAVE1_DRIFT_REPORT.md).

---

## RIKA_ARCHITECTURE_SPEC.md (Rev 1.1)

### Wave 2 In-Scope Drift — Major / Blocker

- **None (0 Blockers, 0 Majors).** All Wave 2 invariants match Rev 1.1:
  - SQLite WAL pragmas, `BEGIN IMMEDIATE` lease fencing, `ALLOWED_PHASE_TRANSITIONS`, and `reconcile_startup_recovery` (`src/rika/db.py`).
  - Pre/post `READ_ONLY` SHA-256 repo + `.rika/` (excluding `state.sqlite*`) + dirty/untracked git file hash and symlink guard (`src/rika/cleanliness.py`).
  - Static-to-dynamic prompt ordering (`System Protocol` -> `BRIEF.md` -> `DECISIONS.md` -> `MANIFEST.md` -> `Delta & Task`), 5-condition adaptive resume + TTL, and Independent Cold Critic routing (`src/rika/prompts.py`, `src/rika/orchestrator.py`).
  - Room lease acquisition + 15s background heartbeat renewal, pre-flight cooldown breaker, `min_quorum` clamping, `straggler_grace_sec` termination + `TIMEOUT` health/session archival, zero-success rollback, isolated `HEAD` worktree `retry`, watermark `get_unread_deltas` deduplication, and atomic artifact/delta/manifest publish (`src/rika/orchestrator.py`, `src/rika/db.py`).
  - Canonical `rika lock` CLI flags + `--edit` temp-file `$VISUAL`/`$EDITOR` flow, `--supersedes D-<id>|<id>` parsing, single-decision budget pre-check, secret redaction, archive rollover, `decisions_rev` increment, and active session archival (`src/rika/lock.py`, `src/rika/blackboard.py`, `src/rika/cli.py`).

### Wave 2 In-Scope Drift — Minor / Nit

- **[Staging Layout] Per-round/attempt staging directory vs. flat `.raw` filename (`src/rika/orchestrator.py:1396-1398`, `src/rika/adapters/base.py:467` vs. `RIKA_ARCHITECTURE_SPEC.md:69`):** Wave 2 passes `<staging_root>/r<N>_a<attempt>/` to `run_turn` which writes redacted `<agent_name>_turn.md` (while `codex.py` unlinks `<agent_name>_raw.md` in `finally:`). Stream logs match `RIKA_ARCHITECTURE_SPEC.md:59` (`<staging_root>/streams/<mode>_r<N>_a<attempt>_<agent>.ndjson`).
- **[Nit] `Database.log_event` `round_no` has no default (`src/rika/db.py:1149-1159` vs. `RIKA_ARCHITECTURE_SPEC.md:155-156`):** `_insert_event` resolves `round_no=None` to `rooms.current_round` inside `_write_tx` and applies `redact_secrets` to `summary_md`, though callers still pass `round_no=None` explicitly rather than omitting it.
- **[Nit] `rooms.status == 'ERROR'` does not gate subsequent commands (`src/rika/orchestrator.py`, `src/rika/lock.py` vs. `RIKA_ARCHITECTURE_SPEC.md:145, 170`):** Cleanliness taint sets `rooms.status = 'ERROR'` and `reconcile_startup_recovery` preserves it, while subsequent `council`/`critique`/`retry` calls do not block on `rooms.status == 'ERROR'`.
- **[Nit] `rika council` without `[task]` accepts starter `"# Brief\n\n"` placeholder (`src/rika/blackboard.py:241`, `src/rika/orchestrator.py:197-206` vs. `RIKA_ARCHITECTURE_SPEC.md:244`).**
- **[Nit] `rika lock --edit` checks `supersedes_id` DB existence after editor closes (`src/rika/lock.py:226-292`, `src/rika/db.py:1019-1029`):** Syntax and phase eligibility are checked pre-editor; DB existence of `supersedes_id` is checked inside `lock_decision`.
- **[Nit] Orchestrator-cancelled `TIMEOUT` `duration_ms` (`src/rika/orchestrator.py:804-827`):** Turns cancelled by `straggler_grace_sec` or `round_deadline` record `duration_ms=0`.

### Resolution Status of Prior Wave 1 Items (`2026-12-13_WAVE1_DRIFT_REPORT.md`)

- **Resolved in Wave 2:**
  - `Database.log_event` `rooms.current_round` resolution (`round_no=None`) and automatic `redact_secrets(summary_md)` (`src/rika/db.py:1110-1124`).
  - Staging turn file isolation per round/attempt (`<staging_root>/r<N>_a<attempt>/<agent>_turn.md`).
  - `TIMEOUT` -> `agent_health(status="ERROR", last_error="TIMEOUT")` persistence (`src/rika/orchestrator.py:893-901`).
- **Unchanged Wave 1 Nits (Carried Forward):**
  - `AdapterHealth.smoke_ok: bool | None = None` additive field (`src/rika/adapters/base.py:68`).
  - `compiler.py` HTML-entity escaping of embedded tags and whole-body fallback bullet scanning (`src/rika/compiler.py:103-107, 362-364`).
  - `blackboard.py` `XDG_CACHE_HOME` precedence (`87`), `_Locked: <locked_at>_` line (`133`), and oldest-first `render_manifest_md` (`208-222`).
  - `db.py` `_is_process_alive` omits `psutil.STATUS_ZOMBIE` check present in `src/rika/proc.py`.
  - `cli.py` `doctor --smoke` exits `0` when all enabled adapters are `MISSING`.

### Intentionally Deferred to Wave 3

- `bakeoff`, `clean`, and `ui` CLI commands (`src/rika/cli.py`, `RIKA_ARCHITECTURE_SPEC.md:248-251`).
- `starlette`, `uvicorn`, `httpx` dependencies (`pyproject.toml`, `RIKA_ARCHITECTURE_SPEC.md:28`).
- Out-of-tree `git worktree` bake-off runner and authenticated `127.0.0.1` SSE web UI (`RIKA_ARCHITECTURE_SPEC.md:50-59, 232-239`).

---

## ADAPTER_NOTES.md

- **Resolved in Wave 2:** `TIMEOUT` -> `agent_health` SQLite persistence (`src/rika/orchestrator.py:893-901`).
- **Unchanged Wave 1 Nits:** `ClaudeAdapter` Turn 1 omits `--session-id` (uses `-r` on resume) and proactively parses `stream-json`; `AgyAdapter` relies on `exit_code != 0` for non-`result` top-level `{"error": ...}` envelopes.
- **Deferred / Host-Blocked:** `agy --dangerously-skip-permissions` & `codex` Windows `workspace-write` (`NEEDS_SPIKE` in Wave 3); live authenticated `claude` Turn 1/2 (`NEEDS_USER_AUTH`).
