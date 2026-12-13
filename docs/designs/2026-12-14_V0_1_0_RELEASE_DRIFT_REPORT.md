# 2026-12-14 — v0.1.0 Release Spec-vs-Code Drift Report

**Scope:** `c:/Own Projects/Sandboxes/rika` (`main` at `30e0d97`: `pyproject.toml`, `uv.lock`, `LICENSE`, `README.md`, `.github/workflows/ci.yml`, `src/rika/*.py`, `src/rika/adapters/*.py`, `src/rika/static/*`, `docs/archive/antigravity_ide_kickoff_prompt.md`) audited via `egm-codebase-details` against [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.1), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), and [2026-12-13_WAVE3_DRIFT_REPORT.md](2026-12-13_WAVE3_DRIFT_REPORT.md).

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:**
  - **All 6 Wave 3 In-Scope Nits** from `2026-12-13_WAVE3_DRIFT_REPORT.md:20-27` (plus the Wave 3 `ADAPTER_NOTES.md` bake-off prompt nit at `2026-12-13_WAVE3_DRIFT_REPORT.md:57`) are **resolved** in the live codebase.
  - **4 new / release-surface Nits** identified across `ui_server.py`, `README.md`, and `pyproject.toml`.
  - **13 carried-forward Wave 1 / Wave 2 Nits (11 spec + 2 adapter)** remain intentionally unchanged and backwards-compatible.
  - **1 host-blocked verification gap** remains (`claude` CLI `2.1.77` unauthenticated on the host machine: `NEEDS_USER_AUTH`).

---

## 1. Resolution Verification of Wave 3 Nits (`2026-12-13_WAVE3_DRIFT_REPORT.md`)

1. **Resolved — Deferred `BAKEOFF` phase & `COOLDOWN_SKIPPED` worktree rows (`src/rika/bakeoff.py:1189-1248, 1289-1298`):**
   `run_bakeoff` now sets only `status="RUNNING"` before staging and worktree creation (`src/rika/bakeoff.py:1190`). If `_create_candidate_worktrees` (`1198-1208`) raises, staging is cleaned up (`1210`), git/DB worktrees are rolled back (`378-391`), and `finally:` restores `status="IDLE"` (`1289-1294`) while preserving the prior `rooms.phase` (`LOCKED` or `BAKEOFF`). Both `db.set_room_state(phase="BAKEOFF", status="RUNNING", ...)` (`1213`) and `COOLDOWN_SKIPPED` event / synthetic `ERROR` worktree rows (`1215-1248`) run only after `_create_candidate_worktrees` succeeds. When all enabled agents are on cooldown (`1173-1185`), `run_bakeoff` logs `COOLDOWN_SKIPPED` events and raises `BakeoffError` before transitioning status or creating worktrees.
2. **Resolved — Default >24h staging log expiry vs. `clean --all` (`src/rika/bakeoff.py:46-48, 1391-1460, 1513-1517`, `src/rika/cli.py:558-570`):**
   `_STAGING_LOG_EXPIRY_SEC` is set to `86400.0` seconds (`24h`) (`src/rika/bakeoff.py:46`). `run_clean` passes `max_age_sec=None if clean_all else _STAGING_LOG_EXPIRY_SEC` to `_prune_staging_logs` (`1513-1517`), which evaluates `_path_latest_mtime` recursively across `streams/*.ndjson` and `bakeoff_*` / `r<N>_a<attempt>` staging directories (`1391-1459`). `src/rika/cli.py:559-569` matches this behavior in both command docstring and `--all` help text.
3. **Resolved — `/api/artifacts/{round_no}/{agent_name}` and `/api/state` SQLite/config registration checks (`src/rika/db.py:1078-1109`, `src/rika/ui_server.py:348-356, 409-446, 753-802`):**
   `Database.get_round` (`src/rika/db.py:1078-1089`) and `Database.has_round_agent` (`1091-1109`) back `_is_registered_artifact` (`src/rika/ui_server.py:348-356`), which `artifact_endpoint` calls (`772-781`) alongside regex validation (`61-62, 756-766`) and `realpath` + `is_relative_to` bounds (`787-791`), rejecting `agent_name == "rika"` and unregistered rounds/agents with `404`. `_collect_room_state` (`/api/state` and SSE snapshots) likewise filters `artifacts` against `registered_rounds` and `agent_name in cfg.agents or (round_no, agent_name) in round_event_authors` (`411-446`).
4. **Resolved — `rooms.status == 'ERROR'` gates `run_bakeoff` (`src/rika/bakeoff.py:1142-1147`):**
   `run_bakeoff` explicitly rejects `room["status"] == "ERROR"` with `BakeoffError` instructing the operator to resolve repository cleanliness issues and run `rika critique` (or `rika lock` then `rika critique` if in `BAKEOFF`).
