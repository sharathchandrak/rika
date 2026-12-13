# GEMINI.md — Antigravity Host Governance Mirror

This repository uses [AGENTS.md](AGENTS.md) as the canonical engineering governance file. Read and follow:
1. [AGENTS.md](AGENTS.md) — Non-negotiable guardrails, v1 scope lock, subprocess/SQLite invariants.
2. [docs/LIFECYCLE_GATES.md](docs/LIFECYCLE_GATES.md) — Mandatory EGM, Superpowers, Context7, SonarQube MCP, and Chrome DevTools plugin gates.
3. [docs/CHECKPOINTS.md](docs/CHECKPOINTS.md) — Wave exit gates and drift-report ledger.
4. [docs/designs/RIKA_ARCHITECTURE_SPEC.md](docs/designs/RIKA_ARCHITECTURE_SPEC.md) and [docs/designs/ADAPTER_NOTES.md](docs/designs/ADAPTER_NOTES.md).

## Key Host Reminders
- **Default execution:** Use **Subagent-driven** (`superpowers:subagent-driven-development`) for wave plans; run **one fresh conversation per wave**.
- **Do NOT initialize `ai-wrap` (`.ai-context/`)** in this repo.
- If local `sonar` CLI hits sandbox `Access is denied`, use the `sonarqube` MCP server instead.
- Never guess CLI flags or library APIs; verify with `--help` / `context7`.
- Never declare work done without fresh test/command output.
