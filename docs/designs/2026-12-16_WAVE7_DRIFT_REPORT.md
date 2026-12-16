# 2026-12-16 — Wave 7 (`v0.5.0`) Spec-vs-Code Drift Report

**Scope:** `c:/Own Projects/Sandboxes/rika` (`main` across Wave 7 commits through `17ae03f`, pre-`0.5.0` version bump) audited strictly **read-only** via `egm-codebase-details` against [2026-12-16-wave7-swarm-orchestrator-design.md](../superpowers/specs/2026-12-16-wave7-swarm-orchestrator-design.md), [RIKA_ARCHITECTURE_SPEC.md](RIKA_ARCHITECTURE_SPEC.md) (Rev 1.5), [ADAPTER_NOTES.md](ADAPTER_NOTES.md), [README.md](../../README.md), [SKILL.md](../../src/rika/skills/rika/SKILL.md), and [ROADMAP.md](../ROADMAP.md).

---

## Executive Summary

- **🔴 Blockers:** `0`
- **🟡 Majors:** `0`
- **🔵 Minor / Nits:** `7` Wave 7 documentation minor nits + carried-forward minor nits from prior waves
- **Packaging Note:** During the pre-bump audit snapshot on `17ae03f`, `pyproject.toml:3` and `src/rika/__init__.py:3` were intentionally still at `0.4.0` prior to the release version bump to `0.5.0`.

---

## 1. Confirmed Implementation-to-Documentation Alignment

1. **CLI Commands, Flags & `RIKA_NESTED=1` (`src/rika/cli.py`, `tests/test_cli.py`):** Confirmed all 13 top-level commands (`init`, `doctor [--smoke] [--smoke-timeout]`, `status [--clear-cooldown]`, `council [task] [--allow-partial]`, `critique [--fresh] [--allow-partial]`, `retry [--force]`, `lock [--title] [--body] [--supersedes] [--edit]`, `bakeoff [spec] [--allow-dirty]`, `clean [--all]`, `swarm {start,status,pause,resume,cancel,inject,override,promote,clean}`, `ui [--port]`, `mcp [--repo] [--print-config]`, `skill [--install] [--target] [--output] [--force]`), lazy imports, and `RIKA_NESTED=1` nesting guard (exit `2` on guarded commands and all 9 `swarm` subcommands).
2. **Configuration Defaults & Validation Bounds (`src/rika/config.py`, `tests/test_config.py`):** Confirmed `SwarmConfig`, `BudgetConfig`, `RoomConfig`, `_validate_agent_identifier`, `MODEL_ID_RE`, and `SUPPORTED_EFFORTS_BY_ADAPTER` match `RIKA_ARCHITECTURE_SPEC.md`, `README.md`, and `docs/ROADMAP.md`.
3. **SQLite WAL Schema, Concurrency & Queries (`src/rika/db.py`, `src/rika/queries.py`, `tests/test_db.py`, `tests/test_queries.py`):** Confirmed `ReadOnlyDatabase.connect_read_only()` (`busy_timeout=5000`, `query_only=ON`, `foreign_keys=ON`), `Database` WAL + `BEGIN IMMEDIATE` `_write_tx()`, additive tables `swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`, `active_processes.{task_id, role}`, unmigrated DB fallback, preserved 12-key `collect_room_state()` contract, 5-key `read_swarm_state()`, and `check_swarm_phase_compatibility()` + `bakeoff.run_clean()` swarm guards.
4. **Worktrees, Git Validation, DAG & Tier 1 / Tier 2 Execution (`src/rika/worktrees.py`, `src/rika/swarm_schemas.py`, `src/rika/swarm.py`, `src/rika/prompts.py`, `tests/test_swarm.py`, `tests/test_swarm_git.py`):** Confirmed shared `worktrees.py` plumbing, `rika/swarm/<run_id>/integration` + `rika/swarm/<run_id>/t<task_id>_a<attempt_no>` branch naming (avoiding Git files-ref D/F conflict), out-of-tree `<worktree_root>/<repo_hash>/swarm_<run_id>/...` paths, pre-test staging + `_FORBIDDEN_INDEX_MODES` (`120000`, `160000`) + `casefold()` `allowed_paths` + 22 Windows reserved filenames, Tier 1 `PASSED`/`FAILED`/`NONE_CONFIGURED`, Tier 2 Cross-CLI + `SELF_VERIFIED` failover, nonced `<rika_untrusted_data>` XML wrappers (`secrets.token_hex(8)`), and clean separation between `clean` (`rika clean`) and `swarm clean` (`rika swarm clean`).
5. **Loopback Web UI, SSE & Option C Cockpit (`src/rika/ui_server.py`, `src/rika/static/{index.html,styles.css,app.js}`, `tests/test_ui_server.py`, `tests/test_ui_static.py`):** Confirmed all Swarm REST endpoints, `202 Accepted` on `/api/swarm/start` & `/resume`, `_SecurityMiddleware` (`Host`, cookie/bearer auth, CSRF across `POST|PUT|PATCH|DELETE` + `/api/stream` `Sec-Fetch-Site`/`Origin`, CSP), `event: swarm` diff streaming + 200-line SSE replay, `_SWARM_SHUTDOWN_TIMEOUT_SEC = 4.0` + `timeout_graceful_shutdown=5`, 6 workspace tabs (`Artifacts | Bake-Off | Swarm | Decisions | History | Brief`), `#swarm-cockpit`, `data-swarm-action` vs `data-action`, `makeSwarmActivityKey`, 3 persistent `<dialog>` popovers, and `textContent`-only rendering.
6. **`ADAPTER_NOTES.md`, MCP & Guardrails (`pyproject.toml`, `src/rika/adapters/`, `src/rika/mcp_server.py`, `src/rika/compiler.py`):** Confirmed dependency table, live `agy 1.5.32` (`finished_reason == "print_timeout"`), `codex-cli 0.177.4`, `claude 2.1.348 (Claude Code)` notes, read-only MCP server (`5` tools, `2025-06-18`), zero local LLMs / 4th-LLM moderators, and zero-build vanilla static frontend.