5. **Resolved — Direct `anyio>=4.16.0` dependency declared & locked (`pyproject.toml:16`, `uv.lock:24-34, 309, 326`):**
   `pyproject.toml:16` declares `"anyio>=4.16.0"` under `[project].dependencies`, `uv.lock:24-34` locks `anyio==4.16.0` (with `rika` metadata `requires-dist` at `326`), and `.github/workflows/ci.yml:46` asserts `Requires-Dist: anyio>=4.16.0` in the built wheel `METADATA`.
6. **Resolved — Clean `COOLDOWN_SKIPPED` worktree rendering in `rika status` (`src/rika/cli.py:296-311`):**
   `status` omits `branch=` and `path=` when empty and renders `detail=COOLDOWN_SKIPPED` (`detail={check_summary}` when `not branch_name and not wt_path and check_summary` at `src/rika/cli.py:302-311`). `_echo_bakeoff_summary` (`406-414`) renders `branch=none path=none`, and `src/rika/static/app.js:445-461` omits blank branches in the UI.
7. **Resolved (Post-Wave 3 Dogfood) — Explicit verification-command prohibition in `build_bakeoff_prompt` (`src/rika/prompts.py:248`, `ADAPTER_NOTES.md:52`):**
   `_BAKEOFF_PROTOCOL` (`src/rika/prompts.py:248`) explicitly forbids shell/terminal commands to inspect the repo, install packages, or run tests/linters during bake-offs (preventing `agy --mode accept-edits --sandbox` headless `command` permission auto-denial while leaving native file read/edit tools unrestricted).

---

## 2. `RIKA_ARCHITECTURE_SPEC.md` (Rev 1.1) — Release Verification

### In-Scope Alignment Summary (0 Blockers, 0 Majors)

- **Headless Core, Blackboard, SQLite WAL & Cleanliness Guard (`src/rika/config.py`, `src/rika/blackboard.py`, `src/rika/db.py`, `src/rika/cleanliness.py`, `src/rika/compiler.py`, `src/rika/lock.py`, `src/rika/orchestrator.py`, `src/rika/proc.py`):** All v1 invariants—`PRAGMA journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, `foreign_keys=ON`, `BEGIN IMMEDIATE`, `leases` fencing, `active_processes` `process_create_time` orphan reaping, `stdin` BOM-free prompt delivery without `shell=True`, Win32 Job Object `KILL_ON_JOB_CLOSE` + `taskkill /T /F` and POSIX `start_new_session=True` + `os.killpg`, pre/post `READ_ONLY` SHA-256 cleanliness guard, zero-LLM `RIKA:BRIEF` + `[UNVALIDATED FALLBACK]` + nonce-tagged `<rika_peer_data>`, and deterministic secret redaction—match Rev 1.1.
- **Authenticated Loopback `rika ui` & `/favicon.ico` `204` (`src/rika/ui_server.py:48-283, 989-1038`):**
  - Strictly validates `ui.host == "127.0.0.1"` (`src/rika/config.py:63-68`, `src/rika/ui_server.py:1060-1063`) and pre-binds the socket prior to constructing `create_ui_app` (`1080-1100`).
  - `/favicon.ico` (`Route("/favicon.ico", favicon_endpoint, methods=["GET"])` at `989-995`) returns `204 No Content` through `_SecurityMiddleware` (`160-262`): only `GET /auth` (`206-208`) is exempt from authentication, so `/favicon.ico` enforces `Host == 127.0.0.1:<bound_port>` (`194-201`), requires a valid `Authorization: Bearer` header or `rika_session` cookie (`210-234`), runs `_has_path_traversal` (`257-259`), and receives all strict `_SECURITY_HEADERS` (`53-57, 165-175`: `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`).
- **Vanilla Safe Frontend (`src/rika/static/index.html`, `src/rika/static/styles.css`, `src/rika/static/app.js`):** Zero inline `<script>`, `<style>`, `style=`, or `on*=` attributes; strict `"use strict";` DOM construction via `textContent` / `createElement` with zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval` sinks.

### Remaining v0.1.0 Release-Surface Nits (🔵 Minor / Nit)

