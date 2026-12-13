# Lifecycle Gates & Plugin Governance

Every phase, wave, and risky architectural change in Project Rika is gated by verified Antigravity plugins.

## 1. Plugin-to-Lifecycle Mapping

| Lifecycle Stage | Mandatory Plugins / Skills | Exit Criteria |
| :--- | :--- | :--- |
| **Design & Spec** | `superpowers:brainstorming` → `/egm:egm-review` (`egm-zoom-out`, `egm-comprehension`, `egm-design`, `egm-inventive-catalyst`) | Zero unresolved 🔴 Blockers on `docs/designs/RIKA_ARCHITECTURE_SPEC.md` |
| **Pre-Wave Planning** | `superpowers:writing-plans` + `context7` (verify Python/web library APIs) + `egm-implementation-readiness` | Unambiguous file paths, signatures, tests, and zero 🔴 Blockers in wave plan |
| **Mid-Cycle Implementation** | `superpowers:subagent-driven-development` (default execution mode), `superpowers:using-git-worktrees` (when isolating waves), `superpowers:test-driven-development` (strict Red-Green-Refactor), `superpowers:systematic-debugging` (on any unexpected failure) | Failing test observed before implementation; zero blind patching |
| **Checkpoint / Wave Boundary** | `/egm:egm-drift-report` (`docs/designs/` vs live code) + `superpowers:requesting-code-review` + `sonarqube` MCP (`sonar-analyze` / quality gate) + clean git commit + `docs/CHECKPOINTS.md` update + next wave plan | Explicit human decision on any spec↔code drift; zero unresolved critical issues; ready for a fresh conversation per wave |
| **Wave 2 → Wave 3 Dogfood Gate** | Live CLI end-to-end run (`rika init` → `doctor` → `council` → `critique` → `lock`) | Verified real-world Blind Council output before finalizing Wave 3 `rika ui` plan |
| **Layer 2 UI & Release Gate** | `chrome-devtools-plugin` (`browser` subagent E2E on `rika ui`) + `superpowers:verification-before-completion` + `superpowers:finishing-a-development-branch` | Fresh passing test suite, smoke tests, and live UI E2E verification |

## 2. Adopted vs. Rejected Plugins

### Adopted
- **`egm`:** Fresh-context Goldfish architecture audits (`/egm:egm-review`) and spec-vs-code drift detection (`/egm:egm-drift-report`).
- **`superpowers`:** Structured brainstorming, TDD planning/execution, systematic debugging, code review, and verification gates.
- **`context7`:** Authoritative documentation lookup for Python dependencies (`typer`, `pydantic`, `starlette`, `uvicorn`, `httpx`, `pytest`).
- **`chrome-devtools-plugin`:** Live browser E2E, SSE stream, and security/accessibility verification for `rika ui` (Layer 2).
- **`sonarqube` (MCP):** Static quality and security review. *Fallback policy:* if local `sonar` CLI encounters Windows sandbox `Access is denied`, use SonarQube MCP tools rather than blocking a gate.

### Explicitly Rejected (Not Used in Rika)
- **`ai-wrap`:** Skipped to avoid dual-blackboard confusion between `.ai-context/` and `.rika/`.
- **Unrelated Domain Plugins:** `android-cli-plugin`, `canva`, `cloudflare`, `data-agent-kit-plugin`, `figma`, `firebase`, `gdrive`, `gemini-api`, `google-cloud-developer`, `google-developer-knowledge`, `google-health-developer`, `invideo`, `kling-ai`, `mobbin`, `n8n-skills`, `railway`, `robotics`, `sentry`.
