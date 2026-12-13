# 2026-12-13 — Wave 1 Spec-vs-Code Drift Report

**Scope:** `c:/Own Projects/Sandboxes/rika/.worktrees/wave1-core-engine` (`pyproject.toml`, `src/rika/`) audited via `egm-codebase-details` against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1) and [ADAPTER_NOTES.md](ADAPTER_NOTES.md).

---

## RIKA_ARCHITECTURE_SPEC.md

### Wave 1 In-Scope Drift (Resolved in `e96199f`)

- **Resolved — `rika status` per-agent turn counts (`RIKA_ARCHITECTURE_SPEC.md:250`):** `src/rika/cli.py` now queries `db.get_active_session(name)` per agent and prints `turns=<turn_count>` (or `turns=0` when no active session exists).
- **Resolved — Codex `-o` raw staging secret hygiene (`RIKA_ARCHITECTURE_SPEC.md:109`):** `src/rika/adapters/codex.py` (`_CodexTurnParser.finalize`) now unlinks `<agent_name>_raw.md` in a `finally:` block after reading its contents so no unredacted raw output remains in `staging_dir` across `READ_ONLY`, `WORKTREE_WRITE`, failure, or timeout runs.
- **Resolved — Windows `.ps1` shim resolution (`RIKA_ARCHITECTURE_SPEC.md:269`):** `src/rika/config.py` (`_finalize_binary_path` / `_resolve_cmd_shim`) now resolves `.ps1` npm shims (`$basedir`, `$PSScriptRoot`) to `[node_exe, cli_js]` alongside `.cmd` shims.
- **Resolved — `clear_cooldown` lease fencing (`RIKA_ARCHITECTURE_SPEC.md:146`):** `Database.clear_cooldown` now accepts `lease_token: str | None = None` (refusing mutation when another live lease holds the room), and `rika status --clear-cooldown` acquires and releases a room lease.

### Open Wave 1 In-Scope Drift (For Human Ruling / Awareness)

- **[Additive Field] `AdapterHealth.smoke_ok: bool | None = None` (`src/rika/adapters/base.py:68`, `RIKA_ARCHITECTURE_SPEC.md:258`):** Added an optional `smoke_ok` field (default `None`) to `AdapterHealth` so `rika doctor --smoke` does not rely on fragile substring matching of `"error"` inside `auth_detail`. Backwards-compatible with Section 8's positional/keyword signature; recommended to keep and reflect in Spec Rev 1.2 if desired.
- **[Staging Naming] Staging turn file naming (`src/rika/adapters/base.py`, `RIKA_ARCHITECTURE_SPEC.md:69`):** `CliAdapterBase.run_turn` writes redacted `<staging_dir>/<agent_name>_turn.md` in `READ_ONLY` mode; Wave 2's round runner will pass per-round/attempt `staging_dir` (or stage `r<N>_a<attempt>_<agent>.raw` under `<staging_root>`) before publishing `.rika/artifacts/r<N>_<agent>.md`.
- **[Nit] `Database.log_event` signature (`src/rika/db.py`):** `round_no: int` is explicit rather than defaulting to `rooms.current_round`, and `summary_md` relies on callers pre-redacting (or Wave 2 can call `redact_secrets` inside `log_event` / before passing).
- **[Nit] `compiler.py` embedded tag escaping & bullet extraction (`src/rika/compiler.py`):** Escapes `<rika_peer_data` / `</rika_peer_data` / HTML comments via HTML entities (per Section 4.5) rather than stripping (Section 4.4), and scans non-fenced bullets across the body in fallback mode.
- **[Nit] Minor storage/process nuances:**
  - `src/rika/blackboard.py` checks `XDG_CACHE_HOME` before `~/.cache` on POSIX; inserts `_Locked: <locked_at>_` under `### D-<id>` headings in `DECISIONS.md`; and `render_manifest_md` assumes oldest-first entries.
  - `src/rika/db.py` `_is_process_alive` omits `psutil.STATUS_ZOMBIE` check present in `src/rika/proc.py`.
  - `src/rika/cli.py` `doctor --smoke` exits `0` when all enabled adapters are `MISSING` (`found=False`).

### Intentionally Deferred to Wave 2 & Wave 3

- **Wave 2:** `council`, `critique`, `retry`, `lock` CLI commands; `READ_ONLY` pre/post SHA-256 repo cleanliness guard; static-to-dynamic prompt builder & Cold Critic prompts; round/delta/decision SQLite write helpers, `min_quorum` clamping, straggler grace, 15s lease heartbeat renewal, adaptive resume + `last_seen_seq` watermarks, and isolated `HEAD` worktree `retry`.
- **Wave 3:** `bakeoff`, `clean`, `ui` CLI commands; `starlette`, `uvicorn`, `httpx` dependencies; out-of-tree `git worktree` bake-off manager; `127.0.0.1` authenticated SSE web UI.

---

## ADAPTER_NOTES.md

### Wave 1 In-Scope Drift

- **Resolved:** Codex `-o` raw file cleanup (`e96199f`) and Windows `.ps1` shim support (`e96199f`).
- **[Nit] `ClaudeAdapter` Turn 1 `--session-id` & proactive `stream-json` parser (`src/rika/adapters/claude.py`):** Turn 1 omits `--session-id <uuid>` (uses `-r <session_id>` on resume only) and proactively handles `stream-json` `assistant` events alongside `--output-format json` `result` envelopes.
- **[Nit] `AgyAdapter` top-level non-`result` `{"error": ...}` (`src/rika/adapters/agy.py`):** Relies on `exit_code != 0` in `CliAdapterBase.run_turn` rather than parsing top-level non-`result` `{"error": ...}` envelopes into `result_error`.

### Intentionally Deferred to Wave 2 & Wave 3

- `starlette`/`uvicorn`/`anyio`/`httpx` deferred to Wave 3; `TIMEOUT` -> `agent_health` SQLite persistence deferred to Wave 2 runner; `agy --dangerously-skip-permissions` & `codex` Windows `workspace-write` remain `NEEDS_SPIKE` in Wave 3; live authenticated `claude` Turn 1/2 remains `NEEDS_USER_AUTH`.
