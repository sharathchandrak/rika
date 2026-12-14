# Project Checkpoints & Drift Ledger

## Wave Exit Gates

### Wave 0 — Governance, Spec v1.1, Bounded Spike & Wave 1 Plan
- [x] `git init` + `.gitignore` verified (`.rika/` ignored)
- [x] `AGENTS.md`, `GEMINI.md`, `docs/LIFECYCLE_GATES.md`, `docs/CHECKPOINTS.md` codified
- [x] `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.1) passes `/egm:egm-review` with 0 🔴 Blockers
- [x] Python 3.14.3 `--only-binary :all:` wheel check + Win32 Job Object test + bounded CLI spike recorded in `docs/designs/ADAPTER_NOTES.md`
- [x] `docs/superpowers/plans/2026-12-13-wave1-core-engine.md` passes `egm-implementation-readiness` (0 🔴 Blockers) and approved by user (`Subagent-driven`, fresh conversation per wave)

### Wave 1 — Core Engine, Adapters & Diagnostics
- [x] `config.py`, `db.py`, `blackboard.py`, `compiler.py`, `proc.py`, `adapters/{agy,codex,claude}.py`, `cli.py` (`init`, `doctor`, `status`) implemented via strict TDD
- [x] Full unit + mock-CLI contract test suite passing (`74 passed in 15.68s`, `-W error`, 0 warnings)
- [x] `/egm:egm-drift-report docs/designs/` run and logged in ledger below (`docs/designs/2026-12-13_WAVE1_DRIFT_REPORT.md`)
- [x] `superpowers:requesting-code-review` + `sonarqube` check completed *(whole-branch `pro` review + fix wave clean; local `sonar` CLI hit Windows sandbox `Access is denied`, `sonarqube` MCP `search_my_sonarqube_projects` confirmed `rika` is not yet onboarded to SonarQube Cloud — fallback recorded per `AGENTS.md`)*
- [x] `docs/superpowers/plans/2026-12-13-wave2-blind-council.md` drafted and audited via `egm-implementation-readiness` (0 🔴 Blockers)

### Wave 2 — Blind Council Loop (`council`, `critique`, `lock`, `retry`)
- [x] Parallel read-only `council` + out-of-tree staging barrier + atomic publish (`132 passed in 88.94s`, `-W error`, 0 warnings)
- [x] `critique` with adaptive session resume, watermark deltas, and Cold Critic late-joiner handling
- [x] `lock` (CLI flags + `--edit` temp-file workflow) + phase compaction (`archive/decisions_archive.md`)
- [x] `/egm:egm-drift-report docs/designs/` (`docs/designs/2026-12-13_WAVE2_DRIFT_REPORT.md`, 0 Blockers, 0 Majors), whole-branch `pro` code review + scoped fix re-review (`5bb7190`), SonarQube MCP check (`search_my_sonarqube_projects` confirmed `rika` is not yet onboarded — fallback recorded per `AGENTS.md`), and Wave 3 plan (`docs/superpowers/plans/2026-12-13-wave3-bakeoff-and-ui.md`) audited via `egm-implementation-readiness` (0 🔴 Blockers, 0 🟡 Majors)

### Mandatory Dogfood Gate (Wave 2 → Wave 3)
- [x] Real-world CLI dogfood session (`rika init` → `doctor` → `council` → `critique` → `lock`) executed and verified against live `agy` (`1.5.30`) + `codex` (`0.177.4`) (`claude` unauthenticated degraded gracefully to `PARTIAL_OK`); initial dogfood exposed `agy` headless `"command"` permission auto-denial emitting `jetski: no output produced` with empty response + `EXIT=0`, resolved in `9998640` and re-verified clean on `dogfood_repo_v2` before finalizing Wave 3 `rika ui` plan

### Wave 3 — Parallel Bake-Off & Thin Local Web UI (`bakeoff`, `clean`, `ui`)
- [x] Out-of-tree `git worktree` bake-off + orchestrator-owned `bootstrap`/`test`/`lint` runner + `rika clean` *(live `WORKTREE_WRITE` spikes passed `EXIT=0` for `agy --mode accept-edits --sandbox` and `codex -s workspace-write`; `claude` remained `NEEDS_USER_AUTH`, recorded in `docs/designs/ADAPTER_NOTES.md`)*
- [x] Authenticated `127.0.0.1` `rika ui` (vanilla HTML/CSS/JS + SSE) *(pure ASGI Host/Bearer/Cookie/CSRF/CSP middleware, pre-bind ephemeral port discovery, `textContent`-only DOM rendering, and `rika/static/{index.html,styles.css,app.js}` verified inside built wheel)*
- [x] `chrome-devtools-plugin` (`browser` subagent) E2E verification on `rika ui` *(verified live on `http://127.0.0.1:55670`: `/auth` `303` -> `/` with `HttpOnly; SameSite=Strict` cookie + `Cache-Control: no-store`, 3-column non-overlapping layout at `1536px`, `SSE: Connected` + literal `<img src=x onerror=alert(2)>` rendering, `#toggle-decisions-view-btn` hiding `#decisions-list` via `.hidden`, artifact `r1_agy.md` & worktree diff rendering literal `<img ...>` / `<script>` payloads with `0` `<img>` / `<script>` nodes, `POST /api/lock` `D-2` persistence across reload, `0` app JS/CSP errors, and strict `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` headers on all routes)*
- [x] Final `/egm:egm-drift-report docs/designs/`, code review, and `superpowers:verification-before-completion` *(`docs/designs/2026-12-13_WAVE3_DRIFT_REPORT.md` 0 Blockers, 0 Majors; whole-branch `pro` review + consolidated fix wave `d30bb86` + scoped re-review clean; SonarQube MCP `search_my_sonarqube_projects` confirmed `rika` not yet onboarded — fallback recorded per `AGENTS.md`; fresh full suite `162 passed in 162.35s`, `-W error`, 0 warnings)*