- **[Nit] `/api/state` artifact event-author lookup bounded by `db.list_events()` 200-row window (`src/rika/ui_server.py:382, 412-432` vs. `src/rika/db.py:1091-1109, 1221-1242`):** `_collect_room_state` derives `round_event_authors` from `db.list_events()` (default `limit=200` at `src/rika/db.py:1223`), whereas `artifact_endpoint` calls `db.has_round_agent(round_no, agent_name)` which queries the entire `events` table (`src/rika/db.py:1100-1109`). Configured `cfg.agents` artifacts are unaffected (`429`), but if a previously used agent is removed from `config.toml` and >200 newer events occur, `/api/state` omits that earlier artifact while `GET /api/artifacts/{round_no}/{agent_name}` still serves it.
- **[Nit] Additive `/favicon.ico` `204` route (`src/rika/ui_server.py:989-995` vs. `RIKA_ARCHITECTURE_SPEC.md:54, 56`):** Section 3's route list mentions `/auth`, static files, `/api/*`, `/api/stream`, and `POST` mutations; `/favicon.ico` is an additive browser-noise suppression route that conforms to all Section 3 security middleware rules (`Host`, auth, path-traversal, and CSP/`nosniff`/`Referrer-Policy` headers).

---

## 3. Release Packaging, Metadata, Docs & CI Alignment

