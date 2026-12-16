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

## 3. Wave 6 + Wave 6.1 (`v0.4.0`): Cyber-Dojo UI Studio, Atmospheric Motion & Timeout Fixes *(Completed in `v0.4.0`)*
- **Design Docs:** [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](superpowers/specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md) + [2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md](superpowers/specs/2026-12-16-wave6-1-ui-polish-and-timeout-fix-design.md)
- **Scope Delivered:**
  - `agy` model-family deduplication, per-model `supported_efforts` validation (preventing `--effort` conflicts/errors on orchestrator and bounded-effort models), benign `stderr` progress cleanup, and `finished_reason == "print_timeout"` `TIMEOUT` mapping.
  - Out-of-tree disk-persisted model cache (`model_cache.json`) for `0ms` startup model loading.
  - Additive structured activity telemetry on `StreamEvent` (`activity`, `detail`, `sub_activity`) emitted across adapters, `orchestrator.py`, and concise single-line `detail` tickers in `bakeoff.py`, plus post-lock cumulative `total_turns` projection in `collect_room_state()`.
  - Placeholder `# Brief` guard preventing accidental empty Round 1 council execution.
  - Zero-build **Option A / Style A (Cyber-Dojo / Domain Expansion) / Layout 1 (Stage-First Cockpit)** UI studio: anchored searchable Model Picker Popover + Effort Guard, above-the-fold Task Composer, phase-aware `#stage-phase-banner` + responsive HTML/SVG Mecha-Orb Stage with atmospheric motion & traveling conduit packets, human-readable `#action-feedback` banner, collapsible Raw SSE Console, persistent shared Inspector beside Tabbed Workspace, and WCAG Pause Motion toggle.

---

## 4. Wave 7 (`v0.5.0` / `v2.0`): Lead Orchestrator & Bounded Divide-and-Conquer Swarms *(Track B — Planned)*
- **Scope Expansion Beyond v1:** Explicitly relaxes the original v1 "no 4th-LLM moderator" scope lock into a dedicated third orchestration mode alongside Blind Council and Parallel Bake-Off:
  - **Selectable Lead Orchestrator Model:** Any authenticated CLI (`agy`, `codex`, or `claude`) decomposes complex tasks into a structured **Task Graph (DAG)** of specialized roles (absorbing the prior `Builder -> Reviewer -> Verifier` relay concept) with **disjoint file scopes** to prevent git merge conflicts.
  - **Mandatory Human Checkpoint Before Fan-Out:** User reviews and edits the proposed Swarm DAG on the Style A Cyber-Dojo Canvas before launching workers.
  - **Bounded Quota & Safety Guardrails:** `max_concurrent_workers`, `max_total_subtasks`, `max_depth = 2`, per-provider concurrency caps, isolated worktree execution per coding subtask, graceful 429 cooldown fallback, and orbiting sub-agent orbs rendered natively in the Cyber-Dojo UI slot prepared in Wave 6.

---

## 5. Deferred Future Advancements
- **Optional `rika[ui]` Extra / Split UI Wheel:** Separate Starlette/Uvicorn UI dependencies into an optional `rika[ui]` extra (or companion wheel) if UI dependencies ever grow beyond the current thin local server footprint.
- **Optional BYOK Vendor Python SDK Adapters:** Add optional API-key (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) adapters behind `BaseAdapter` for headless CI/automation without replacing Rika's core unmodified official CLI subprocess engine (preserving flat-rate subscription compatibility and ToS boundaries).
- **Long-Term Rust Core Rewrite Evaluation:** Re-evaluate porting the CLI/state/daemon core to Rust only after Track A and Track B UX/orchestration settle (cloud LLM inference dominates 99%+ of runtime today, so Python ergonomics take priority while the protocol evolves).

---

## 6. Maintenance & Verification Backlog
- **Resolved in `475d8c2` (`v0.2.0`):**
  - Reordered `run_bakeoff` to check `phase` before `rooms.status == "ERROR"` and removed duplicate `_validate_agent_name` ([src/rika/bakeoff.py](../src/rika/bakeoff.py)).
  - Materialized a filtered read-only `.rika/` subset (`BRIEF.md`, `DECISIONS.md`, filtered `MANIFEST.md`, redacted `< N` artifacts; excluding Round `>= N`, `state.sqlite*`, `config.toml`, `deltas/`, `archive/`) inside `_IsolatedRetryWorkspace` ([src/rika/orchestrator.py](../src/rika/orchestrator.py)).
  - Added `[project.urls]` and `hatchling>=1.27.0` lower bound in [pyproject.toml](../pyproject.toml).
  - Documented `$VISUAL` precedence before `$EDITOR` (`notepad`/`vi` fallback) for `rika lock --edit` in [README.md](../README.md) and [src/rika/cli.py](../src/rika/cli.py), and cleaned up unused `tomllib` import/catch in [src/rika/mcp_server.py](../src/rika/mcp_server.py).
- **Resolved in Wave 6.1 / `v0.4.0`:** Live `claude` (`2.1.348 (Claude Code)`) `ClaudeAdapter` verification completed cleanly (`auth status` `loggedIn: true`, Turn 1 `READ_ONLY`, Turn 2 `-r` resume, `WORKTREE_WRITE` + `--model sonnet --effort low`), recorded in [ADAPTER_NOTES.md](designs/ADAPTER_NOTES.md).
- **SonarQube Cloud Onboarding *(Deferred — Low Priority)*:** Connect `sharathchandrak/rika` to SonarQube Cloud and record project key / quality gate status.
