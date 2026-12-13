# AGENTS.md — Project Rika Engineering Governance

This file defines mandatory rules for every human, agent, subagent, and wave working in this repository.

## 1. Core Guardrails (Non-Negotiable)

1. **Zero Hallucination:** Never guess CLI flags, plugin commands, config paths, or library APIs from memory. Verify installed binaries (`--help`, `--version`) and current library docs (`context7`) before writing code.
2. **Zero Drift & v1 Scope Lock:**
   - **In Scope (v1):** Headless CLI core (`rika` in Python 3.14+ / `uv`), `.rika/` blackboard + SQLite WAL state, deterministic zero-LLM `RIKA:BRIEF` delta compiler, Blind Council (`council`, `critique`, `lock`), Parallel Bake-Off (`bakeoff`, `clean`), graceful rate-limit degradation, and thin localhost web UI (`rika ui` using vanilla HTML/CSS/JS + SSE).
   - **Out of Scope (v1 — DO NOT ADD):** Local LLMs / Ollama, 4th-LLM autonomous moderators, 1-shot LLM self-repair on `RIKA:BRIEF`, Electron/Tauri wrappers, IDE-locked plugins, raw OAuth/token proxying, multi-room `.rika/` workspaces, or Node/Vite frontend build pipelines.
3. **ToS & Security Boundaries:**
   - Invoke **only unmodified official vendor CLI binaries** (`agy`, `codex`, `claude`) via safe subprocess argument arrays (never `shell=True` with interpolated strings).
   - Enforce strict **Read-Only Discussion Mode** during `council` and `critique`; only Rika writes to `.rika/` via an out-of-tree staging barrier.
   - Treat `git worktree` strictly as concurrent collision isolation, not an OS security sandbox. Pair with vendor sandbox flags and out-of-tree worktree paths.
   - Validate all filesystem paths against path traversal. Bind `rika ui` strictly to `127.0.0.1` with per-launch token authentication and `Host`/`Origin` validation.
4. **Token & Quota Discipline:**
   - Use deterministic zero-LLM delta compilation (`RIKA:BRIEF` + immediate deterministic fallback, 0 extra LLM calls).
   - Keep full proposals cold on disk in `.rika/artifacts/`. Use stateless delta replay as the guaranteed baseline and native session resume only as an adaptive optimization.
5. **Evidence Over Claims:**
   - Never declare a task, fix, or wave complete without fresh runnable command output, passing tests, and verified edge cases.

## 2. Subprocess & State Invariants (Windows + POSIX)

- **Prompt Delivery:** Always pass prompts via `stdin` (never `argv`, to avoid Windows `cmd.exe` 8,191-char and `CreateProcess` 32,767-char limits).
- **Process-Tree Termination:** Spawn every adapter subprocess in an isolated Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) or POSIX session (`start_new_session=True` + `-PGID`). Track active PIDs for orphan reaping on startup.
- **Atomic File Writes:** Write blackboard files (`DECISIONS.md`, `BRIEF.md`, `MANIFEST.md`, `deltas/*`, `artifacts/*`) via temp file + flush/fsync + `os.replace`.
- **SQLite Concurrency:** Always open `state.sqlite` with `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`, and `BEGIN IMMEDIATE` for write transactions. Guard mutating room commands with an advisory lease.
- **Canonical Decisions:** SQLite `decisions` is the sole canonical append-only store; `.rika/DECISIONS.md` is a deterministic read-only projection.

## 3. Mandatory Plugin & Review Gates

All waves, phases, and checkpoints must obey [docs/LIFECYCLE_GATES.md](docs/LIFECYCLE_GATES.md) and update [docs/CHECKPOINTS.md](docs/CHECKPOINTS.md).

- **Default Execution Mode:** Always use **Subagent-driven** (`superpowers:subagent-driven-development`) for implementing approved wave plans unless the user explicitly overrides it.
- **Per-Wave Conversation Hygiene:** Run **one fresh conversation per wave**. End each wave with a clean commit, updated [docs/CHECKPOINTS.md](docs/CHECKPOINTS.md), and the next wave's approved plan saved under `docs/superpowers/plans/`; use `/compact` mid-wave only if coordinator context grows heavy.
- **Do NOT initialize `ai-wrap` (`.ai-context/`)** in this repository to avoid dual blackboard confusion with `.rika/`.
- **SonarQube fallback:** If the local `sonar` CLI hits sandbox `Access is denied`, use the SonarQube MCP tools (`sonarqube` server) instead; never let local binary permission errors deadlock a wave gate.
- **Source of Truth Docs:**
  - Architecture Spec: [docs/designs/RIKA_ARCHITECTURE_SPEC.md](docs/designs/RIKA_ARCHITECTURE_SPEC.md)
  - Verified CLI Flags: [docs/designs/ADAPTER_NOTES.md](docs/designs/ADAPTER_NOTES.md)
