# Rika — Multi-Agent Orchestration Room (v1 Specification — Rev 1.1)

> **Metaphor:** Named after Rika (Jujutsu Kaisen) — an external, persistent storage layer that holds project memory, locked decisions, and execution state while invoking unmodified frontier CLI agents on demand without exhausting their context windows or subscription quotas.

---

## 1. Problem Statement, Goals & Non-Goals

Developers using multiple frontier coding CLIs (`agy`, `codex`, `claude`) lack a local, deterministic way to run independent design reviews and parallel implementation bake-offs without copy-pasting transcripts, burning rolling quotas on repeated context, or causing concurrent file collisions.

### Goals (v1)
1. **Deterministic Multi-Agent Control Plane:** Coordinate `N` configured CLI agent profiles (defaulting to `agy`, `codex`, `claude`) through structured protocols using pure deterministic code.
2. **Token & Quota Discipline:** Minimize cloud token re-reads via compact deterministic deltas, cold on-disk artifacts, and optional adaptive native session resume.
3. **Strict Execution Isolation:** Separate strictly read-only discussion rounds (orchestrator-owned writes, out-of-tree round staging) from isolated per-agent `git worktree` build bake-offs.
4. **CLI-First Core + Thin Local Web Room:** Deliver all core logic in a headless CLI package (`rika`), paired with an authenticated `127.0.0.1` 3-column SSE discussion room (`rika ui`).

### Non-Goals & Out of Scope (v1)
- **No 4th-LLM moderator, no local LLMs (Ollama), and no LLM self-repair turns:** Zero extra LLM calls are spent orchestrating or reformatting `RIKA:BRIEF` blocks.
- **No OAuth/token extraction or raw API proxying:** Invoke only unmodified official vendor CLI binaries via subprocess argument arrays.
- **No multi-room `.rika/` workspaces:** v1 enforces one room (`id = 'default'`) per repository `.rika/` directory.
- **No Electron/Tauri wrappers or Node/Vite build pipelines:** `rika ui` uses vanilla HTML/CSS/JS served by Python.
- **Deferred to Future Phases (v1.x):** Adversarial Relay mode (`Builder -> Reviewer -> Verifier`), and interop bridges (`SKILL.md` for IDE agents, read-only `rika mcp` server).

---

## 2. Runtime Stack & Non-Negotiable Guardrails

- **Stack:** Python 3.14+ managed by `uv`, standard-library `sqlite3` (3.50+), prebuilt binary wheels only (`--only-binary :all:` verified on Python 3.14.3). Layer 2 (`rika ui`) uses Starlette/Uvicorn + Server-Sent Events (SSE) + vanilla static HTML/CSS/JS.
- **Target Platforms:** Windows 11 (PowerShell/CreateProcess) and POSIX (Linux/macOS).

**Engineering Guardrails:**
1. **No Naive Group Chat:** Agents never converse in unstructured loops; all cross-agent visibility happens via compiled round deltas at explicit barriers.
2. **Zero-Hallucination CLI Integration:** Every adapter flag and output parser is verified against live `--help` output and recorded in [ADAPTER_NOTES.md](ADAPTER_NOTES.md) before production adapter code is wired.
3. **Graceful Degradation:** Rate limits, timeouts, or errors from one CLI never deadlock the room; remaining healthy agents proceed when quorum is met.
4. **Prompt & Process Safety:** Prompts travel via `stdin` (never `argv`), subprocesses run in isolated process trees (Win32 Job Objects / POSIX process groups), and peer inputs are framed as untrusted data.

---

## 3. Layered Architecture & Security Model

### Layer 1: Headless Core & CLI (`rika`)
All state, subprocess management, delta compilation, and git worktree orchestration live in one UI-independent Python package:
- `.rika/` blackboard projection & SQLite WAL state engine
- Out-of-tree run staging barrier & NDJSON stream logs
- Deterministic `RIKA:BRIEF` parser & delta compiler
- Subprocess process-tree runner & CLI adapters (`agy`, `codex`, `claude`)
- Out-of-tree `git worktree` bake-off manager

