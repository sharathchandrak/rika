You are acting as a Principal Systems Engineer building **Rika**, a local multi-agent orchestration CLI and localhost discussion room.

I have attached `RIKA_ARCHITECTURE_SPEC.md`. Read it completely before writing any code or creating any files.

### Operating Rules (Strict — No Drift, No Hallucination)
1. **Stay Strictly Within Spec:** Do not add unrequested features, autonomous meta-agents, local LLMs, Electron wrappers, or speculative abstractions. Build only what is defined in `RIKA_ARCHITECTURE_SPEC.md`.
2. **Verify Before Coding (Zero Hallucination):** Do NOT guess or assume CLI flags for `agy`, `codex`, or `claude`. Before implementing the CLI Adapter Layer, run shell commands on this machine (`which`, `--version`, `--help`) to inspect the exact installed binaries, headless flags, JSON output flags, session-resume flags, and read-only permission flags. Document the verified findings in a short `ADAPTER_NOTES.md` before writing adapter code.
3. **Practical, Robust, Secure by Default:**
   - Unmodified official CLI binaries only (strict subprocess execution, no shell injection, pass args as arrays).
   - Hard timeouts and clean process-group termination on every subprocess.
   - Graceful degradation: if one CLI is missing, unauthenticated, or rate-limited, Rika must still operate cleanly with the remaining CLIs.
   - Deterministic, unit-tested code for SQLite state, `RIKA:BRIEF` extraction/fallback, and `git worktree` lifecycle.
4. **No Fluff:** Keep explanations concise, technical, and direct. When you hit an ambiguity or missing CLI capability on this machine, stop and report the exact output rather than inventing a workaround.

### Phase 1 Execution Plan (Start Here)
Do not jump straight into building the web UI. Execute in this exact order and pause for my confirmation at the end of Step 1:

1. **Step 1 — Environment Discovery & Tech Stack Confirmation:**
   - Inspect this workspace and check installed runtimes (`python3`/`uv`, `node`/`pnpm`/`bun`, `git`, `sqlite3`) and the three target CLIs (`agy`, `codex`, `claude`).
   - Propose the cleanest single-language stack for Layer 1 (CLI + core engine) and Layer 2 (thin localhost web UI) based on what is already installed, along with the exact repository directory layout.
   - Output your verified CLI flag matrix (`headless`, `session resume`, `read-only mode`, `rate-limit exit/stderr`) and wait for my approval before scaffolding.

2. **Step 2 — Core Engine & `rika doctor` (After Approval):**
   - Scaffold the project, SQLite schema, `.rika/` blackboard manager, and the deterministic `RIKA:BRIEF` delta compiler with unit tests.
   - Implement the 3 CLI adapters and `rika init` + `rika doctor` + `rika status`.

3. **Step 3 — Blind Council Loop (`rika council`, `rika critique`, `rika lock`):**
   - Implement parallel read-only execution, session resume with `last_seen_seq` watermarks, and human decision locking.

4. **Step 4 — Parallel Bake-Off (`rika bakeoff`) & Local Web UI (`rika ui`):**
   - Implement isolated `git worktree` orchestration and the 3-column localhost discussion room.

Begin **Step 1** now.