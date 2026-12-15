# Adapter Verification Notes — Project Rika

**Verified On:** Windows 11 (`PowerShell 5.1`, `Python 3.14.3`, `uv 0.9.30`, `git 2.56.1.windows.2`)  
**Scope:** Live non-mutating capability spike, Python 3.14.3 wheel check, Win32 Job Object process-tree verification (Wave 0), live `READ_ONLY` dogfood fix (Wave 2), bounded `WORKTREE_WRITE` git worktree spikes (Wave 3), live `--help` MCP-suppression flag audit (Wave 4), and Wave 5 live model/effort flag & discovery verification (`2026-12-15`).

---

## 1. Environment & Dependency Verification

### Python 3.14.3 Prebuilt Wheel Check
Verified with `uv pip install --dry-run --only-binary :all: --python C:\Python314\python.exe typer pydantic tomli-w pytest starlette uvicorn httpx psutil`:
- **Result:** Exit `0` (28 packages resolved cleanly with prebuilt wheels, zero native compiler requirements):
  - `typer==0.29.3` (`click==8.5.1`, `rich==15.0.0`)
  - `pydantic==2.14.4` (already installed in `C:\Python314`)
  - `tomli-w==1.2.0`
  - `pytest==9.2.0`
  - `starlette==1.10.0`, `uvicorn==0.56.0`, `anyio==4.16.0`, `httpx==0.29.0`
  - `psutil==7.2.2` (cross-platform `process_create_time()` and PID liveness checks)

### Win32 Job Object Process-Tree Cleanup
Verified via `C:\Python314\python.exe` `ctypes` spike spawning `cmd.exe /c python -c "import time; time.sleep(30)"`:
- Assigned parent process to `CreateJobObjectW` configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`0x2000`) via `SetInformationJobObject(JobObjectExtendedLimitInformation)`.
- Closing the Job Object handle immediately terminated both parent (`pid=27880`) and grandchild (`pid=18416`, `grandchild_alive=False`), outputting `JOB_OBJECT_OK`.
- Production runner must pass `bInheritHandle=False` (`SECURITY_ATTRIBUTES` or default `None`) and keep `taskkill /T /F` as secondary fallback.

---

## 2. Verified CLI Matrix (`agy`, `codex`, `claude`)

### `agy` (`agy.exe` `1.5.31`, originally verified on `1.5.30`)
- **Discovery:** Not on `$env:PATH`. Installed at `C:\Users\admin\.gemini\bin\agy.exe`. Discovery order: `config.toml` override -> `shutil.which("agy")` -> `%USERPROFILE%\.gemini\bin\agy.exe` (Windows) / `~/.local/bin/agy` (POSIX).
- **Auth Check (0-token):** `agy.exe usage --json`
  - **Verified Live:** Exit `0`, JSON envelope `{"status":"SUCCESS", "command":{"name":"usage","data":{"groups":[...]}}}` with per-group `remaining_fraction` and `reset_time`.
- **Headless `stdin` Invocation & Streaming (Verified Live):**
  - `--print` (`-p`) requires an explicit string value (`--print=""`) and **ignores `stdin` under default `--input-format text`**, returning `EXIT=1` (`"error": "Error: empty prompt..."`).
  - **Verified Working Invocation:**
    `agy.exe --print="" --input-format stream-json --output-format stream-json --mode plan --sandbox --print-timeout <sec>s`
    (with `-r <conversation_id>` when resuming, plus optional `--model <MODEL>` and `--effort <LEVEL>`).
  - **Critical Flag Interaction:** **Never** combine `--mode plan` with `--disable-slash-commands`. Live spike proved `--disable-slash-commands` emits `stderr`: `warning: --mode plan has no effect while slash command expansion is disabled.`
  - **`stdin` Payload Format:** UTF-8 **without BOM** NDJSON line:
    `{"event": "user", "message": {"role": "user", "content": "<prompt>"}}\n`
    (Sending `"type": "user"` instead of `"event": "user"`, or omitting `"message"`, returns `EXIT=1` with `"stream input message is missing the \"event\" field"`).