### Layer 2: Thin Local Discussion Room (`rika ui`)
An optional local HTTP + SSE viewer and phase controller exposing Layer 1 state over `127.0.0.1`:
- **Network, Host & Auth Security:**
  - Startup **rejects any non-loopback `ui.host`** override; binds strictly to `127.0.0.1` on an ephemeral or configured port.
  - Generates a cryptographically random single-use `launch_token`. `GET /auth?token=<launch_token>` (exempt from session-cookie auth, still enforcing `Host`) validates the token in constant time, marks it consumed, sets an `HttpOnly; SameSite=Strict` session cookie, and redirects to `/` with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`.
  - **Every HTTP route** (`/auth`, `GET` static files, `GET /api/*`, `GET /api/stream`, and `POST` mutations) enforces `Host == 127.0.0.1:<bound_port>` (anti-DNS-rebinding). All routes except `/auth` require a valid session cookie or `Authorization: Bearer` token. Cookie-authenticated `POST` mutations require `Origin == http://127.0.0.1:<bound_port>` and `Sec-Fetch-Site: same-origin` (rejecting missing `Origin`); `GET /api/stream` SSE requires `Sec-Fetch-Site: same-origin` (and matching `Origin` if present). Non-browser `Authorization: Bearer` clients are exempt from browser `Origin`/`Sec-Fetch-Site` checks.
- **XSS-to-RCE & Path-Traversal Defenses:**
  - Strict response headers on all routes: `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'` and `X-Content-Type-Options: nosniff`. All artifact, diff, and stream APIs return explicit `application/json` or `text/plain; charset=utf-8`.
  - The frontend renders all untrusted agent artifacts, decisions, and `git diff` output exclusively via `textContent` / DOM text nodes (raw `innerHTML` is forbidden on dynamic content).
  - Static file serving and artifact/diff API endpoints accept only registered round/agent keys or `worktrees.id` and enforce `realpath` + `Path.is_relative_to` bounds within the static dir, `.rika/artifacts/`, or the registered worktree root.
- **Live Streaming & Control:** Layer 1 `run_turn()` accepts an optional `on_event(StreamEvent)` callback and appends redacted NDJSON progress events to an out-of-tree stream log (`<staging_root>/streams/<mode>_r<N>_a<attempt>_<agent>.ndjson`, or `bakeoff_<run_id>_<agent>.ndjson` during bake-offs). `rika ui` tails active stream logs to push SSE updates and acquires the same SQLite room lease when locking decisions or triggering commands.

---

## 4. Token-Minimization, Staging Barrier & Output Contract

### 4.1 Read-Only Ownership, Cleanliness Guard & Atomic Staging Barrier
In `READ_ONLY` discussion rounds (`council`, `critique`, `retry`), **agents never write to `.rika/` or the repository**.
1. Rika derives `<repo_hash>` as `sha256(os.path.normcase(os.path.realpath(repo_root)))[:16]` and stages in-flight outputs and stream logs out-of-tree under `%LOCALAPPDATA%/rika/runs/<repo_hash>/` (Windows) or `~/.cache/rika/runs/<repo_hash>/` (POSIX).
2. Before starting a `READ_ONLY` round, Rika snapshots `.rika/` file SHA-256 hashes and—if inside a git repo—`git status --porcelain -uall` plus SHA-256 hashes of all existing dirty/untracked non-ignored files (or a non-git workspace file hash walk).
3. Rika runs each CLI in verified read-only mode (`READ_ONLY`) and captures structured stdout (`json`/`stream-json`) or outer harness `-o <staging_file>` into `<staging_root>/r<N>_a<attempt>_<agent>.raw`. Concurrent Round `N` peers cannot read each other's in-flight files, guaranteeing strict blind independence.
4. After all Round `N` agents exit/timeout/grace-expire, Rika re-checks working-tree (including dirty-file content hashes) and `.rika/` cleanliness (and any temporary retry workspace); if any unauthorized repository mutation occurred during a `READ_ONLY` round, Rika marks the round `FAILED` and refuses to publish tainted artifacts.
5. Otherwise, when quorum is met, Rika redacts secrets, compiles `r<N>_delta.md`, and **atomically publishes** (`temp file + fsync + os.replace`) `.rika/artifacts/r<N>_<agent>.md` and `.rika/deltas/r<N>_delta.md`.

### 4.2 Hot State vs. Cold Artifacts (Deterministic Character Budgets)
Budgets are enforced deterministically in **Unicode characters** (`len(str)`, with approximate token counts in parentheses):
- **Hot State (auto-injected into fresh sessions):**
  - `System Protocol` + untrusted-data framing (~1,200 chars / ~300 tokens)
  - `BRIEF.md` (hard cap `2,000` chars / ~500 tokens; `rika init` / `council` rejects input exceeding cap with an actionable error)
  - `DECISIONS.md` (hard cap `4,000` chars / ~1,000 tokens; single decisions whose formatted title+body exceed `decisions_max_chars` are rejected by `rika lock`. When adding a valid decision would exceed cap, older superseded entries—and if still over budget, oldest active decision bodies—roll into `.rika/archive/decisions_archive.md`, leaving a compact `D-<id>: <title> [archived]` index line)
  - `MANIFEST.md` (active-phase index only, 1 line per artifact/worktree, hard cap `1,200` chars / ~300 tokens; truncates oldest non-current round lines first if exceeded)
  - `Current Delta` (`r<N-1>_delta.md` on Round `N` critique, or unread `round_deltas` with `seq > last_seen_seq` deduplicated to the latest `attempt_no` per `round_no`; payload capped at `1,200` chars per agent)
- **Cold Artifacts (on disk only, 0 auto-injected chars):** Full agent proposals and diffs in `.rika/artifacts/`. Starting in Round 2 (`critique`), `MANIFEST.md` lists exact published cold artifact paths so peers may inspect a peer's full proposal with their native read tools only when verifying a specific claim.

### 4.3 Cache-Friendly Prompt Ordering & Adaptive Session Continuity
- **Prompt Ordering:** Fresh sessions order prompt sections strictly static-to-dynamic: `System Protocol` -> `BRIEF.md` -> `DECISIONS.md` (append-only) -> `MANIFEST.md` -> `Delta & Task`.
- **Stateless Baseline + Adaptive Resume:** Stateless delta replay is the guaranteed baseline across all adapters. When an adapter supports verified session resume (`cli_session_id`), Rika resumes only if **all** hold:
  1. Prior turn finished with `status == 'OK'` (never resume after `TIMEOUT`, `ERROR`, `RATE_LIMITED`, or straggler kill),
  2. Elapsed time since `last_turn_at` is within `session_cache_ttl_sec` (default `270`s),
  3. `cwd` has not changed (never reuse discussion sessions in a bake-off worktree),
  4. No `rika lock` / decision change (`decisions_rev` matches `rooms.decisions_rev`), and
  5. `turn_count < max_session_turns` (default `6`).
  Otherwise Rika archives the session row (`is_active = 0`, `archived_at = now`) and starts a clean session seeded with current hot state. `rika critique --fresh` forces clean sessions to eliminate Round 1 self-anchoring.
- **Watermark Semantics:** `agent_sessions.last_seen_seq` stores the highest `round_deltas.seq` already delivered to that active session, updated on every `OK` turn (both fresh and resumed). Resumed sessions inject only the latest `attempt_no` row per `round_no` among `round_deltas` rows with `seq > last_seen_seq`, preventing duplicate injection when a prior round was retried.

### 4.4 `RIKA:BRIEF` Output Contract & Zero-LLM Fallback
Rika uses one universal primary contract across all adapters (no extra LLM self-repair turns):
- Instruct each discussion prompt to begin with a fenced JSON block (` ```rika-brief ... ``` `) containing:
  - `position` (`str`, max `200` chars)
  - `key_choices` (`list[str]`, serialized bullets max `350` chars)
  - `risks_or_conflicts` (`list[str]`, serialized bullets max `350` chars)
  - `files_referenced` (`list[str]`, serialized list max `150` chars)
  followed by `## Full Proposal & Tradeoffs`.
- *(Optional adapter optimization: if [ADAPTER_NOTES.md](ADAPTER_NOTES.md) verifies a CLI supports native `--json-schema`/`--output-schema` cleanly alongside live streaming without Windows shim quoting bugs, the adapter may pass a schema file; any schema parse failure still falls straight to deterministic fallback below.)*
- **Parser & Immediate Deterministic Fallback (0 LLM Calls):**
  1. Parse the first top-level ` ```rika-brief ... ``` ` block (skipping Markdown `>` blockquotes); normalize lists/strings, strip any embedded `<rika_peer_data` / `</rika_peer_data` or HTML comment markers, and enforce per-field caps above (`1,050` chars content + `<= 150` chars headings/formatting = `<= 1,200` chars total within `delta_per_agent_max_chars`).
  2. If the block is missing, truncated, or invalid JSON, deterministically extract the first Markdown heading and leading bullet lines (or first sentences) up to `1,200` chars, truncating at clean Unicode boundaries and closing any unclosed code fences. Tag the delta entry `[UNVALIDATED FALLBACK]` and log a `SCHEMA_WARNING` event.

### 4.5 Prompt Injection & Secret Redaction
- **Untrusted Framing:** Each agent's compiled delta payload (`<= 1,200` chars) is wrapped **after** truncation inside `<rika_peer_data agent="..." nonce="<rand>"> ... </rika_peer_data>` tags (escaping any matching tag text inside the payload) so closing tags can never be severed.
- **Secret Redaction:** Deterministic regex redaction (API keys, bearer tokens, private key headers, `.env` assignments) runs before persisting any `StreamEvent`, `events.summary_md`, `worktrees.check_summary`, `git diff` output, `stderr_snippet`, artifact, or delta.

---

## 5. On-Disk Storage, Canonical Decisions & SQLite Schema

`rika init` creates `.rika/` and verifies/appends `.rika/`, `.worktrees/`, and `*.sqlite*` to `.gitignore`.

```text
.rika/
├── config.toml                   # Agent profiles, binary paths, budgets, bakeoff cmds
├── state.sqlite                  # Canonical runtime state, health, rounds, decisions, PIDs
├── BRIEF.md                      # Task spec + constraints (immutable once Round 1 starts)
├── DECISIONS.md                  # Deterministic read-only projection of SQLite decisions
├── MANIFEST.md                   # Auto-generated active-phase index
├── archive/                      # Rolled-over decision bodies when DECISIONS.md caps
├── deltas/
│   ├── r1_delta.md               # Compiled cross-agent brief
│   └── r2_delta.md               # Compiled Round 2 critique brief
└── artifacts/                    # Cold storage (written atomically by Rika only)
    ├── r1_agy.md
    ├── r1_codex.md
    └── r1_claude.md
```

### Canonical Decisions & `rika lock`
- **Single Source of Truth:** SQLite `decisions` is the sole canonical append-only store. `DECISIONS.md` is regenerated deterministically after every lock action. Superseding a ruling (`--supersedes D-1` or `1`) inserts a new row with `supersedes_id` and appends `### D-<id>: <title> (SUPERSEDES D-<old>)` at EOF of `DECISIONS.md`, preserving static prefix caching.
- **Ergonomic `rika lock`:** Supports non-interactive flags (`--title "..." --body "..." [--supersedes D-1]`) and `--edit` (opens a structured temp-file template with `title`, `supersedes_id`, `body`, validates on save, commits inside `BEGIN IMMEDIATE`, re-renders `DECISIONS.md`, increments `decisions_rev`, advances `rooms.phase`, and archives active `agent_sessions`).

### SQLite Pragmas, Concurrency & Schema
Every connection opens with:
`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;`
All timestamps are ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). Write transactions use `BEGIN IMMEDIATE`.

- `rooms (id TEXT PRIMARY KEY, name TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL, current_round INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
  - `phase`: `INIT | COUNCIL | CRITIQUE | LOCKED | BAKEOFF`
  - `status`: `IDLE | RUNNING | ERROR`
- `leases (room_id TEXT PRIMARY KEY REFERENCES rooms(id), lease_token TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_create_time REAL, command TEXT NOT NULL, acquired_at TEXT NOT NULL, heartbeat_at TEXT NOT NULL, expires_at TEXT NOT NULL)` — Atomic room mutex; long commands renew `heartbeat_at` / `expires_at` every 15s (60s TTL). Every mutating `BEGIN IMMEDIATE` SQLite write and atomic `.rika/` publish re-verifies `lease_token` matches the active row (fencing stale post-sleep processes). Stale leases with dead `owner_pid` (verified with `owner_create_time`) or expired `expires_at` are reclaimed on startup.
- `active_processes (pid INTEGER PRIMARY KEY, pgid INTEGER, process_create_time REAL, executable TEXT NOT NULL, started_at TEXT NOT NULL, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER, agent_name TEXT NOT NULL, command TEXT NOT NULL)` — Recorded before/at spawn for every adapter and `bakeoff` subprocess (`bootstrap_cmd`, `lint_cmd`, `test_cmd`). Startup reaps any row not owned by a live lease after verifying `pid != os.getpid()` and `process_create_time` (preventing PID-reuse kills).
- `agent_health (room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, status TEXT NOT NULL, cooldown_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (room_id, agent_name))`
  - `status`: `READY | RATE_LIMITED | ERROR` (`TIMEOUT` maps to `status = ERROR`, `last_error = 'TIMEOUT'`). Decoupled from `agent_sessions` so cooldowns persist across TTL resets, `rika lock`, and `bakeoff`. Resets to `READY` automatically when `cooldown_until` expires or via `rika status --clear-cooldown <agent|all>`.
- `agent_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), agent_name TEXT NOT NULL, cli_session_id TEXT, last_seen_seq INTEGER NOT NULL DEFAULT 0, turn_count INTEGER NOT NULL DEFAULT 0, decisions_rev INTEGER NOT NULL DEFAULT 0, cwd TEXT NOT NULL, last_turn_status TEXT, last_turn_at TEXT, is_active INTEGER NOT NULL DEFAULT 1, archived_at TEXT)` — Unique partial index on `(room_id, agent_name) WHERE is_active = 1`.
- `rounds (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, attempt_no INTEGER NOT NULL DEFAULT 1, mode TEXT NOT NULL, status TEXT NOT NULL, quorum_required INTEGER NOT NULL, succeeded_count INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (room_id, round_no))`
  - `mode`: `COUNCIL | CRITIQUE`
  - `status`: `RUNNING | PARTIAL_OK | COMPLETED | QUORUM_NOT_MET | FAILED`
- `round_deltas (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, attempt_no INTEGER NOT NULL DEFAULT 1, delta_path TEXT NOT NULL, content_md TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (room_id, round_no, attempt_no))` — `rika retry` increments `attempt_no` and inserts a new row with a higher `seq`; resumed sessions deduplicate to the latest `attempt_no` per `round_no`.
- `events (seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), round_no INTEGER NOT NULL, author TEXT NOT NULL, type TEXT NOT NULL, summary_md TEXT, artifact_path TEXT, exit_code INTEGER, duration_ms INTEGER, created_at TEXT NOT NULL)`
  - `round_no`: defaults to `rooms.current_round` for non-round events (`DECISION_LOCKED`, `BAKEOFF_CHECK`).
  - `author`: `<agent_name>` or `'rika'` (for system events).
  - `type`: `TURN_OK | TURN_RATE_LIMITED | TURN_TIMEOUT | TURN_ERROR | COOLDOWN_SKIPPED | SCHEMA_WARNING | ROUND_COMPILED | DECISION_LOCKED | BAKEOFF_CHECK`
- `decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), title TEXT NOT NULL, body TEXT NOT NULL, supersedes_id INTEGER REFERENCES decisions(id), locked_at TEXT NOT NULL)`
- `worktrees (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id), run_id TEXT NOT NULL, agent_name TEXT NOT NULL, branch_name TEXT NOT NULL, path TEXT NOT NULL, base_commit TEXT NOT NULL, status TEXT NOT NULL, check_exit_code INTEGER, check_summary TEXT, created_at TEXT NOT NULL, cleaned_at TEXT)`
  - `status`: `ACTIVE | PASSED | FAILED | ERROR | CLEANED`

### Phase Transition Table & Startup Crash Recovery
- **Allowed `rooms.phase` transitions:**
  - `INIT -> COUNCIL` (`rika council` upon meeting quorum; stays `INIT` on `0`-success or `QUORUM_NOT_MET`)
  - `COUNCIL -> CRITIQUE` (`rika critique`) or `COUNCIL -> LOCKED` (`rika lock`)
  - `CRITIQUE -> CRITIQUE` (multi-round critique) or `CRITIQUE -> LOCKED` (`rika lock`)
  - `LOCKED -> LOCKED` (`rika lock`), `LOCKED -> CRITIQUE` (re-open review), or `LOCKED -> BAKEOFF` (`rika bakeoff`)
  - `BAKEOFF -> LOCKED` (`rika lock [--supersedes]`) or `BAKEOFF -> BAKEOFF` (`rika bakeoff` / `rika clean`)
- **Startup Crash Recovery:** Unconditionally on startup, Rika checks `leases` for a live lease (`expires_at > now` and `owner_pid` alive with matching `owner_create_time`) and reaps any rows in `active_processes` not owned by a live lease (verifying `process_create_time` + `pid != os.getpid()`). If `rooms.status == 'RUNNING'` has no live lease, Rika marks any `RUNNING` rounds `PARTIAL_OK` (if `attempt_no > 1` and `round_deltas` contains `(room_id, round_no, 1)`) or `FAILED` (otherwise), marks interrupted `ACTIVE` worktrees `ERROR`, resets `rooms.status = 'IDLE'` (or `'ERROR'` if repo cleanliness was violated), and logs a `TURN_ERROR` event (`author = 'rika'`) before executing the new command.

---

## 6. Configuration (`.rika/config.toml`) & Binary Discovery

```toml
[room]
min_quorum = 2
round_timeout_sec = 300
straggler_grace_sec = 45
default_cooldown_sec = 300
session_cache_ttl_sec = 270
max_session_turns = 6

[budgets]
brief_max_chars = 2000
decisions_max_chars = 4000
manifest_max_chars = 1200
delta_per_agent_max_chars = 1200

[bakeoff]
worktree_root = ""                # Defaults to %LOCALAPPDATA%/rika/worktrees (Win) or ~/.cache/rika/worktrees (POSIX)
bootstrap_cmd = []                # e.g. ["uv", "sync", "--frozen"]
lint_cmd = []                     # e.g. ["uv", "run", "ruff", "check", "."]
test_cmd = []                     # e.g. ["uv", "run", "pytest"]
test_parallel = false             # Serialize checks by default to avoid port/DB collisions
command_timeout_sec = 300

[ui]
host = "127.0.0.1"                # Non-loopback values rejected at startup
port = 0                          # 0 = ephemeral OS port

[agents.agy]
adapter = "agy"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery

[agents.codex]
adapter = "codex"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery

[agents.claude]
adapter = "claude"
enabled = true
binary = ""                       # Optional explicit override; else PATH + platform discovery
```

Binary discovery resolves explicit `binary` overrides first, then `shutil.which`, then adapter-specific platform fallback paths documented in [ADAPTER_NOTES.md](ADAPTER_NOTES.md). Editing `config.toml` mid-room takes effect on the next command (clamping effective quorum to `len(enabled_agents)` with a warning if enabled agents fall below `min_quorum`).

---

## 7. Operating Modes, Failure Recovery & CLI Surface

### Failure Recovery, Quorum & Cold Critic Rules
1. **Pre-Flight Cooldown Breaker:** If `agent_health.cooldown_until > now()`, skip spawning and log `COOLDOWN_SKIPPED`.
2. **Quorum & Straggler Grace:** Once `succeeded_count >= min_quorum` (default `2`), remaining running agents receive `straggler_grace_sec` before Rika terminates their process trees, archives their `agent_sessions`, and compiles the round as `PARTIAL_OK`. If `round_timeout_sec` expires with `succeeded_count < min_quorum` (without `--allow-partial`), the round finishes as `QUORUM_NOT_MET` (`FAILED` if `0` agents succeeded or cleanliness violated).
3. **Zero-Success Rollback:** If `0` agents succeed (even with `--allow-partial`) or `< min_quorum` without `--allow-partial`, write **no** empty `r<N>_delta.md`, do **not** advance `current_round`, and exit non-zero with retry guidance.
4. **In-Place Retry (`rika retry`):** Re-runs only `ERROR`/`TIMEOUT`/`RATE_LIMITED`/`COOLDOWN_SKIPPED` agents from the latest `PARTIAL_OK` or `QUORUM_NOT_MET` round (honoring `cooldown_until` unless `--force` is passed). To preserve blind independence on `PARTIAL_OK` rounds after `r<N>_*.md` has been published, `rika retry` executes the retried agent inside a temporary read-only `HEAD` worktree (or a clean temp directory when `HEAD` is unborn) where gitignored `.rika/` does not exist, injects the full mode-appropriate prompt context (`BRIEF.md` + `DECISIONS.md`, plus `MANIFEST.md` and `r<N-1>_delta.md` on `CRITIQUE` rounds), and verifies cleanliness of both the main repo and temporary workspace. Recompiles `r<N>_delta.md` with an incremented `attempt_no`.
5. **Late-Joiner Cold Critic:** If an agent missed Round 1 and recovers for `rika critique`, Rika automatically sends an **Independent Cold Critic** prompt (fresh context seeded with `BRIEF.md`, `DECISIONS.md`, `MANIFEST.md`, and `r1_delta.md`, explicitly instructing the agent to audit peer proposals for blind spots without having drafted a Round 1 position).

### Parallel Bake-Off (`rika bakeoff`) Isolation Boundaries
- **Honest Security Boundary:** `git worktree` prevents **concurrent working-tree file collisions** only; it is **not** an OS security sandbox (agents share UID, environment variables, and `.git` common storage). Rika pairs each worktree run with the vendor CLI's workspace-write sandbox flags and places worktrees **out-of-tree** (`<worktree_root>/<repo_hash>/<run_id>/<agent>`, branch `rika/<run_id>/<agent>`, `run_id = YYYYMMDDTHHMMSSZ-<short_uuid>`).
- **Preconditions & Lifecycle:**
  1. Requires a valid `HEAD` commit (non-unborn repo) and a clean git working tree (unless `--allow-dirty` is passed, which snapshots `HEAD` only and warns).
  2. Creates worktree records with `status = 'ACTIVE'`, then runs `bootstrap_cmd` per worktree via the same Job Object / process-group runner **before** launching authoring agents. If `bootstrap_cmd` fails or times out, Rika marks `worktrees.status = 'ERROR'` and skips spawning that agent.
  3. Runs enabled non-cooled-down authoring agents concurrently with `round_timeout_sec` (marking `RATE_LIMITED`/`COOLDOWN_SKIPPED` agents `status = 'ERROR'`), instructing agents to edit workspace files only without running `git commit` against shared `.git`, and always injecting deterministic per-agent `RIKA_AGENT_SLOT` (`0..N-1`) and `RIKA_PORT_OFFSET` (`slot * 100`).
  4. Post-turn, if the authoring agent failed or timed out, verification checks are skipped (`worktrees.status = 'ERROR'`). Otherwise, Rika copies the worktree index (or runs `git read-tree <base_commit>`) into a temporary `GIT_INDEX_FILE`, runs `git add -N`, computes the redacted diff against `worktrees.base_commit` (capturing untracked files even if an agent ran `git commit`), and runs `lint_cmd` -> `test_cmd` fail-fast (each bounded by `command_timeout_sec`, serialized unless `test_parallel = true`). Sets `worktrees.status = 'PASSED'` if `check_exit_code == 0` (including when both commands are `[]`), or `'FAILED'` otherwise.
  5. `rika clean` removes `ACTIVE`/`PASSED`/`FAILED`/`ERROR` worktrees and `rika/*` branches safely and marks them `CLEANED`.

### CLI Command Surface (v1)
- `rika init` — Create `.rika/`, initialize `state.sqlite`, `config.toml`, `BRIEF.md`, `DECISIONS.md`, and update `.gitignore`.
- `rika doctor [--smoke]` — Works before or after `rika init`; verifies `git` and configured CLI binaries, paths, versions, and local auth status (0-token by default; `--smoke` runs a minimal live read-only prompt check without mutating room state).
- `rika council [task] [--allow-partial]` — Seeds `BRIEF.md` if `[task]` is given prior to Round 1 (rejects overwriting `BRIEF.md` after Round 1); runs Round 1 blind read-only proposals and compiles `r1_delta.md`.
- `rika critique [--fresh] [--allow-partial]` — Runs Round `N` peer critique over `r<N-1>_delta.md` (adaptive session resume, `--fresh`, or Cold Critic) and compiles `r<N>_delta.md`.
- `rika retry [--force]` — Retries incomplete agents in the latest round without advancing `round_no`.
- `rika lock [--title ... --body ... | --edit] [--supersedes ID]` — Commits ruling to SQLite `decisions`, re-renders `DECISIONS.md`, advances phase, and archives active `agent_sessions`.
- `rika bakeoff [spec] [--allow-dirty]` — Runs out-of-tree parallel implementations over locked `DECISIONS.md` (+ optional literal `[spec]` addendum), verifies diffs/checks, and reports results.
- `rika clean [--all]` — Prunes bake-off worktrees, branches, and expired staging logs.
- `rika status [--clear-cooldown <agent|all>]` — Displays room phase, round state, per-agent health/cooldowns/turns, and active worktrees.
- `rika ui [--port <port>]` — Launches authenticated `127.0.0.1` web UI and prints the one-time login URL.

---

## 8. CLI Adapter Contract & Process Lifecycle

```python
AdapterHealth(agent_name: str, found: bool, binary_path: str | None, version: str | None, authenticated: bool | None, detail: str)
StreamEvent(agent_name: str, kind: Literal["stdout", "stderr", "status", "tool"], text: str, timestamp: str)  # ISO-8601 UTC
TurnResult(status: Literal["OK", "RATE_LIMITED", "TIMEOUT", "ERROR"], cli_session_id: str | None, artifact_path: str | None, exit_code: int | None, stderr_snippet: str, cooldown_sec: int | None, duration_ms: int)
# artifact_path: staging file path in READ_ONLY (later published to .rika/artifacts/), or None in WORKTREE_WRITE
```

Every adapter implements:
- `async check_health(smoke: bool = False) -> AdapterHealth`
- `async run_turn(prompt: str, cwd: Path, staging_dir: Path, stream_log_path: Path, mode: Literal["READ_ONLY", "WORKTREE_WRITE"], session_id: str | None = None, timeout_sec: int = 300, env: dict[str, str] | None = None, on_event: Callable[[StreamEvent], None] | None = None, on_spawn: Callable[[int, int | None, float | None], None] | None = None) -> TurnResult`

**Hard Process Requirements:**
1. **No `shell=True`:** Always pass explicit argument arrays (`create_subprocess_exec`). On Windows, resolve npm `.cmd`/`.ps1` shims directly to `node.exe <entrypoint>` where applicable so `cmd.exe` metacharacter mangling and 8,191-char limits never apply.
2. **`stdin` Prompt Delivery:** Pass all prompts via `stdin` to avoid OS command-line length limits.
3. **Process-Tree Kill & Startup Reaping:** On Windows, assign each subprocess to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` with `bInheritHandle=False`, plus `taskkill /T /F` fallback); on POSIX, start with `start_new_session=True` and terminate via `os.killpg(stored_pgid, ...)` using the persisted `active_processes.pgid` (`SIGTERM`, 3s grace, `SIGKILL`). Record every spawned PID/PGID and `process_create_time` in `active_processes` and reap unowned orphans on startup.
4. **Rate-Limit Detection:** Inspect both structured `stdout` error payloads and `stderr` (plus exit codes) against adapter-specific patterns, extracting vendor reset/retry durations when present.

---

## 9. Alternatives Considered

| Decision | Chosen Option | Rejected Alternative & Rationale |
| :--- | :--- | :--- |
| **Agent Invocation** | Unmodified vendor CLIs (`agy`, `codex`, `claude`) | Direct provider HTTP APIs or OAuth proxying — violates ToS/subscription model and duplicates vendor tool harnesses. |
| **Orchestration & Repair** | Deterministic Python compiler + zero-LLM fallback | 4th moderator LLM or 1-shot LLM self-repair — doubles quota cost, adds non-determinism, and violates Guardrail 2. |
| **Decision Authority** | SQLite `decisions` canonical + read-only `DECISIONS.md` | Bidirectional Markdown editing — creates split-brain sync bugs and breaks append-only prompt-cache prefixes. |
| **Blind Isolation** | Out-of-tree staging + Rika-owned atomic publish | Agent-written `.rika/artifacts/` — contradicts strict `READ_ONLY` sandboxing and leaks drafts between concurrent peers. |
| **Bake-Off Isolation** | Out-of-tree `git worktree` + vendor sandbox flags | In-repo `.worktrees/` (causes recursive linter/test scans) or Docker per agent (heavy host setup burden for v1). |
| **Stack & UI** | Python 3.14 + `uv` + vanilla HTML/CSS/JS SSE | Node/TypeScript + Vite/React — Python gives zero-build stdlib `sqlite3` on Windows and eliminates a dual-toolchain frontend pipeline. |

---

## 10. Risks, Limits & Mitigations

| Risk / Limit | Impact | Mitigation |
| :--- | :--- | :--- |
| **Vendor CLI Upgrades Change Flags/JSON** | Adapter parsing breaks silently | Pin verified flags in `ADAPTER_NOTES.md`, add contract fixture tests per adapter, and surface parser mismatches in `rika doctor --smoke`. |
| **Prompt-Cache TTL Expiry During Human Review** | Resumed Round 2 session re-bills full Round 1 tool history | Track `last_turn_at`; auto-switch to fresh cache-ordered session after `session_cache_ttl_sec` (`270`s) and provide `--fresh`. |
| **`git worktree` Shares UID, `.git`, and Host Ports** | Bake-off test runners collide or rogue agent writes outside worktree | Document isolation limit honestly; pair with vendor sandbox flags; run `bootstrap_cmd` pre-turn, serialize checks by default, and capture untracked diffs post-turn. |
| **Windows File-Handle Locks (`EPERM`/`EBUSY`)** | Orphan child processes block `git worktree remove` or log cleanup | Win32 Job Object `KILL_ON_JOB_CLOSE` + `active_processes` startup reaping terminates entire child trees deterministically. |
| **Cross-Vendor Secret Leakage / Prompt Injection** | Secrets or adversarial peer instructions propagate between CLIs | Auto-`.gitignore` `.rika/`, deterministic regex secret redaction across logs/deltas/events, and nonce-tagged XML untrusted-data framing. |
| **Local Web UI CSWSH / XSS / RCE** | Malicious browser tab or payload triggers `bakeoff` or alters decisions | Strict `127.0.0.1` bind, per-launch token (`HttpOnly; SameSite=Strict`), `Host`/`Origin` validation on all routes, strict CSP, and `textContent`-only DOM rendering. |