### Post-Wave 3 Full Live v1 CLI Dogfood (`init` → `doctor` → `council` → `critique` → `lock` → `bakeoff` → `status` → `clean --all`)
- [x] Live end-to-end v1 dogfood verified against `agy` (`1.5.30`) + `codex` (`0.177.4`) (`claude` unauthenticated degraded gracefully with `status=ERROR`, `check_exit_code=none`):
  - Initial live `rika bakeoff` caught `agy` attempting a verification shell command (`jetski: no output produced`, `EXIT=0`) and `bakeoff.py` recording `check_exit_code=0` on skipped-check errored turns; resolved via Red-Green TDD in `76632ce` (`_BAKEOFF_PROTOCOL` forbids verification shell commands + `check_exit_code=None` on turn error; `164 passed in 148.43s`, `-W error`).
  - Re-verified live `rika bakeoff` -> both `agy` and `codex` finished `status=PASSED` (`check_exit_code=0`, real `pytest -q` `3 passed`, clean `.diff` artifacts), followed by `rika clean --all` (`removed_worktrees=3 removed_branches=3 pruned_logs=4`, `Active worktrees: none`, clean git working tree).

### v0.1.0 Release Polish
- [x] Wave 3 minor drift nits resolved via Red-Green TDD (`d6f9567`, `92eeeb4`): gated `run_bakeoff` on `rooms.status == "ERROR"`, deferred `BAKEOFF` phase & `COOLDOWN_SKIPPED` worktree rows until `_create_candidate_worktrees` succeeds, added >24h `_path_latest_mtime` staging pruning on default `clean` vs unconditional `clean --all`, enforced SQLite round/agent registration across `/api/state` & `/api/artifacts/{round_no}/{agent_name}`, added authenticated `GET /favicon.ico` `204 No Content`, and cleaned up `COOLDOWN_SKIPPED` display in `rika status`
- [x] Documentation, packaging, CI & archival (`30e0d97`): added `README.md`, MIT `LICENSE`, `.github/workflows/ci.yml` (`[ubuntu-latest, windows-latest]` Python 3.14 matrix), PEP 639 metadata + explicit `anyio>=4.16.0` in `pyproject.toml` / `uv.lock`, archived `antigravity_ide_kickoff_prompt.md` to `docs/archive/antigravity_ide_kickoff_prompt.md`, and added `tests/test_packaging.py`
- [x] Release verification, drift report, `pro` review, SonarQube MCP & live Browser E2E: `uv lock --check --offline` exited `0`, `uv build --wheel --offline` built `rika-0.1.0-py3-none-any.whl` (`26` files verified), `uv run --offline pytest -v -W error` passed **`176/176`** (`0` warnings), `docs/designs/2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md` reported `0` Blockers / `0` Majors (all 6 Wave 3 nits resolved), whole-branch `pro` review (`f00d7fb..30e0d97`) returned `Ready to merge / tag? Yes` (`0` Critical, `0` Important, `5` deferred Minor), SonarQube MCP `search_my_sonarqube_projects` confirmed `rika` not yet onboarded (fallback per `AGENTS.md`), and Chrome DevTools `browser` E2E on `http://127.0.0.1:55236` verified `/auth` `303` -> `/`, 3-column UI + `SSE: Connected`, automatic `GET /favicon.ico` `204` (`0` 404s, `0` console errors, `0` app CSP violations), strict `CSP`/`nosniff`/`Referrer-Policy` headers, and `GET /api/artifacts/1/agy` `200`

