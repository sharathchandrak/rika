# Rika

**Rika** is a deterministic multi-agent orchestration CLI and authenticated localhost **Rika Domain** (`127.0.0.1`) for coordinating frontier coding CLIs (`agy`, `codex`, `claude`) without copy-pasting transcripts, burning quotas on repeated context, or causing concurrent file collisions.

## Overview & v1 Scope

Rika acts as an external, persistent storage and orchestration layer over `.rika/` and SQLite WAL state while invoking **unmodified official vendor CLI binaries** (`agy`, `codex`, `claude`) via safe subprocess argument arrays.

**In scope (v1):**
- Headless CLI control plane (`rika`) in Python 3.14+ managed by `uv`.
- `.rika/` blackboard projection + SQLite WAL state (`state.sqlite`).
- Deterministic zero-LLM `RIKA:BRIEF` parser and delta compiler.
- Blind Council (`rika council`, `rika critique`, `rika retry`, `rika lock`) in strict read-only mode.
- Parallel out-of-tree `git worktree` implementation bake-offs (`rika bakeoff`, `rika clean`).
- Graceful rate-limit cooldowns, quorum handling, and an authenticated localhost web UI (`rika ui`) built with Starlette/Uvicorn, SSE, and vanilla HTML/CSS/JS.
- Read-only stdio MCP server (`rika mcp`) and bundled `SKILL.md` installer (`rika skill`) for external IDE agents.

**Explicit v1 non-goals:**
- No local LLMs / Ollama, no 4th-LLM autonomous moderators, and no 1-shot LLM self-repair turns on `RIKA:BRIEF`.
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

# 7. Inspect domain phase, round outcomes, worktrees, agent models/effort, and cooldowns
rika status

# 8. Open the authenticated localhost 3-column Rika Domain web UI
rika ui