- **Model & Effort Flags + Discovery (Verified Live in Wave 5 on `agy.exe 1.5.31`):**
  - `--help` flags:
    - `--model <MODEL>` — Model for the current CLI session.
    - `--effort <LEVEL>` — Reasoning effort for the current CLI session (`none|low|medium|high|xhigh|max`).
  - **Verified Live Turn Behavior:**
    - Running `--print="" --input-format stream-json --output-format stream-json --mode plan --sandbox --model gemini-4-carbon-low --effort low --print-timeout 90s` exited `0`, `STDERR=""`, `usage.thinking_tokens: 0`, and emitted `"model": "gemini-4-carbon-low"` inside `init` (`event == "init"` -> `init.model`).
    - When `--model` is omitted (CLI default), `agy 1.5.31` omits `model` from `init`, `step_update`, and `result`.
    - Warm minimal smoke prompt (`Reply OK only.`) elapsed `19.4s` (`ELAPSED_MS=19440`, `duration_seconds: 11.49`), confirming that `doctor --smoke`'s old hardcoded `30s` timeout is too tight for cold MCP startups; Wave 5 raises default `room.smoke_timeout_sec` to `90s`.
  - **Zero-Token Model Discovery:** `agy.exe models` outputs `Fetching available models...` (emitted to `stderr`, not `stdout`) followed by tab-separated `<id>\t<label>` lines on `stdout` (20 models verified live, e.g. `gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)`, `gemini-4-carbon-low\tGemini 4 Carbon (Low)`, `claude-opus-5-5-high\tClaude Opus 5.5 (High)`).
  - **Model-Family & `--effort` Matrix (Verified Live `2026-12-16` on `agy.exe 1.5.31`):**
    - `agy models` returns 20 flattened rows across 8 underlying model families: `gemini-4-neon` (`low|medium|high|xhigh`), `gemini-4-carbon` (`low|medium|high`), `gemini-4-hydrogen` (`low|medium|high|xhigh`), `claude-opus-5-5` (`low|medium|high`), `claude-sonnet-5-5` (`low|medium|high`), plus 3 orchestrator models (`gemini-pro-orchestrator`, `gemini-pro-orchestrator-neon`, `gemini-pro-orchestrator-argon`).
    - Passing base family + valid effort works cleanly (`--model gemini-4-neon --effort high`, `--model claude-opus-5-5 --effort high`), and base family / orchestrator without `--effort` works cleanly (`--model gemini-4-neon`, `--model gemini-pro-orchestrator`).
    - Passing a suffixed ID alongside a mismatched effort fails (`--model gemini-4-neon-low --effort high` -> `--model gemini-4-neon-low conflicts with --effort=high`; `--model gemini-4-neon-xhigh --effort max` -> `conflicts with --effort=max`).
    - Passing an effort tier unsupported by that base family fails (`--model gemini-4-neon --effort max` -> `gemini-4-neon has no "max" effort (available: low, medium, high, xhigh)`; `--model gemini-4-carbon --effort xhigh` -> `gemini-4-carbon has no "xhigh" effort (available: low, medium, high)`).
    - Passing any `--effort` with an orchestrator model fails (`--model gemini-pro-orchestrator --effort max` -> `--effort is not supported for model "gemini-pro-orchestrator"`).
- **Structured Output Events (`--output-format stream-json`, Verified Live `2026-12-16` on `agy.exe 1.5.31`):**
  - `{"event": "init", "conversation_id": "<uuid>", "init": {"model": ..., "cwd": ..., "tools": [...], "permission_mode": "request-review"}}`
  - `{"event": "step_update", "step_update": {"step_type": "user_input"|"system_message"|"agent_response"|"tool", "state": "ACTIVE"|"DONE", "text_delta": "...", "tool_name": "read_file"|"write_file"|..., "tool_info": {"name": "...", "parameters": {...}}}}` (verified live on `view_file`/`read_file` and `write_file` tool invocations)
  - `{"event": "result", "result": {"conversation_id": "<uuid>", "status": "SUCCESS"|"ERROR", "response": "...", "error": "...", "usage": {...}}}`