### Pre-Wave 4 — Live Walkthrough, Roadmap, Spec Rev 1.2 & Wave 4 Plan (v1.x Interop Bridges)
- [x] Full live step-by-step v0.1.0 walkthrough (`init` -> `doctor` -> `council` -> `critique` -> `critique --fresh` -> `lock` -> `bakeoff` -> `ui` -> `clean --all`) completed in an isolated scratch demo repo against live `agy` (`1.5.30`) + `codex` (`0.177.4`) (`claude` disabled/unauthenticated); UI feedback ("Rika Domain" branding, agent model visibility & thinking-depth toggles, deferred UI polish) and backlog captured in `docs/ROADMAP.md`
- [x] `docs/superpowers/specs/2026-12-14-v1x-interop-bridges-design.md` and `docs/designs/RIKA_ARCHITECTURE_SPEC.md` (Rev 1.2) audited via Builder Check + 4-persona EGM review (`egm-zoom-out`, `egm-comprehension`, `egm-design`, `egm-inventive-catalyst`) + re-audit confirming **0 🔴 Blockers**, approved by user
- [x] `docs/superpowers/plans/2026-12-14-wave4-interop-bridges.md` (7 Red-Green TDD tasks) verified against `context7` (`pydantic`, `typer`) + 5-point `writing-plans` self-review + `egm-implementation-readiness` audit & fresh re-audit confirming **0 🔴 Blockers, 0 🟡 Majors**, approved by user for **Subagent-driven** (`superpowers:subagent-driven-development`) execution in a fresh conversation

### Wave 4 — v1.x Interop Bridges (`ReadOnlyDatabase`, `queries.py`, `rika mcp`, `RIKA_NESTED=1`, `rika skill` & `SKILL.md`)
- [ ] Tasks 1–7 in `docs/superpowers/plans/2026-12-14-wave4-interop-bridges.md` implemented via `superpowers:subagent-driven-development` + strict Red-Green TDD (including `superpowers:writing-skills` behavioral pressure tests for `src/rika/skills/rika/SKILL.md`)
- [ ] Full offline verification (`uv lock --check --offline`, `uv run --offline pytest -v -W error` locally and under colored CI env, `uv build --wheel --offline` + dynamic `*.dist-info/` and `rika/skills/rika/SKILL.md` wheel check)
- [ ] Wave 4 boundary gates: `/egm:egm-drift-report docs/designs/`, `superpowers:requesting-code-review`, SonarQube MCP check, clean commit, and `docs/CHECKPOINTS.md` update

---

## Drift Report Ledger

