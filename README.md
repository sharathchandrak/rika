# Rika

**Rika** is a deterministic multi-agent orchestration CLI and authenticated localhost **Rika Domain** (`127.0.0.1`) for coordinating frontier coding CLIs (`agy`, `codex`, `claude`) without copy-pasting transcripts, burning quotas on repeated context, or causing concurrent file collisions.

## Overview & Scope

Rika acts as an external, persistent storage and orchestration layer over `.rika/` and SQLite WAL state while invoking **unmodified official vendor CLI binaries** (`agy`, `codex`, `claude`) via safe subprocess argument arrays.

**Core Capabilities (`v1.x` + Track B Swarm Orchestrator):**
- Headless CLI control plane (`rika`) in Python 3.14+ managed by `uv`.
- `.rika/` blackboard projection + SQLite WAL state (`state.sqlite`).
- Deterministic zero-LLM `RIKA:BRIEF` parser and delta compiler.
- Blind Council (`rika council`, `rika critique`, `rika retry`, `rika lock`) in strict read-only mode.
- Parallel out-of-tree `git worktree` implementation bake-offs (`rika bakeoff`, `rika clean`).
- **Autonomous Swarm Orchestrator (`rika swarm`, Track B):** Selectable `READ_ONLY` Lead Orchestrator decomposes multi-file goals into a Kahn-validated Task DAG (`allowed_paths` prefix locks, preferring disjoint per-module test files `tests/test_<module>.py`) dispatched across healthy CLIs via fair least-used + load-aware scheduling (`max_total_workers` `1..6`, `max_concurrent_per_cli` `1..4`, configurable via `rika swarm config` / UI), with startup stale-`ERROR` auto-heal, role-scoped circuit breakers, Two-Tier Verification (pre-test commit + drift trial-rebase + Tier 1 `lint_cmd`/`test_cmd` with optional `test_parallel` + load-aware late-binding Tier 2 cross-CLI Verifier) onto an isolated `rika/swarm/<run_id>/integration` branch and explicit human `rika swarm promote`. Includes deterministic upstream -> downstream DAG handoffs (`handoff_md`) and Step-A/Step-B Out-of-Scope (OOS) `[SCOPE_ESCALATION]` early recovery.
- **Scoped Empirical Domain Memory (`rika memory`):** Verification-gated (`final_tier1_status == "PASSED"`), zero-extra-LLM `domain_memories` SQLite store + atomic `.rika/MEMORY.md` mirror harvesting module-resolution fixes (Channel A `convention`) and coupled source <-> test invariants (Channel B `invariant`) with path-scoped nonced `<rika_untrusted_data role="repo_memory">` prompt injection while keeping `decisions` -> `.rika/DECISIONS.md` (`rika lock`) canonical.
- Graceful rate-limit cooldowns, zero-token health recovery (`rika doctor --reset-health` and UI `Check Health` / `Re-probe` preserving active `429` cooldowns), quorum/failover handling, and an authenticated localhost **Option C Hybrid Split Cockpit** web UI (`rika ui`) built with Starlette/Uvicorn, synchronized SSE (`snapshot`, `swarm`, `stream` with delta coalescing), live topbar `SWARM RUNNING`/`SWARM PAUSING` status, Fixed Slot Bay worker cards with `handoff` pose and single-owner `VERIFIER & BRANCH`, expressive role-locked **Chibi Mecha Workshop Bots** (`Commander`, `Forge Mech`, `Aegis Inspector`, `Scholar`) with human-readable activity captions, and vanilla HTML/CSS/JS.
- Read-only stdio MCP server (`rika mcp`) and bundled `SKILL.md` installer (`rika skill`) for external IDE agents.

**Explicit non-goals:**
- No local LLMs / Ollama, no 4th-LLM autonomous moderators in Blind Council/Critique, and no 1-shot LLM self-repair turns on `RIKA:BRIEF`.
- No recursive swarm-of-swarms (`RIKA_NESTED=1` enforces flat single-level `depth = 1` workers) and no unpromoted `repo_root` auto-mutation.
- No OAuth/token extraction or raw API proxying (unmodified official vendor CLIs only).
- No multi-domain `.rika/` workspaces (one `default` domain per repository).
- No Electron/Tauri wrappers, IDE-locked plugins, or Node/Vite frontend build pipelines.