---

## 2. Minor / Nits (`7` 🔵 Minor / Nit)

1. **`RIKA_ARCHITECTURE_SPEC.md:126` (`RIKA:BRIEF` non-empty check):** Spec prose says non-empty `position` and `key_choices`; `src/rika/compiler.py:432-437` accepts any `BriefData` with at least one non-empty field across all 4 keys (`_format_brief_data` renders `(none)` when `position`/`key_choices` is empty).
2. **`docs/ROADMAP.md:38` (`edit` control grouping):** Groups `edit` alongside CLI subcommands (`pause [--immediate], resume, cancel, inject, edit, override`); `edit` is an HTTP/UI control (`PATCH /api/swarm/tasks/{task_id}`, `#swarm-edit-dialog`, `swarm.edit_swarm_task`), while `rika swarm` exposes 9 CLI subcommands.
3. **`src/rika/skills/rika/SKILL.md:50` (`rika clean [--all]` summary):** Mentions preserving `rika/swarm/*` branches, omitting that active-swarm staging logs (`swarm_*.ndjson` / `swarm_*`) are also skipped when `--all` runs while a non-terminal swarm run exists (`bakeoff.py:1020-1039`, `worktrees.py:1004-1020`, already documented in `README.md:97` and `RIKA_ARCHITECTURE_SPEC.md:328`).
4. **`src/rika/skills/rika/SKILL.md:48, 53` (quick-reference optional flags):** Quick-reference table omits optional `[--edit]` on `rika lock` (`cli.py:801-807`) and `[--description TEXT]` / `[--task-key KEY]` on `rika swarm inject` (`cli.py:1017-1025`).
5. **`README.md:16, 151` (SSE events & CSRF summary):** Lists `SSE (snapshot, swarm, stream)` without mentioning `heartbeat` / `error`, and summarizes `POST/PATCH` CSRF without noting `PUT`/`DELETE` in `_MUTATING_METHODS` or the `GET /api/stream` CSWSH check (`RIKA_ARCHITECTURE_SPEC.md:61` documents all methods).
6. **`RIKA_ARCHITECTURE_SPEC.md:175, 177, 190-193` (DDL prose shorthand):** Summarizes column order slightly differently on `agent_health` (`reported_*` vs `updated_at`) and `agent_sessions` (`model, effort` vs `archived_at`), and omits `NOT NULL` shorthand in prose for 5 Swarm status/command `CHECK` columns (`db.py:67-90, 188, 220, 254, 271, 273`).
7. **`RIKA_ARCHITECTURE_SPEC.md:137` (`.worktrees/` `.gitignore` parenthetical):** Refers to `.worktrees/` as `(guarding custom local worktree_root overrides)`, whereas `blackboard.py:113-116` explicitly rejects in-repo `worktree_root` paths (making `.gitignore`'s `.worktrees/` entry defense-in-depth).