| Date | Wave Boundary | Report File | Discrepancies Found | Human Ruling |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-13 | Wave 0 (Spec Audit) | In-session EGM Review | 6 🔴 Blockers in initial v1 spec; follow-up audit caught `agent_health`, `active_processes`, `round_deltas` retry, `rika ui` XSS/CSP | Revised to Rev 1.1 in `docs/designs/RIKA_ARCHITECTURE_SPEC.md`; verified 0 🔴 Blockers |
| 2026-12-13 | Wave 0 (CLI Spike & Plan) | `ADAPTER_NOTES.md` & Readiness Audit | `claude` currently `loggedIn: false`; `agy --disable-slash-commands` disables `--mode plan` | Documented in `ADAPTER_NOTES.md`; Wave 1 plan passed `egm-implementation-readiness` (0 🔴 Blockers) |
| 2026-12-13 | Wave 1 (Core Engine & Adapters) | `docs/designs/2026-12-13_WAVE1_DRIFT_REPORT.md` | 4 Major drift items resolved in `e96199f` (`status` turn counts, Codex `_raw.md` cleanup, `.ps1` shims, `clear_cooldown` lease fencing); additive `AdapterHealth.smoke_ok: bool \| None = None` kept for `--smoke` safety | Keep `AdapterHealth.smoke_ok` (backwards-compatible) or reflect in Spec Rev 1.2 if desired; Wave 1 verified 74/74 passing (`-W error`) |
| 2026-12-13 | Wave 2 (Blind Council, Dogfood & Plan) | `docs/designs/2026-12-13_WAVE2_DRIFT_REPORT.md` | 0 Blockers, 0 Majors; resolved Wave 1 `log_event`, per-round/attempt staging, and `TIMEOUT` health persistence nits; 6 minor nits documented; live dogfood fixed `agy` headless permission-denied empty turns (`9998640`) | Wave 2 verified 132/132 passing (`-W error`); Wave 3 plan `docs/superpowers/plans/2026-12-13-wave3-bakeoff-and-ui.md` passed `egm-implementation-readiness` (0 🔴 Blockers) |
| 2026-12-13 | Wave 3 (Bake-Off, Loopback UI & Release Gates) | `docs/designs/2026-12-13_WAVE3_DRIFT_REPORT.md` | 0 Blockers, 0 Majors; resolved `bakeoff`/`clean`/`ui` deferred scope, verified live `agy`/`codex` `WORKTREE_WRITE` spikes in `ADAPTER_NOTES.md`, fixed 3 elevated `bakeoff.py` review findings in `d30bb86` and live dogfood prompt/exit-code bugs in `76632ce`; 7 minor nits documented | Wave 3 + full live v1 dogfood + live Chrome DevTools `browser` E2E all verified (`164/164` passing `-W error` + wheel packaging clean) |
| 2026-12-14 | v0.1.0 Release Polish | `docs/designs/2026-12-14_V0_1_0_RELEASE_DRIFT_REPORT.md` | 0 Blockers, 0 Majors; all 6 Wave 3 nits + `/favicon.ico` `204` + `README`/`LICENSE`/CI/`anyio` packaging resolved (`d6f9567`, `92eeeb4`, `30e0d97`); 4 release-surface minor nits + 13 carried-forward Wave 1/2 nits documented | Whole-branch `pro` review clean (`Yes`, 5 minors deferred with explicit SDD rulings); live Browser E2E (`204` favicon) + `176/176` `-W error` + wheel verified; tagged `v0.1.0` |
| 2026-12-14 | Pre-Wave 4 (Spec Rev 1.2 & Plan) | In-session EGM Spec & Readiness Audits | Initial 4-persona EGM spec review flagged 7 🔴 Blockers / 15 Majors; initial `egm-implementation-readiness` audit flagged 4 🔴 Blockers / 6 Majors (all resolved in design doc, Spec Rev 1.2, and Wave 4 plan) | Fresh 4-persona EGM re-audit & fresh `egm-implementation-readiness` re-audit confirmed **0 🔴 Blockers, 0 🟡 Majors**; user approved Wave 4 plan for Subagent-driven execution in a fresh conversation |
