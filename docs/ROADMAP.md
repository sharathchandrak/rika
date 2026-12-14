# Project Rika — Post-v0.1.0 Roadmap

Tracks planned v1.x features, live dogfooding findings, and deferred maintenance items following the `v0.1.0` release.

---

## 1. v1.x Interop Bridges *(In Progress / Next)*
- **Read-only `rika mcp` server & IDE `SKILL.md`:** Expose `.rika/` blackboard state, decisions, rounds, events, cold artifacts, and bake-off diffs to IDE coding agents without manual copy-paste or violating Rika's single-writer guarantees (including `Database.list_round_agents()` unbounded parity and dynamic `*.dist-info/` wheel checks in `.github/workflows/ci.yml`).
- **Process:** `superpowers:brainstorming` → Spec Rev 1.2 (`/egm:egm-review`) → `superpowers:writing-plans` + `egm-implementation-readiness` → Subagent-driven TDD implementation.

---

## 2. v1.x UI & Agent Ergonomics *(Live Walkthrough Findings)*
Captured from live end-to-end dogfooding of `rika ui` (`v0.1.0`):

- **Domain Branding ("Rika Domain"):**
  - Rebrand user-facing UI/docs terminology from "Room" to **Rika Domain** (leaning into the Jujutsu Kaisen *Domain Expansion* metaphor already established in [RIKA_ARCHITECTURE_SPEC.md](designs/RIKA_ARCHITECTURE_SPEC.md)), while preserving internal SQLite `rooms` table schemas and CLI command compatibility.
- **Agent Model Visibility & Controls:**
  - **Stage 1 — Read-Only Visibility:** Surface each agent's configured or active reported model under the Agents panel in `rika ui` and `rika status`, parsed from verified vendor CLI structured JSON (`init`/`result`) envelopes and `.rika/config.toml`.
  - **Stage 2 — Interactive Overrides:** After verifying exact vendor CLI flags via `--help` in [ADAPTER_NOTES.md](designs/ADAPTER_NOTES.md) (zero-hallucination guardrail), add optional per-agent `model` and thinking-depth / reasoning-effort settings in `.rika/config.toml` and corresponding UI toggles.
- **Additional UI Tweaks *(Deferred)*:**
  - Dedicated placeholder for further layout, visual polish, and workflow ergonomics surfaced during future `rika ui` sessions.

---

## 3. v1.x Adversarial Relay Mode
- **`Builder -> Reviewer -> Verifier` Staged Execution:** Structured relay pipeline deferred from v1 scope in [RIKA_ARCHITECTURE_SPEC.md](designs/RIKA_ARCHITECTURE_SPEC.md) (brainstorming → Spec Rev 1.2 → implementation plan).

---

## 4. Maintenance & Verification Backlog (`v0.1.1` / Pre-Next-Release)
- **Optional Core & Packaging Polish (from `v0.1.0` drift audit):**
  - Check `phase` before `rooms.status == "ERROR"` in `run_bakeoff` ([src/rika/bakeoff.py](../src/rika/bakeoff.py)).
  - Materialize a filtered read-only `.rika/` subset (`BRIEF.md`, `DECISIONS.md`, filtered `MANIFEST.md` covering rounds `< N` only, `artifacts/r1..r<N-1>_*.md`, excluding Round `N` artifacts and `state.sqlite`) inside `_IsolatedRetryWorkspace` so retried Round `>= 2` critics can inspect prior-round cold artifacts referenced in `MANIFEST.md`.
  - Add `[project.urls]` (`Homepage`, `Repository`, `Issues`) and a minimum version bound on `hatchling` in [pyproject.toml](../pyproject.toml).
  - Document `$VISUAL` precedence before `$EDITOR` (with `notepad`/`vi` fallback) for `rika lock --edit` in [README.md](../README.md).
- **Live `claude` Adapter Verification:** Verify `ClaudeAdapter` Turn 1/2 (`-r` resume) + `WORKTREE_WRITE` live once an authenticated Claude subscription is available and update [ADAPTER_NOTES.md](designs/ADAPTER_NOTES.md).
- **SonarQube Cloud Onboarding:** Connect the `rika` repository to SonarQube Cloud and record project key / quality gate status.