- **MIT `LICENSE` & PEP 639 Metadata (`LICENSE:1-21`, `pyproject.toml:1-33`, `src/rika/__init__.py:3`):**
  - `LICENSE` contains the standard MIT License text (`Copyright (c) 2026 Sharath Chandra Rushi Kudikala`).
  - `pyproject.toml` sets `name = "rika"`, `version = "0.1.0"` (matching `src/rika/__init__.py:3`), `readme = "README.md"`, PEP 639 `license = "MIT"` and `license-files = ["LICENSE"]` (`6-7`), `requires-python = ">=3.14"`, runtime dependencies (`typer>=0.29.3`, `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `psutil>=7.2.2`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `anyio>=4.16.0`), dev group (`pytest>=9.2.0`, `httpx>=0.29.0`), console script `rika = "rika.cli:app"`, and `packages = ["src/rika"]`.
  - **[Nit] Unpinned `hatchling` build-backend lower bound (`pyproject.toml:28-30`):** `[build-system].requires = ["hatchling"]` omits a minimum version pin (PEP 639 `license` / `license-files` requires modern `hatchling`); mitigated by CI wheel metadata verification (`.github/workflows/ci.yml:41-45`).
- **`README.md` CLI & Configuration Accuracy (`README.md:1-142` vs. `src/rika/cli.py`, `src/rika/config.py`, `src/rika/bakeoff.py`):**
  - All 10 CLI commands and flags (`init`, `doctor [--smoke]`, `status [--clear-cooldown <agent|all>]`, `council [task] [--allow-partial]`, `critique [--fresh] [--allow-partial]`, `retry [--force]`, `lock [--title TEXT] [--body TEXT] [--supersedes ID] [--edit]`, `bakeoff [spec] [--allow-dirty]`, `clean [--all]`, `ui [--port PORT]`) match `src/rika/cli.py:138-588`, including `clean` default `>24h` expiry vs. `--all` (`README.md:88`).
  - All `.rika/config.toml` defaults (`[room]`, `[budgets]`, `[bakeoff]`, `[ui]`, `[agents.*]` at `README.md:122-126`) match `src/rika/config.py:26-84` and `RIKA_ARCHITECTURE_SPEC.md:176-217`.
  - All blackboard paths, SQLite pragmas, `RIKA:BRIEF` contract, out-of-tree roots, redaction patterns, process-tree cleanup, UI security controls, and dev commands (`uv run pytest -v -W error`, `uv lock --check`, `uv build --wheel`) match the implementation.
  - **[Nit] `README.md:86` editor env var shorthand (`README.md:86` vs. `src/rika/lock.py:144-146`):** `README.md:86` states `--edit opens $EDITOR`; `launch_editor_for_lock` checks `$VISUAL` before `$EDITOR` and falls back to `notepad` (Windows) or `vi` (POSIX).
- **CI Workflow Alignment (`.github/workflows/ci.yml:1-47`):**
  - Matrix covers `[ubuntu-latest, windows-latest]` on Python `3.14` (`setup-uv` pinned by commit SHA) with `permissions: contents: read`.
  - Runs `uv lock --check`, `uv run --frozen pytest -v -W error`, `uv build --wheel`, and verifies the single built wheel contains `rika/static/{index.html,styles.css,app.js}`, `rika-0.1.0.dist-info/licenses/LICENSE`, `License-Expression: MIT`, and `Requires-Dist: anyio>=4.16.0` — aligned with `pyproject.toml`, `README.md:130-137`, and `RIKA_ARCHITECTURE_SPEC.md:28-29`.
- **Archived Kickoff Prompt (`docs/archive/antigravity_ide_kickoff_prompt.md:1-33`):**
  - All 4 operating rules (strict v1 scope, zero-hallucination CLI verification recorded in `ADAPTER_NOTES.md`, unmodified official CLIs + array subprocesses + hard timeouts/process-group cleanup + graceful degradation + unit-tested deterministic core) and all 4 Phase 1 steps (`init`/`doctor`/`status`, `council`/`critique`/`lock`, `bakeoff`/`ui`) are satisfied in v0.1.0.

---

## 4. `ADAPTER_NOTES.md` — Release Verification

- **Verified Live (`ADAPTER_NOTES.md:30-72`):** `agy` (`1.5.30`) and `codex` (`0.177.4`) `READ_ONLY` and `WORKTREE_WRITE` invocations, JSON/JSONL parsers, session resume flags, Windows `.cmd`/`.ps1` shim resolution (`src/rika/config.py:161-198`), and Win32 Job Object process-tree cleanup (`src/rika/proc.py:239-293`) match `ADAPTER_NOTES.md`.
- **Carried-Forward Wave 1 Adapter Nits:**
  - `ClaudeAdapter` Turn 1 omits `--session-id` (uses `-r <session_id>` on resume) and proactively parses `stream-json` `assistant` events alongside `--output-format json` `result` payloads (`src/rika/adapters/claude.py:49-68, 166-168`).
  - `AgyAdapter` relies on `exit_code != 0` in `CliAdapterBase.run_turn` (`src/rika/adapters/base.py:434`) for non-`result` top-level `{"error": ...}` envelopes (`src/rika/adapters/agy.py:81-107`).
- **Host-Blocked / Deferred:**
  - Live authenticated `claude` (`2.1.77`) Turn 1 `OK` and Turn 2 `-r <uuid>` resume remain `NEEDS_USER_AUTH` (`claude auth status` exited `1` with `loggedIn: false` per `ADAPTER_NOTES.md:77, 84`; unauthenticated mapping and JSON/stream-json parsing are covered by unit/contract tests).

---

## 5. Carried-Forward Wave 1 & Wave 2 Nits Ledger (Unchanged in v0.1.0)

### Wave 2 Nits (Carried Forward)
1. **Per-round/attempt staging directory vs. flat `.raw` filename (`src/rika/orchestrator.py:1377-1379`, `src/rika/adapters/base.py:467`, `src/rika/bakeoff.py:1194` vs. `RIKA_ARCHITECTURE_SPEC.md:69`):** Stages redacted `<agent>_turn.md` inside `<staging_root>/r<N>_a<attempt>/` (and `<staging_root>/bakeoff_<run_id>/`), while `codex.py:131` unlinks `<agent>_raw.md` in `finally:` and stream logs follow `<staging_root>/streams/...ndjson`.
2. **`Database.log_event` `round_no` has no default (`src/rika/db.py:1355-1379` vs. `RIKA_ARCHITECTURE_SPEC.md:155-156`):** `_insert_event` resolves `round_no=None` to `rooms.current_round` (`1316-1324`) and redacts `summary_md` (`1326-1330`), while callers pass `None` explicitly (`src/rika/bakeoff.py:546, 587, 785, 931, 1176, 1218`).
3. **`rooms.status == 'ERROR'` does not gate `council`/`critique`/`retry`/`lock` (`src/rika/orchestrator.py:138-149, 225-231, 280-296`, `src/rika/lock.py:214-225`):** Intentionally serves as the recovery path referenced by `run_bakeoff`'s `ERROR` gate (`src/rika/bakeoff.py:1142-1147`).
4. **`rika council` without `[task]` accepts starter `"# Brief\n\n"` (`src/rika/blackboard.py:303`, `src/rika/orchestrator.py:183-188` vs. `RIKA_ARCHITECTURE_SPEC.md:244`).**
5. **`rika lock --edit` checks `supersedes_id` DB existence after editor closes (`src/rika/lock.py:226-292`, `src/rika/db.py:1019-1029`):** Syntax and phase eligibility are validated before opening `$VISUAL`/`$EDITOR`.
6. **Orchestrator-cancelled `TIMEOUT` turns record `duration_ms=0` (`src/rika/orchestrator.py:786-808`).**

### Wave 1 Nits (Carried Forward)
7. **`AdapterHealth.smoke_ok: bool | None = None` additive field (`src/rika/adapters/base.py:68` vs. `RIKA_ARCHITECTURE_SPEC.md:258`).**
8. **`compiler.py` HTML-entity escaping of embedded tags and whole-body fallback bullet scanning (`src/rika/compiler.py:103-107, 362-364` vs. `RIKA_ARCHITECTURE_SPEC.md:104-105`).**
9. **`blackboard.py` `XDG_CACHE_HOME` precedence (`86-87`), `_Locked: <locked_at>_` line (`158`), and oldest-first `render_manifest_md` (`270-284`).**
10. **`db.py` `_is_process_alive` omits `psutil.STATUS_ZOMBIE` check present in `src/rika/proc.py:142-143` (`src/rika/db.py:208-216`).**
11. **`cli.py` `doctor --smoke` exits `0` when all enabled adapters are `MISSING` (`src/rika/cli.py:186-200`).**