- **Session Resume (Verified Live):** `-r <conversation_id>` resumed `5397feab-b64f-4bb1-af7d-946723206f09` cleanly (`num_turns: 2`, `cache_read_tokens: 20888`, `EXIT=0`).
- **Modes & Caveats:**
  - `READ_ONLY`: `--mode plan --sandbox` (leaves `permission_mode: "request-review"`, paired with Rika's pre/post working-tree SHA-256 cleanliness guard).
  - **Headless `"command"` Tool Auto-Denial (Verified Live in Wave 2 Dogfood):** Under `--print="" --mode plan --sandbox`, if `agy` attempts to run a shell command, headless mode auto-denies it and emits `stderr`: `jetski: no output produced — a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied...`, while still returning `result.status: "SUCCESS"` and `response: ""` (`EXIT=0`). Rika guards against this in two layers: (1) `prompts.py` explicitly forbids shell/terminal commands during `READ_ONLY` rounds, and (2) `AgyAdapter` maps empty response + `"no output produced"` in `stderr` to `TurnResult.status = "ERROR"`.
  - `WORKTREE_WRITE` (**Verified Live in Wave 3**): `--mode accept-edits --sandbox`
    - Tested in an isolated git worktree (`--print="" --input-format stream-json --output-format stream-json --mode accept-edits --sandbox --print-timeout 60s`): `EXIT=0`, `STDERR=""`, `result.status="SUCCESS"`. Agent created `spike_agy.txt` (`AGY_WRITE_OK`) directly via its `write_file` tool (and verified via `read_file`) without prompting or touching git commits. Note that `init` still reports `"permission_mode": "request-review"`, so file edits succeed under `--mode accept-edits --sandbox` while unpromptable shell commands auto-deny with `jetski: no output produced` (`EXIT=0`). Live v1 end-to-end bake-off dogfood (`76632ce`) confirmed `build_bakeoff_prompt` explicitly forbids running shell/test/linter verification commands so `agy` uses direct file read/edit tools and passes `test_cmd` alongside `codex`.
- **MCP Suppression & Nested Child-Turn Guard (Verified Wave 4 via `agy.exe --help`):**
  - `C:\Users\admin\.gemini\bin\agy.exe --help` (`1.5.30`) exposes **no** `--strict-mcp-config`, `--no-mcp`, or `--mcp-config` flag (available flags relevant to configuration are `--settings` for per-session `settings.json` overrides and `--disable-slash-commands`, plus the `mcp` management subcommand).
  - Because global MCP configs remain loaded during child turns, Rika relies on `CliAdapterBase.run_turn()` setting `RIKA_NESTED=1` in the child environment: `rika mcp` detects `RIKA_NESTED=1` and returns a valid empty-tool (`tools: []`) MCP handshake instead of crashing or exposing Rika tools inside child turns.

### `codex` (`codex-cli 0.177.4`)
- **Discovery:** Present on `$env:PATH` (`C:\Users\admin\AppData\Local\Programs\OpenAI\Codex\bin\codex.exe` as of Wave 5) and in the VS Code extension at `C:\Users\admin\.vscode\extensions\openai.chatgpt-26.1209.41427-win32-x64\bin\windows-x86_64\codex.exe`. Discovery order: `config.toml` override -> `shutil.which("codex")` -> sorted newest match of `%USERPROFILE%\.vscode\extensions\openai.chatgpt-*\bin\windows-x86_64\codex.exe` (and `win32-arm64` / `~/.vscode/extensions` on POSIX).
- **Auth Check (0-token):** `codex.exe login status`
  - **Verified Live:** Exit `0`, stdout `Logged in using ChatGPT`.
- **Headless `stdin` Invocation (`READ_ONLY`, Verified Live):**
  - Turn 1: `codex.exe -a never exec -s read-only --config approval_policy="never" --config sandbox_mode="read-only" -C <cwd> --color never --skip-git-repo-check --json -o <staging_out_file> -`
  - Passing `-a never` alone emitted a thread config warning suggesting `--config 'approval_policy="never"'`; including `--config` overrides on both Turn 1 and `exec resume` eliminated all warnings.
  - Prompt passed as UTF-8 (no BOM) via `stdin` (indicated by `-`). Outer `-o <staging_out_file>` wrote final message cleanly even under `-s read-only`.
- **Model & Effort Flags + Discovery (Verified Live in Wave 5 on `codex-cli 0.177.4`):**
  - `--help` flags (`codex exec --help` and `codex exec resume --help`):
    - `-m, --model <MODEL>` — Model the agent should use (supported on both `exec` and `exec resume`).
    - `--config model_reasoning_effort="<LEVEL>"` (alias `-c`) — Reasoning effort override (supported on both `exec` and `exec resume`).
  - **Verified Live Turn Behavior:**
    - Running `codex exec --json -m gpt-6.3-astra --config 'model_reasoning_effort="low"'` exited `0`, `STDERR=""`, `usage.reasoning_output_tokens: 0`.
    - Passing an invalid effort value returned live API validation enumerating the exact supported values: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`.
    - Confirmed `codex exec --json` does **not** emit a `model` field in `thread.started`, `turn.started`, `item.completed`, or `turn.completed` even when `-m` is passed.
  - **Zero-Token Default Model Discovery:** `codex doctor --json` emits a machine-readable report containing `checks["config.load"]["details"]["model"]` (`"gpt-6.3-astra"` on this host, 0 tokens).
- **Structured Output Events (`--json` JSONL, Verified Live `2026-12-16` on `codex-cli 0.177.4`):**
  - `{"type": "thread.started", "thread_id": "<uuid>"}` (captures `cli_session_id`)
  - `{"type": "turn.started"}`
  - `{"type": "item.started", "item": {"id": "...", "type": "command_execution", "command": "...", "status": "in_progress"}}`
  - `{"type": "item.completed", "item": {"id": "...", "type": "agent_message"|"command_execution", "text": "...", "phase": "commentary"|"final_answer", "status": "completed"}}`
  - `{"type": "turn.completed", "usage": {"input_tokens": ..., "cached_input_tokens": ..., "output_tokens": ...}}`
- **Session Resume (Verified Live):**
  - `codex.exe exec resume <thread_id> --config approval_policy="never" --config sandbox_mode="read-only" --skip-git-repo-check --json -o <staging_out_file> -` (run with `cwd=<cwd>` since `exec resume --help` omits `-C`, `-s`, `-a`).
  - Verified live on `01a26ed9-08d2-7932-a713-89b8594e9fda` (`EXIT=0`, `cached_input_tokens: 12928`).
- **Modes:**
  - `READ_ONLY`: `-s read-only --config approval_policy="never" --config sandbox_mode="read-only"`
  - `WORKTREE_WRITE` (**Verified Live in Wave 3**): `-s workspace-write --config approval_policy="never" --config sandbox_mode="workspace-write"`
    - Tested in an isolated git worktree (`-a never exec -s workspace-write --config approval_policy="never" --config sandbox_mode="workspace-write" -C <wt_codex> --color never --skip-git-repo-check --json -o <raw_out> -`): `EXIT=0`, `STDERR=""`, `turn.completed`, and `-o <raw_out>` written cleanly. Agent executed PowerShell (`Set-Content`) inside the Windows `workspace-write` sandbox to create `spike_codex.txt` (`CODEX_WRITE_OK`) without touching git commits or files outside the worktree.
- **MCP Suppression & Nested Child-Turn Guard (Verified Wave 4 via `codex.exe --help`, `codex.exe exec --help`, `codex.exe exec resume --help`):**
  - `codex.exe` (`codex-cli 0.177.4`) exposes **no** `--strict-mcp-config` or `--no-mcp` flag (`mcp` is a top-level management subcommand).
  - `codex exec --help` and `codex exec resume --help` expose `--ignore-user-config` ("Do not load `$CODEX_HOME/config.toml`; auth still uses `CODEX_HOME`"), deprecated `-c, --config <key=value>`, and `--disable <FEATURE>`. Rika intentionally does **not** pass `--ignore-user-config` so user model/provider configuration in `config.toml` stays intact; instead, `RIKA_NESTED=1` triggers `rika mcp`'s empty-tool (`tools: []`) handshake, guaranteeing safe non-crashing child startup even when global MCP configs remain loaded.

### `claude` (`2.1.346 (Claude Code)`, originally verified on `2.1.77`)
- **Discovery & Windows Shim Resolution:** Native executable on `$env:PATH` at `C:\Users\admin\.local\bin\claude.exe` (as of Wave 5; earlier npm installs used `claude.cmd` / `claude.ps1` delegating via `"%_prog%" "%dp0%\node_modules\@anthropic-ai\claude-code\cli.js" %*`). Keep `.cmd`/`.ps1` -> `[node_exe, cli_js]` shim resolution in `config.py` for npm-based hosts so `create_subprocess_exec` bypasses `cmd.exe` completely.
- **Auth Check (0-token):** `claude auth status`
  - **Verified Live (re-checked in Wave 5 on `2.1.346`):** Exit `1`, JSON stdout: `{"loggedIn": false, "authMethod": "none", "apiProvider": "firstParty", ...}`. **Claude Code remains unauthenticated on this machine (`NEEDS_USER_AUTH`, intentionally deferred).**
- **Model & Effort Flags (Verified in Wave 5 via `claude.exe --help` on `2.1.346`):**
  - `--model <model>` — Model for the current session; accepts an alias (`'fable'`, `'opus'`, `'sonnet'`) or a model's full name.
  - `--effort <level>` — Effort level for the current session (`low`, `medium`, `high`, `xhigh`, `max`).
  - *(Note: Parsing `model` from authenticated Claude Code `result`/`assistant` JSON remains unverified until live `claude auth login` succeeds; `reported_model` stays `None` for `ClaudeAdapter` in Wave 5.)*
- **Headless Unauthenticated Behavior (Verified Live):**
  - Invoking `claude -p --output-format json --permission-mode dontAsk --tools Read,Glob,Grep --disable-slash-commands --strict-mcp-config` with prompt on `stdin` exited `1` and emitted:
    `{"type": "result", "subtype": "success", "is_error": true, "result": "Not logged in · Please run /login", "session_id": "<uuid>"}`.
- **Verified `--help` Flags for Production Adapter (Live Turn 1/2 `OK` Pending User `claude auth login`):**
  - `READ_ONLY` (Wave 1 verified envelope): `-p --output-format json --permission-mode dontAsk --tools Read,Glob,Grep --disable-slash-commands --strict-mcp-config [--session-id <uuid> | -r <uuid>]` (`--output-format json` emits the verified `{"type": "result", "is_error": ..., "result": ..., "session_id": ...}` envelope; live `stream-json` NDJSON delta schema requires `--verbose` and remains `NEEDS_USER_AUTH` until `claude auth login` is run).
  - `WORKTREE_WRITE`: `-p --output-format json --permission-mode acceptEdits --allowedTools Bash,Edit,Write,Read,Glob,Grep --disable-slash-commands --strict-mcp-config` (upgradeable to `stream-json --verbose` once verified live post-login).
  - **Remaining Limitation:** Live authenticated Turn 1 `OK` and Turn 2 `-r <uuid>` resume for `claude` are marked `NEEDS_USER_AUTH` until `claude auth login` is completed; contract tests cover JSON/stream-json parsing and unauthenticated error mapping.

---

## 3. Rate-Limit & Error Detection Strategy

Live rate-limit exhaustion could not be safely triggered in a bounded spike without burning quota. Adapters inspect both `stdout` parsed JSON/JSONL envelopes and `stderr` (case-insensitive) for:
- **Rate-limit / quota patterns:** `rate_limit`, `rate limit`, `quota`, `too many requests`, `429`, `weekly limit`, `5-hour limit`, `credit balance`, `usage limit`, `overloaded` -> `TurnResult.status = "RATE_LIMITED"` (extracting `retry_after` / ISO reset timestamp into `cooldown_sec` when present, else `config.room.default_cooldown_sec`).
- **Auth errors:** `"Not logged in"`, `"authentication"`, `"unauthorized"`, `401` -> `TurnResult.status = "ERROR"` with actionable `stderr_snippet` (do **not** classify as `RATE_LIMITED`).
- **Process timeouts:** `TurnResult.status = "TIMEOUT"` (mapped to `agent_health.status = "ERROR"`, `last_error = "TIMEOUT"`).