## Prerequisites & Local Installation

**Prerequisites:**
- `Python >=3.14`
- [`uv`](https://docs.astral.sh/uv/)
- `git`
- Authenticated official vendor CLIs for the agents you enable: `agy`, `codex`, and/or `claude` (Rika also discovers default `agy` and VS Code extension `codex` paths on Windows/POSIX and resolves Windows `.cmd`/`.ps1` shims directly to `node.exe`).

**Install locally from source** (Rika is currently distributed from source, not PyPI):

```powershell
# Clone and install into the project environment
uv sync

# Run via uv
uv run rika --help

# Or install the CLI tool globally from the local checkout
uv tool install .
rika --help
```

## Quickstart Workflow

```powershell
# 1. Initialize .rika/ blackboard, config.toml, SQLite state, and .gitignore
rika init

# 2. Verify git and installed vendor CLIs (add --smoke [--smoke-timeout 90] for a minimal live check)
rika doctor

# 3. Run Round 1 Blind Council across enabled agents in read-only mode
rika council "Design a deterministic rate-limit retry policy"

# 4. Run Round 2+ Blind Critique over compiled peer deltas
rika critique

# 5. Lock a canonical architecture decision into SQLite + .rika/DECISIONS.md
rika lock --title "Use exponential backoff" --body "Cap retries at 3 with jitter."

# 6. Run parallel out-of-tree git worktree implementations over locked decisions
rika bakeoff

# 7. Inspect domain phase, round outcomes, active Swarm, worktrees, agent models/effort, and cooldowns
rika status

# 8. Open the authenticated localhost Hybrid Split Cockpit (Option C) Rika Domain web UI
rika ui

# 9. Remove bake-off worktrees, rika/* branches (preserving rika/swarm/*), and staging logs
rika clean --all

# Optional Track B Swarm workflow (instead of or after Council + Lock)
rika swarm start "Build the feature cleanly across modules and tests"
rika swarm status
rika swarm promote
rika swarm clean
```

## CLI Reference

| Command & Flags | Purpose |
| :--- | :--- |
| `rika init` | Initialize `.rika/` blackboard, `config.toml`, `BRIEF.md`, `DECISIONS.md`, `.gitignore`, and SQLite state. |
| `rika doctor [--smoke] [--smoke-timeout SEC] [--reset-health]` | Verify `git` and configured agent CLI binaries without mutating domain state (unless `--reset-health` is passed to reset passing `ERROR`/stale `agent_health` rows to `READY` while preserving active `429` cooldowns); `--smoke` runs a minimal read-only prompt check (`--smoke-timeout` overrides `room.smoke_timeout_sec`). |
| `rika status [--clear-cooldown <agent\|all>]` | Display domain phase, latest round, active Swarm summary, active worktrees, and agent health/model/effort/turns/cooldowns; `--clear-cooldown` resets cooldown/error state. |
| `rika council [task] [--allow-partial]` | Run Round 1 Blind Council across enabled agents in read-only mode; `[task]` seeds `.rika/BRIEF.md` prior to Round 1; `--allow-partial` completes below quorum. |
| `rika critique [--fresh] [--allow-partial]` | Run a Blind Critique round over compiled peer deltas; `--fresh` archives active sessions for a cold start; `--allow-partial` completes below quorum. |
| `rika retry [--force]` | Retry incomplete agents in the latest `PARTIAL_OK` or `QUORUM_NOT_MET` round; `--force` bypasses active cooldowns. |
| `rika lock [--title TEXT] [--body TEXT] [--supersedes ID] [--edit]` | Lock a canonical decision into SQLite `decisions`, regenerate `.rika/DECISIONS.md`, and archive active sessions; `--edit` opens `$VISUAL` or `$EDITOR` (falling back to `notepad`/`vi`). |
| `rika bakeoff [spec] [--allow-dirty]` | Run parallel out-of-tree `git worktree` bake-off across enabled agents; `[spec]` appends an implementation addendum; `--allow-dirty` snapshots `HEAD` with uncommitted changes. |
| `rika clean [--all]` | Remove bake-off worktrees, non-swarm `rika/*` branches, and expired (`>24h`) staging logs; `--all` prunes non-swarm logs/scratch regardless of age (preserving `rika/swarm/*` and active swarm logs). |
| `rika swarm config [--orchestrator AGENT] [--verifier AGENT] [--max-workers N] [--max-concurrent-per-cli N] [--test-parallel\|--no-test-parallel] [--json]` | Read (when no flags are passed) or update `[swarm]` settings (`orchestrator_agent`, `verifier_agent`, `max_total_workers` `1..6`, `max_concurrent_per_cli` `1..4`) and `[bakeoff].test_parallel` atomically when no Swarm is `RUNNING`/`PAUSING`. |
| `rika swarm start [goal] [--from-brief] [--orchestrator AGENT] [--verifier AGENT] [--max-workers N] [--review-plan] [--allow-dirty]` | Start an autonomous multi-CLI Swarm run on `rika/swarm/<run_id>/integration` (`--max-workers` `1..6`; `--review-plan` pauses after Cycle 0 planning for DAG review). |
| `rika swarm status [--json]` | Inspect the latest Swarm run, tasks, per-attempt trails with `error_detail` diagnostics, controls, and `.rika/SWARM_BOARD.md` (read-only). |
| `rika swarm pause [--immediate]` | Gracefully drain active tasks (`PAUSING` -> `PAUSED`) or immediately cancel/reap and release the lease (`--immediate`). |
| `rika swarm resume` / `rika swarm cancel` | Requeue `INTERRUPTED` tasks and resume a `PAUSED`/`INTERRUPTED` swarm, or cancel while preserving merged commits. |
| `rika swarm inject --title TEXT [--description TEXT] [--task-key KEY] [--allowed-paths PATH ...] [--depends-on KEY ...] [--acceptance TEXT ...] [--preferred-agent AGENT] [--priority 100]` | Inject a new Kahn-DAG task into an active or paused Swarm run. |
| `rika swarm override <task_id> --to <QUEUED\|INVALID\|CANCELLED\|UNFINISHED\|FINISHED> [--reason TEXT] [--approve-external]` | Manually override a non-active, non-`FINISHED` Swarm task's status (`FINISHED` requires `--approve-external`). |
| `rika swarm promote [--branch NAME] [--merge] [--allow-partial]` | Run pre-promote `bootstrap_cmd` + Tier 1 checks inside `integration` worktree and merge `rika/swarm/<run_id>/integration` into the target branch (`--ff-only` by default). |
| `rika swarm clean` | Remove Swarm worktrees, `rika/swarm/*` branches, and `swarm_*` staging logs/directories once no run is `RUNNING` or `PAUSING`. |
| `rika memory list [--kind convention\|invariant] [--json]` | Inspect scoped empirical domain memory entries and `[memory].enabled` status (read-only). |
| `rika memory clear [memory_id]` | Remove one or all empirical domain memory entries in SQLite and sync `.rika/MEMORY.md`. |
| `rika ui [--port PORT]` | Serve the authenticated localhost **Option C Hybrid Split Cockpit** (`127.0.0.1`, 6 workspace tabs: `Artifacts \| Bake-Off \| Swarm \| Decisions \| History \| Brief`, Fixed Slot Bay worker cards + single-owner `VERIFIER & BRANCH`, role-locked Chibi Mecha Workshop Bots with human-readable activity captions, Swarm config controls, zero-token `Check Health` / `Re-probe` buttons, Attention task rail, SSE delta coalescing, `data-swarm-action` controls, model discovery, and per-agent `enabled`/`model`/`effort` overrides). |
| `rika mcp [--repo PATH] [--print-config]` | Run the read-only stdio JSON-RPC 2.0 MCP server (`rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, `rika_get_worktree_diff`), or print `mcpServers.rika` config JSON and exit. |
| `rika skill [--install project\|global] [--target agents\|gemini\|claude] [--output PATH] [--force]` | Print the bundled `SKILL.md` guide to stdout, install it to project or global agent skill directories, or write it to `--output` (`--force` overwrites existing files). |

## IDE Interop (`rika mcp` & `SKILL.md`)

Rika exposes an IDE-agnostic read-only MCP server (`rika mcp`) and a bundled agent skill (`rika skill`) so external IDE agents can inspect Rika domain state safely without reading raw `.rika/` files directly:

- **Read-Only Stdio MCP (`rika mcp`):**
  - Generate client configuration with `rika mcp --print-config` (global multi-repo mode where tools accept an optional absolute `repo_path`) or `rika mcp --repo <path> --print-config` (pinned to a single repository).
  - Exposes 5 strictly read-only tools (`readOnlyHint: true`, no resources or mutating tools): `rika_status`, `rika_hot_context`, `rika_get_delta`, `rika_get_artifact`, and `rika_get_worktree_diff`.
  - Reads `.rika/state.sqlite` in `?mode=ro` (`query_only=ON`), applies `redact_secrets()`, enforces symlink/containment checks, caps stdio JSON-RPC lines at `1 MiB`, and routes diagnostics to `stderr`.
  - When `RIKA_NESTED=1` is set (automatically injected into Rika child turns), `rika mcp` completes an empty-tool (`tools: []`) handshake and blocks `tools/call` so globally registered MCP configs start safely without leaking nested tools.
- **Bundled Skill (`rika skill`):**
  - Print the bundled guide to stdout (`rika skill`), install per-project or globally, or export to a custom path (`--output PATH [--force]`):
    - Project: `rika skill --install project --target agents|gemini|claude` (writes `.agents/skills/rika/SKILL.md`, `.gemini/skills/rika/SKILL.md`, or `.claude/skills/rika/SKILL.md`).
    - Global: `rika skill --install global --target agents|gemini|claude` (writes `~/.agents/skills/rika/SKILL.md`, `~/.gemini/config/skills/rika/SKILL.md`, or `~/.claude/skills/rika/SKILL.md`).

## Architecture & Blackboard Layout

```text
.rika/
├── config.toml                   # Domain ([room]), budget, bakeoff, [swarm], UI, and agent profile settings
├── state.sqlite                  # Canonical SQLite WAL runtime state, health, rounds, decisions, swarm_*, PIDs
├── BRIEF.md                      # Task spec + constraints (immutable once Round 1 starts)
├── DECISIONS.md                  # Deterministic read-only projection of SQLite decisions
├── MANIFEST.md                   # Auto-generated active-phase index
├── MEMORY.md                     # Bounded read-only projection of SQLite domain_memories (created on first memory)
├── SWARM_BOARD.md                # Bounded read-only projection of active Swarm run, tasks & badges
├── archive/                      # Rolled-over decision bodies when DECISIONS.md hits cap
├── deltas/                       # Compiled cross-agent briefs (r1_delta.md, r2_delta.md, ...)
└── artifacts/                    # Cold full-proposal & redacted diff storage (atomically written by Rika only)
```

- **Canonical Decisions & SQLite WAL:** `state.sqlite` opens with `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, `foreign_keys=ON`, and `BEGIN IMMEDIATE` write transactions guarded by an advisory `leases` table. `decisions` is the sole canonical append-only store; `.rika/DECISIONS.md` is regenerated deterministically on every `rika lock` (rolling overflow entries into `.rika/archive/decisions_archive.md`). Swarm and domain memory state live in 5 purely additive tables (`swarm_runs`, `swarm_tasks`, `swarm_task_attempts`, `swarm_controls`, `domain_memories`) without breaking `rooms.phase` invariants, with `swarm_task_attempts.error_detail` preserving per-attempt redacted failure diagnostics across `SWARM_BOARD.md`, `rika swarm status`, and `rika ui`.
- **Zero-LLM `RIKA:BRIEF` Delta Compiler:** Each discussion prompt requests a leading fenced ```` ```rika-brief ... ``` ```` JSON block (`position`, `key_choices`, `risks_or_conflicts`, `files_referenced`). If missing or invalid, Rika deterministically extracts the leading Markdown heading/bullets/sentences tagged `[UNVALIDATED FALLBACK]` with zero extra LLM calls and wraps each peer payload in `<rika_peer_data agent="..." nonce="...">` tags.
- **Hot vs. Cold Context & Session Continuity:** Fresh prompts inject static-to-dynamic hot sections (`BRIEF.md`, `DECISIONS.md`, `MANIFEST.md`, and current `delta`) within deterministic character budgets while keeping full proposals cold in `.rika/artifacts/`. Stateless delta replay is the guaranteed baseline; native session resume activates only when the prior turn succeeded (`OK`), elapsed time is within `session_cache_ttl_sec`, `cwd`, `decisions_rev`, `model`, and `effort` match, and `turn_count < max_session_turns`, delivering only unread `round_deltas` above `last_seen_seq`.
- **Two-Tier Swarm Verification, DAG Handoffs & OOS Escalation:** Swarm worker edits run inside out-of-tree worktrees (`<worktree_root>/<repo_hash>/swarm_<run_id>/t<task_id>_a<attempt_no>`) off `rika/swarm/<run_id>/integration`. Before any check runs, Rika runs security scans first, validates `allowed_paths` (`casefold()` directory-prefix match), rejects `.rika/`/`.git`/symlinks (`120000`)/gitlinks (`160000`), commits the clean diff onto `rika/swarm/<run_id>/t<task_id>_a<attempt_no>`, and writes redacted `.rika/artifacts/swarm_<run_id>_t<task_id>_a<attempt_no>.diff`. It then trial-rebases onto `integration` + runs Tier 1 `[bakeoff].lint_cmd` / `test_cmd` (or marks `NONE_CONFIGURED`), parses pre-truncation failures for Out-of-Scope (`[OUT_OF_SCOPE_TEST_HINT]` / `[SCOPE_ESCALATION]`) test coupling before Tier 2 cross-CLI `READ_ONLY` verification (`CROSS_CLI` vs `SELF_VERIFIED`), compiles bounded upstream `handoff_md` summaries (`<= 1,200` chars per upstream, `<= 3,000` total) for downstream `depends_on` tasks, and executes `--ff-only` merge onto `integration`.
- **Verification-Gated Empirical Domain Memory (`domain_memories` + `.rika/MEMORY.md`):** On Tier-1-`PASSED` Swarm merges (`final_tier1_status == "PASSED"`, never `NONE_CONFIGURED`), Rika deterministically harvests module-resolution setups (Channel A `convention`) and coupled source <-> test invariants (Channel B `invariant`) into `domain_memories` (capped at `40` active rows per room, `16` reserved `convention` slots) and atomically mirrors `.rika/MEMORY.md`, injecting path-scoped nonced `<rika_untrusted_data role="repo_memory">` blocks into Swarm, fresh discussion rounds, and Bake-Off without altering resumed Critique KV caches.
- **Out-of-Tree Staging & Worktree Roots:** Both in-flight staging/stream logs and bake-off/swarm worktrees live out-of-tree under `%LOCALAPPDATA%/rika/` (Windows) or `$XDG_CACHE_HOME/rika/` / `~/.cache/rika/` (POSIX), keyed by a 16-character SHA-256 `<repo_hash>`.

## Security & Isolation Model

- **Worktree Collision Boundary:** `git worktree` prevents concurrent working-tree file collisions during `rika bakeoff` and `rika swarm`; it is **not** an OS security sandbox (agents share UID, environment variables, and `.git` common storage). Rika pairs each out-of-tree worktree with vendor sandbox flags (`--sandbox` / `-s workspace-write` / `--permission-mode acceptEdits`), injects `RIKA_AGENT_SLOT` and `RIKA_PORT_OFFSET`, runs `bootstrap_cmd` pre-turn in bake-offs and Swarm workers (plus pre-promote in Swarm), captures diffs via temporary `GIT_INDEX_FILE` / pre-test commits, and executes `lint_cmd` -> `test_cmd`.
- **`READ_ONLY` Cleanliness Guard & Staging Barrier:** During `council`, `critique`, `retry`, and Swarm `Orchestrator` / `Tier 2 Verifier` turns, Rika captures pre- and post-turn SHA-256 digests (and git status) so unauthorized workspace mutations abort and fail cleanly.
- **Secret Redaction & Untrusted Framing:** Deterministic regex redaction (and line-buffered `StreamingSecretRedactor` for `delta=True` streaming chunks) masks PEM private keys, `Authorization` / `Bearer` headers, `.env` secret assignments, and common token prefixes (`sk-`, `gh*_`, `github_pat_`, `AKIA`) before writing artifacts, deltas, diffs, `SWARM_BOARD.md`, events, or stream logs. Swarm prompts sanitize metadata with `sanitize_untrusted_text()` and wrap diffs, Tier 1 logs, feedback, `repo_memory`, and `task_handoff` in nonced `<rika_untrusted_data role="..." nonce="...">` XML tags.
- **Subprocess & Process-Tree Cleanup:** Prompts always pass over `stdin` (never `argv`), subprocesses run without `shell=True`, `RIKA_NESTED=1` enforces flat single-level execution, Windows processes attach to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, with `taskkill /T /F` fallback), POSIX processes use `start_new_session=True` + `os.killpg`, and `active_processes` records `process_create_time` (plus optional `task_id` / `role`) for safe orphan reaping on startup.
- **Local Web UI Defenses (`rika ui`):** Rejects non-loopback `ui.host` values, validates `Host == 127.0.0.1:<port>` on every route against DNS rebinding, issues a single-use `launch_token` exchanged at `/auth` for an `HttpOnly; SameSite=Strict` session cookie (plus `Authorization: Bearer` support), enforces `Origin` + `Sec-Fetch-Site: same-origin` CSRF checks on all `POST`/`PUT`/`PATCH`/`DELETE` mutations and `GET /api/stream` CSWSH checks (`Sec-Fetch-Site: same-origin`, plus matching `Origin` if present), sets strict `Content-Security-Policy` + `X-Content-Type-Options: nosniff` + `Referrer-Policy: no-referrer`, restricts `/api/artifacts/{round}/{agent}`, worktree diff, and `/api/swarm/tasks/{task_id}/diff` endpoints to registered SQLite records within `realpath` bounds, and renders all untrusted content via `textContent`.

## Configuration & Development

`rika init` generates `.rika/config.toml` with defaults:

- `[room]`: `min_quorum = 2`, `round_timeout_sec = 300`, `straggler_grace_sec = 45`, `default_cooldown_sec = 300`, `session_cache_ttl_sec = 270`, `max_session_turns = 6`, `smoke_timeout_sec = 90`
- `[budgets]`: `brief_max_chars = 2000`, `decisions_max_chars = 4000`, `manifest_max_chars = 1200`, `delta_per_agent_max_chars = 1200`, `swarm_board_max_chars = 6000`, `swarm_diff_max_chars = 16000`, `swarm_tier1_max_chars = 2000`, `swarm_feedback_max_chars = 1500`, `memory_max_chars = 3500`, `handoff_total_max_chars = 3000`
- `[memory]`: `enabled = true`
- `[bakeoff]`: `worktree_root = ""`, `bootstrap_cmd = []`, `lint_cmd = []`, `test_cmd = []`, `test_parallel = false`, `command_timeout_sec = 300`
- `[swarm]`: `orchestrator_agent = "agy"`, `verifier_agent = "codex"`, `orchestrator_failover = true`, `max_concurrent_per_cli = 1`, `max_total_workers = 3`, `max_total_tasks = 24`, `max_retries_per_task = 2`, `max_rate_limit_retries_per_task = 6`, `max_cooldown_wait_sec = 120`, `max_cycles = 12`, `max_total_llm_turns = 60`, `max_wall_time_sec = 3600`, `no_progress_cycle_limit = 2`, `task_timeout_sec = 300`, `verify_timeout_sec = 180`
- `[ui]`: `host = "127.0.0.1"`, `port = 0`
- `[agents.<name>]`: `agy`, `codex`, `claude` profiles (`adapter`, `enabled`, `binary`, `model`, `effort`)

**Development commands:**

```powershell
# Run full test suite with warnings treated as errors
uv run pytest -v -W error

# Verify lockfile and build wheel
uv lock --check
uv build --wheel
```

**Further reading:**
- [Architecture Specification](docs/designs/RIKA_ARCHITECTURE_SPEC.md)
- [Verified Adapter Notes](docs/designs/ADAPTER_NOTES.md)
- [MIT License](LICENSE)