# 9. Remove bake-off worktrees, rika/* branches, and staging logs
rika clean --all
```

## CLI Reference

| Command & Flags | Purpose |
| :--- | :--- |
| `rika init` | Initialize `.rika/` blackboard, `config.toml`, `BRIEF.md`, `DECISIONS.md`, `.gitignore`, and SQLite state. |
| `rika doctor [--smoke] [--smoke-timeout SEC]` | Verify `git` and configured agent CLI binaries without mutating domain state; `--smoke` runs a minimal read-only prompt check (`--smoke-timeout` overrides `room.smoke_timeout_sec`). |
| `rika status [--clear-cooldown <agent\|all>]` | Display domain phase, latest round, active worktrees, and agent health/model/effort/turns/cooldowns; `--clear-cooldown` resets cooldown/error state. |
| `rika council [task] [--allow-partial]` | Run Round 1 Blind Council across enabled agents in read-only mode; `[task]` seeds `.rika/BRIEF.md` prior to Round 1; `--allow-partial` completes below quorum. |
| `rika critique [--fresh] [--allow-partial]` | Run a Blind Critique round over compiled peer deltas; `--fresh` archives active sessions for a cold start; `--allow-partial` completes below quorum. |
| `rika retry [--force]` | Retry incomplete agents in the latest `PARTIAL_OK` or `QUORUM_NOT_MET` round; `--force` bypasses active cooldowns. |
| `rika lock [--title TEXT] [--body TEXT] [--supersedes ID] [--edit]` | Lock a canonical decision into SQLite `decisions`, regenerate `.rika/DECISIONS.md`, and archive active sessions; `--edit` opens `$VISUAL` or `$EDITOR` (falling back to `notepad`/`vi`). |
| `rika bakeoff [spec] [--allow-dirty]` | Run parallel out-of-tree `git worktree` bake-off across enabled agents; `[spec]` appends an implementation addendum; `--allow-dirty` snapshots `HEAD` with uncommitted changes. |
| `rika clean [--all]` | Remove bake-off worktrees, `rika/*` branches, and expired (`>24h`) staging logs; `--all` prunes all staging stream logs and scratch directories regardless of age. |
| `rika ui [--port PORT]` | Serve the authenticated localhost Rika Domain web UI on `127.0.0.1` (`--port 0` binds an ephemeral port), print the one-time login URL, and expose phase-aware actions, model discovery, and per-agent `enabled`/`model`/`effort` controls. |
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
├── config.toml                   # Domain ([room]), budget, bakeoff, UI, and agent profile settings
├── state.sqlite                  # Canonical SQLite WAL runtime state, health, rounds, decisions, PIDs
├── BRIEF.md                      # Task spec + constraints (immutable once Round 1 starts)
├── DECISIONS.md                  # Deterministic read-only projection of SQLite decisions
├── MANIFEST.md                   # Auto-generated active-phase index
├── archive/                      # Rolled-over decision bodies when DECISIONS.md hits cap
├── deltas/                       # Compiled cross-agent briefs (r1_delta.md, r2_delta.md, ...)
└── artifacts/                    # Cold full-proposal storage (atomically written by Rika only)
```

- **Canonical Decisions & SQLite WAL:** `state.sqlite` opens with `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, `foreign_keys=ON`, and `BEGIN IMMEDIATE` write transactions guarded by an advisory `leases` table. `decisions` is the sole canonical append-only store; `.rika/DECISIONS.md` is regenerated deterministically on every `rika lock` (rolling overflow entries into `.rika/archive/decisions_archive.md`).
- **Zero-LLM `RIKA:BRIEF` Delta Compiler:** Each discussion prompt requests a leading fenced ```` ```rika-brief ... ``` ```` JSON block (`position`, `key_choices`, `risks_or_conflicts`, `files_referenced`). If missing or invalid, Rika deterministically extracts the leading Markdown heading/bullets/sentences tagged `[UNVALIDATED FALLBACK]` with zero extra LLM calls and wraps each peer payload in `<rika_peer_data agent="..." nonce="...">` tags.
- **Hot vs. Cold Context & Session Continuity:** Fresh prompts inject static-to-dynamic hot sections (`BRIEF.md`, `DECISIONS.md`, `MANIFEST.md`, and current `delta`) within deterministic character budgets while keeping full proposals cold in `.rika/artifacts/`. Stateless delta replay is the guaranteed baseline; native session resume activates only when the prior turn succeeded (`OK`), elapsed time is within `session_cache_ttl_sec`, `cwd`, `decisions_rev`, `model`, and `effort` match, and `turn_count < max_session_turns`, delivering only unread `round_deltas` above `last_seen_seq`.
- **Out-of-Tree Staging & Worktree Roots:** Both in-flight staging/stream logs and bake-off worktrees live out-of-tree under `%LOCALAPPDATA%/rika/` (Windows) or `$XDG_CACHE_HOME/rika/` / `~/.cache/rika/` (POSIX), keyed by a 16-character SHA-256 `<repo_hash>`.

## Security & Isolation Model

- **Worktree Collision Boundary:** `git worktree` prevents concurrent working-tree file collisions during `rika bakeoff`; it is **not** an OS security sandbox (agents share UID, environment variables, and `.git` common storage). Rika pairs each out-of-tree worktree with vendor sandbox flags (`--sandbox` / `-s workspace-write` / `--permission-mode acceptEdits`), injects `RIKA_AGENT_SLOT` and `RIKA_PORT_OFFSET`, runs `bootstrap_cmd` pre-turn, captures diffs via a temporary `GIT_INDEX_FILE` (`git add -N` against `base_commit`), and executes `lint_cmd` -> `test_cmd`.
- **`READ_ONLY` Cleanliness Guard & Staging Barrier:** During `council`, `critique`, and `retry`, Rika captures pre- and post-round SHA-256 digests of `.rika/` and workspace files (including dirty/untracked files). Agents write only to out-of-tree staging or stdout JSON; any unauthorized workspace mutation marks the round `FAILED` and blocks artifact publication.
- **Secret Redaction:** Deterministic regex redaction masks PEM private keys, `Authorization` / `Bearer` headers, `.env` secret assignments, and common token prefixes (`sk-`, `gh*_`, `github_pat_`, `AKIA`) before writing artifacts, deltas, diffs, events, or stream logs.
- **Subprocess & Process-Tree Cleanup:** Prompts always pass over `stdin` (never `argv`), subprocesses run without `shell=True`, Windows processes attach to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, with `taskkill /T /F` fallback), POSIX processes use `start_new_session=True` + `os.killpg`, and `active_processes` records `process_create_time` for safe orphan reaping on startup.
- **Local Web UI Defenses (`rika ui`):** Rejects non-loopback `ui.host` values, validates `Host == 127.0.0.1:<port>` on every route against DNS rebinding, issues a single-use `launch_token` exchanged at `/auth` for an `HttpOnly; SameSite=Strict` session cookie (plus `Authorization: Bearer` support), enforces `Origin` + `Sec-Fetch-Site: same-origin` CSRF/CSWSH checks, sets strict `Content-Security-Policy` + `X-Content-Type-Options: nosniff` + `Referrer-Policy: no-referrer`, restricts `/api/artifacts/{round}/{agent}` and diff endpoints to registered round/agent/worktree records within `realpath` bounds, and renders all untrusted content via `textContent`.

## Configuration & Development

`rika init` generates `.rika/config.toml` with defaults:

- `[room]`: `min_quorum = 2`, `round_timeout_sec = 300`, `straggler_grace_sec = 45`, `default_cooldown_sec = 300`, `session_cache_ttl_sec = 270`, `max_session_turns = 6`, `smoke_timeout_sec = 90`
- `[budgets]`: `brief_max_chars = 2000`, `decisions_max_chars = 4000`, `manifest_max_chars = 1200`, `delta_per_agent_max_chars = 1200`
- `[bakeoff]`: `worktree_root = ""`, `bootstrap_cmd = []`, `lint_cmd = []`, `test_cmd = []`, `test_parallel = false`, `command_timeout_sec = 300`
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
