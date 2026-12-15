# Project Rika — Post-v0.1.0 Roadmap

Tracks planned v1.x features, live dogfooding findings, and deferred maintenance items following the `v0.1.0` release.

---

## 1. v1.x Interop Bridges *(Completed in Wave 4 / v0.2.0)*
- **Read-only `rika mcp` server & IDE `SKILL.md`:** Delivered `ReadOnlyDatabase`, shared Layer 1 `src/rika/queries.py`, zero-dependency tool-only stdio `rika mcp`, `RIKA_NESTED=1` recursion guard (including empty-tool nested MCP handshake), bundled pressure-tested `SKILL.md` (`rika skill`), dynamic `*.dist-info/` wheel checks in `.github/workflows/ci.yml`, global `SKILL.md` installation, and live `agy` (`1.5.31`) + `codex` (`0.177.4`) interop dogfood.

---

## 2. v1.x UI & Agent Ergonomics *(Completed in Wave 5 / v0.3.0)*
Delivered in Wave 5 (`62c5a7a`) and released as `v0.3.0`:

- **Domain Branding ("Rika Domain"):** Rebranded user-facing UI titles/labels, CLI copy, MCP prose, core domain messages, `README.md`, and `SKILL.md` to **Rika Domain** while preserving internal SQLite `rooms`/`room_id` schemas, TOML `[room]`, JSON `"room"`, `"not initialized"`, and MCP tool schemas.
- **Agent Model & Thinking-Depth Visibility + Overrides:** Added `room.smoke_timeout_sec = 90` (`rika doctor --smoke-timeout`), per-agent `model`/`effort` config validation & verified adapter flags (`agy`, `codex`, `claude`), rollback-safe `reported_model` provenance & session config-drift invalidation, uniform `queries.py` / `rika status` / `rika mcp` model/effort surfacing, lease-fenced `POST /api/agents/{agent_name}`, lock-free/TOCTOU-guarded zero-token `POST /api/models/discover`, in-place 1 Hz SSE DOM reconciliation, and phase/lease/quorum-aware `Phase Actions`.
- **Additional UI Tweaks *(Deferred)*:** Dedicated placeholder for further layout, visual polish, and workflow ergonomics surfaced during future `rika ui` sessions.

---

## 3. v1.x Adversarial Relay Mode
- **`Builder -> Reviewer -> Verifier` Staged Execution:** Structured relay pipeline deferred from v1 scope in [RIKA_ARCHITECTURE_SPEC.md](designs/RIKA_ARCHITECTURE_SPEC.md) (brainstorming → Spec Rev 1.2 → implementation plan).

---

## 4. Maintenance & Verification Backlog
- **Resolved in `475d8c2` (`v0.2.0`):**
  - Reordered `run_bakeoff` to check `phase` before `rooms.status == "ERROR"` and removed duplicate `_validate_agent_name` ([src/rika/bakeoff.py](../src/rika/bakeoff.py)).
  - Materialized a filtered read-only `.rika/` subset (`BRIEF.md`, `DECISIONS.md`, filtered `MANIFEST.md`, redacted `< N` artifacts; excluding Round `>= N`, `state.sqlite*`, `config.toml`, `deltas/`, `archive/`) inside `_IsolatedRetryWorkspace` ([src/rika/orchestrator.py](../src/rika/orchestrator.py)).
  - Added `[project.urls]` and `hatchling>=1.27.0` lower bound in [pyproject.toml](../pyproject.toml).
  - Documented `$VISUAL` precedence before `$EDITOR` (`notepad`/`vi` fallback) for `rika lock --edit` in [README.md](../README.md) and [src/rika/cli.py](../src/rika/cli.py), and cleaned up unused `tomllib` import/catch in [src/rika/mcp_server.py](../src/rika/mcp_server.py).
- **Live `claude` Adapter Verification *(Deferred — Low Priority)*:** Pending `claude auth login` on host machine; verify `ClaudeAdapter` Turn 1/2 (`-r` resume) + `WORKTREE_WRITE` live and update [ADAPTER_NOTES.md](designs/ADAPTER_NOTES.md).
- **SonarQube Cloud Onboarding *(Deferred — Low Priority)*:** Connect `sharathchandrak/rika` to SonarQube Cloud and record project key / quality gate status.
