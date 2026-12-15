# Wave 6 (Track A) — Cyber-Dojo UI Studio, Structured Live Telemetry & Model Discovery Ergonomics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Wave 6 (**Track A**) of Project Rika: live-verified `agy` model-family deduplication and per-model effort validation, an out-of-tree disk model discovery cache (`model_cache.json`) with Stale-While-Revalidate (SWR), structured `StreamEvent` live activity telemetry with `_is_process_alive`-gated `is_running` projection and replay-safe SSE, a placeholder `BRIEF.md` guard, and a zero-build Stage-First Cyber-Dojo Web Studio (`Option A` / `Style A` / `Layout 1`).

**Architecture:** Extend Pydantic `ModelOption` and `StreamEvent` additively (`supported_efforts` and redacted/bounded `activity`/`detail`/`sub_activity`) without altering SQLite tables or MCP schemas; consolidate `.rika/` config validation into `queries.prepare_domain_config`; persist non-secret `available=True` discovery catalogs in `%LOCALAPPDATA%/rika/model_cache.json` (`~/.cache/rika/model_cache.json`) keyed by `(adapter, sha256_binary_key)`; and rebuild `src/rika/static/` into a Layout 1 Stage-First Cockpit with anchored searchable model popovers, Effort Guard resets, responsive HTML+SVG Mecha-Orb stage cards, WCAG `Pause Motion` toggle, collapsible Raw SSE Console, and ARIA tabs paired with a persistent shared Inspector.

**Tech Stack:** Python `>=3.14` (`uv`), stdlib (`json`, `hashlib`, `os`, `re`, `threading`, `time`, `msvcrt`/`fcntl`), `pydantic>=2.14.4`, `tomli-w>=1.2.0`, `typer>=0.29.3`, `starlette>=1.10.0`, `uvicorn>=0.56.0`, `psutil>=7.2.2`, `anyio>=4.16.0`, `pytest>=9.2.0`, `httpx>=0.29.0`, vanilla HTML5 / CSS3 / SVG / ES6 (`src/rika/static/`). Zero new runtime dependencies and zero frontend build pipelines.

**Spec:** [2026-12-16-wave6-cyber-dojo-ui-studio-design.md](../specs/2026-12-16-wave6-cyber-dojo-ui-studio-design.md), [RIKA_ARCHITECTURE_SPEC.md](../../designs/RIKA_ARCHITECTURE_SPEC.md) (Rev 1.4), [ADAPTER_NOTES.md](../../designs/ADAPTER_NOTES.md), [ROADMAP.md](../../ROADMAP.md).

---

## Global Constraints

1. **Zero new Python runtime dependencies & packaging:** Python `>=3.14` managed by `uv`, prebuilt binary wheels only (`--only-binary :all:`); `uv lock --check --offline` and `uv build --wheel --offline --out-dir <external-scratch>` must succeed, and all updated assets under `src/rika/static/` must ship in the wheel.
2. **Platform parity & shell safety:** Windows 11 (`PowerShell 5.1`, never use `&&`/`||`, `os.path.normcase`, Win32 Job Objects, `msvcrt.locking`) and POSIX (`fcntl.flock`). Never pass prompts via `argv`, always use `stdin`.
3. **Zero SQLite or MCP schema changes:** `.rika/state.sqlite` tables, `read_room_summary()`, `read_hot_context()`, and all `rika mcp` tool schemas/outputs remain unchanged.
4. **Zero subprocesses on state/SSE & single-writer streams:** `GET /api/state` and `GET /api/stream` never spawn adapter subprocesses; `CliAdapterBase.run_turn()` stays the sole writer to `<staging_dir>/streams/<run>_<agent>.ndjson` during active turns (bakeoff sequential phases append strictly before/after `run_turn()`).
5. **Containment & fail-open cache safety:** Read-only model cache paths never call `mkdir`; always re-raise `SymlinkEscapeError` / `ForbiddenPathError` before fail-open `except (OSError, ValueError, json.JSONDecodeError, ValidationError, InvalidQueryParamError)`; validate `.model_cache.lock` and `model_cache.json` containment before locking/writing.
6. **UI security & CSP invariants:** Maintain `127.0.0.1` binding, `Host` check, single-use `/auth` cookie + bearer auth, `Origin` + `Sec-Fetch-Site: same-origin` CSRF checks, strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`), zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval(`/etc., zero inline `style=`/`on*=`/`element.style.*`, and keep single-class `0,1,0` toggled `display:` rules strictly before `.hidden { display: none; }` as the **final** `display:` rule in `styles.css`.
7. **Motion accessibility & SVG mobile readability:** Continuous Mecha-Orb animations activate strictly inside `@media (prefers-reduced-motion: no-preference)`, pause smoothly via `Pause Motion / Play Motion` (`body.motion-paused`, no `aria-pressed`), and preserve `>=12px` card text on `390x844` mobile via adaptive HTML+SVG layout.
8. **Governance & test execution rules:** Do NOT initialize `ai-wrap` (`.ai-context/`); pass external scratch paths to `pytest --basetemp` and `uv build --wheel --out-dir`; run `uv run --offline pytest -v -W error`; use `httpx.AsyncClient(transport=httpx.ASGITransport(...))` in ASGI tests.

## Review Focus

1. **Uninstalled vendor CLIs never trigger startup SWR probe loops:** `read_cached_domain_models()` must count an uncached enabled agent toward `stale=True` only when `rika.adapters.base.resolve_adapter_binary(prof) is not None`, while `app.js` isolates `swrInFlight`/`discoverySeq` from manual `discoverInFlight` -> pinned in Task 2 (`tests/test_settings.py::test_model_cache_uninstalled_cli_does_not_trigger_stale_swr`) and Task 5 (`tests/test_ui_static.py::test_app_js_cyber_dojo_popover_effort_guard_swr_and_stage_reconciliation`).
2. **Legacy & blank-effort invalid `agy` saves vs catalog-first `*-max` exemption:** `update_agent_settings()` must run the `agy` suffix conflict guard even on a cold/missing/stale cache, reject invalid `agy` suffixed variants with blank effort (`gemini-4-carbon-xhigh`, `gemini-pro-orchestrator-low`) when a fresh catalog knows the base model, and still exempt an exact catalog match ending in `-max` -> pinned in Task 2 (`tests/test_settings.py::test_update_agent_settings_per_model_capability_and_agy_suffix_guards`).
3. **Stale/dead `active_processes` PIDs & malformed/secret-bearing stream lines:** `collect_room_state()` must gate `is_running` with `_is_process_alive(int(pid), process_create_time)`, and `_redact_stream_line()` must guard non-string `activity`/`detail`/`sub_activity` fields and redact secrets before truncating -> pinned in Task 4 (`tests/test_queries.py::test_collect_room_state_projects_live_active_processes_and_ignores_dead_pids`, `tests/test_ui_server.py::test_stream_redaction_type_guards_and_replay_ordering`).
4. **Symlinked/junctioned cache or stream directories:** Read paths on `model_cache.json` must never `mkdir` and must surface `SymlinkEscapeError`/`403` cleanly; `_read_new_stream_lines()` must clear tracking and return `[]` safely when `streams_dir` is a symlink/junction -> pinned in Task 2 (`tests/test_settings.py::test_model_cache_containment_zero_mkdir_on_read_and_symlink_escape`) and Task 4 (`tests/test_ui_server.py::test_stream_endpoint_handles_symlinked_streams_dir_and_files_safely`).
5. **Option click detaching before `contains()` & Effort Guard state sync:** Model option selection in `app.js` must call `event.stopPropagation()` before clearing dropdown DOM nodes so the Configure popover stays open, and switching to `gemini-pro-orchestrator` (`supported_efforts: []`) must clear and disable Effort without blocking Save -> pinned in Task 5 (`tests/test_ui_static.py::test_app_js_cyber_dojo_popover_effort_guard_swr_and_stage_reconciliation`).

---

## File Structure

| File | Responsibility in Wave 6 |
| :--- | :--- |
| `src/rika/config.py` | Add `extract_agy_model_effort_suffix()` helper; keep `load_config()` permissive for legacy configs. |
| `src/rika/blackboard.py` | Export `STARTER_BRIEF`, `is_placeholder_brief()`, and `get_model_cache_path()`; reuse `STARTER_BRIEF` in `init_blackboard()`. |
| `src/rika/adapters/base.py` | Add `ModelOption.supported_efforts`, `ActivityState`, `StreamEvent` optional telemetry fields + redact-before-truncate Pydantic validator, `append_stream_event()`, and `on_stdout_events()` fallback in `CliAdapterBase.run_turn()`. |
| `src/rika/adapters/__init__.py` | Re-export `ActivityState` and `append_stream_event` alongside existing adapter symbols. |
| `src/rika/adapters/agy.py` | Collapse `agy models` 20 rows into canonical families with `supported_efforts`, filter exit-0 stderr progress noise, and implement `_AgyTurnParser.on_stdout_events()`. |
| `src/rika/adapters/codex.py` | Populate `CodexAdapter` `ModelOption.supported_efforts` and implement `_CodexTurnParser.on_stdout_events()`. |
| `src/rika/adapters/claude.py` | Populate `ClaudeAdapter` `ModelOption.supported_efforts` and implement `_ClaudeTurnParser.on_stdout_events()`. |
| `src/rika/orchestrator.py` | Enforce `is_placeholder_brief()` on empty/starter `BRIEF.md` or blank `task` in `_prepare_council_plan()`. |
| `src/rika/bakeoff.py` | Emit sequential lifecycle telemetry via `append_stream_event()` strictly before and after `_run_tracked_turn()`. |
| `src/rika/db.py` | Add read-only `_ReadQueryMixin.list_active_processes()` query method (zero schema/write changes). |
| `src/rika/queries.py` | Export shared `prepare_domain_config()`; project `_is_process_alive`-gated `is_running` / `active_command` inside `collect_room_state()` only. |
| `src/rika/settings.py` | Implement out-of-tree `model_cache.json` read/write (`_MODEL_CACHE_LOCK` + `.model_cache.lock`), probe deduplication in `discover_domain_models()`, `read_cached_domain_models()`, binary-aware `compute_discovery_fingerprint()`, and zero-subprocess per-model + `agy`-suffix validation in `update_agent_settings()`. |
| `src/rika/ui_server.py` | Wire `read_cached_domain_models()` and TTL-capped `cached_discovery` into `/api/models/discover`, harden `_read_new_stream_lines()` / `_redact_stream_line()` with mtime ordering and `"replay": bool` tagging, and reuse `prepare_domain_config()`. |
| `src/rika/static/{index.html,styles.css,app.js}` | Rebuild UI into Stage-First Cyber-Dojo Studio (`Layout 1` + `Style A`) with anchored searchable model picker popovers, Effort Guard, SVG Mecha-Orbs, Pause Motion toggle, collapsible Raw SSE Console, ARIA tabs, and persistent shared Inspector. |
| `tests/*.py` & `docs/CHECKPOINTS.md` | Red-Green unit/contract/API/Node VM tests, `tests/test_queries.py` & `tests/test_ui_static.py` planned migrations, wheel/E2E verification, drift report, and `docs/CHECKPOINTS.md` gate sign-off. |

---

### Task 1: Per-Model `supported_efforts`, `agy` Family Deduplication & `BRIEF.md` Placeholder Guard

**Files:**
- Modify: `src/rika/config.py:19-32`
- Modify: `src/rika/blackboard.py:72-86,296-338`
- Modify: `src/rika/adapters/base.py:74-90`
- Modify: `src/rika/adapters/agy.py:188-235`
- Modify: `src/rika/adapters/codex.py:222-238`
- Modify: `src/rika/adapters/claude.py:180-194`
- Modify: `src/rika/orchestrator.py:177-210`
- Test: `tests/test_config.py`, `tests/test_blackboard.py`, `tests/test_adapters.py`, `tests/test_orchestrator.py`

**Interfaces:**
- Consumes: existing `config.get_supported_efforts`, `blackboard._default_cache_root`, `blackboard.redact_secrets`, `adapters.base._validate_discovered_model_id`
- Produces:
  - `rika.config.extract_agy_model_effort_suffix(model: str) -> tuple[str, str] | None`
  - `rika.blackboard.STARTER_BRIEF: str` (`"# Brief\n\n"`), `rika.blackboard.is_placeholder_brief(text: str) -> bool`, `rika.blackboard.get_model_cache_path() -> Path`
  - `rika.adapters.base.ModelOption`: additive field `supported_efforts: list[str] | None = None`

- [ ] **Step 1: Write failing tests for suffix helper, blackboard cache path / starter brief guard, `agy` 20-to-8 family collapsing, Codex/Claude capabilities, and orchestrator placeholder rejection**

Add to `tests/test_config.py`:
```python
def test_extract_agy_model_effort_suffix_parses_known_tiers() -> None:
    from rika.config import extract_agy_model_effort_suffix

    assert extract_agy_model_effort_suffix("gemini-4-neon-XHIGH") == ("gemini-4-neon", "xhigh")
    assert extract_agy_model_effort_suffix("gemini-4-carbon-low") == ("gemini-4-carbon", "low")
    assert extract_agy_model_effort_suffix("gemini-pro-orchestrator-neon") is None
    assert extract_agy_model_effort_suffix("-low") is None
    assert extract_agy_model_effort_suffix("  gemini-4-neon-medium  ") == ("gemini-4-neon", "medium")
```

Add to `tests/test_blackboard.py`:
```python
def test_starter_brief_placeholder_detection_and_model_cache_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rika.blackboard import STARTER_BRIEF, get_model_cache_path, is_placeholder_brief

    assert STARTER_BRIEF == "# Brief\n\n"
    for stub in ("", "   \n", "\ufeff# Brief\n\n", "## brief:", "# BRIEF   \r\n"):
        assert is_placeholder_brief(stub) is True
    for real_brief in ("# Brief\nAdd caching.", "# Task Brief\nBuild UI", "Design auth"):
        assert is_placeholder_brief(real_brief) is False

    cache_dir = tmp_path / "cache_root"
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(cache_dir))
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))
    assert get_model_cache_path() == cache_dir / "rika" / "model_cache.json"
```

Add to `tests/test_adapters.py`:
```python
def test_agy_family_collapsing_noise_filter_and_codex_claude_supported_efforts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_agy = _write_fake_cli(
        tmp_path,
        "agy",
        "import sys\n"
        "sys.stderr.write('Fetching available models...\\r\\nFetching available models…\\n')\n"
        "for row in [\n"
        "    'gemini-4-hydrogen\\tGemini 4 Hydrogen',\n"
        "    'gemini-4-hydrogen-low\\tGemini 4 Hydrogen (Low)',\n"
        "    'gemini-4-hydrogen-high\\tGemini 4 Hydrogen (High)',\n"
        "    'gemini-4-neon-low\\tGemini 4 Neon (Low)',\n"
        "    'gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)',\n"
        "    'gemini-4-neon-medium\\tGemini 4 Neon (Medium)',\n"
        "    'gemini-4-neon\\tGemini 4 Neon',\n"
        "    'gemini-pro-orchestrator\\tOrchestrator (Default)',\n"
        "    'gemini-pro-orchestrator-neon\\tOrchestrator (Neon)',\n"
        "    'custom-model-v1\\tCustom Model V1',\n"
        "    'gemini-4-carbon-low\\tUnlabeled Carbon Low',\n"
        "]:\n"
        "    print(row)\n"
        "sys.exit(0)\n",
    )
    fake_codex = _write_fake_cli(
        tmp_path,
        "codex",
        "import json, sys\n"
        "if sys.argv[1:] == ['doctor', '--json']:\n"
        "    print(json.dumps({'checks': {'config.load': {'details': {'model': 'gpt-6.3-astra'}}}}))\n"
        "sys.exit(0)\n",
    )
    fake_claude = _write_fake_cli(tmp_path, "claude", "import sys; sys.exit(0)\n")
    _patch_fake_binary(monkeypatch, {"agy": fake_agy, "codex": fake_codex, "claude": fake_claude})

    agy_res = asyncio.run(AgyAdapter("agy", AgentProfileConfig(adapter="agy")).discover_models())
    assert agy_res.available is True
    assert agy_res.detail == ""
    by_id = {m.id: m for m in agy_res.models}
    assert list(by_id) == [
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-pro-orchestrator",
        "gemini-pro-orchestrator-neon",
        "custom-model-v1",
        "gemini-4-carbon-low",
    ]
    assert by_id["gemini-4-hydrogen"].label == "Gemini 4 Hydrogen"
    assert by_id["gemini-4-hydrogen"].supported_efforts == ["low", "high"]
    assert by_id["gemini-4-neon"].label == "Gemini 4 Neon"
    assert by_id["gemini-4-neon"].supported_efforts == ["low", "medium", "xhigh"]
    assert by_id["gemini-pro-orchestrator"].supported_efforts == []
    assert by_id["gemini-pro-orchestrator-neon"].supported_efforts == []
    assert by_id["custom-model-v1"].supported_efforts is None
    assert by_id["gemini-4-carbon-low"].supported_efforts is None

    codex_res = asyncio.run(CodexAdapter("codex", AgentProfileConfig(adapter="codex")).discover_models())
    assert codex_res.models[0].supported_efforts == [
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ]
    claude_res = asyncio.run(ClaudeAdapter("claude", AgentProfileConfig(adapter="claude")).discover_models())
    assert all(m.supported_efforts == ["low", "medium", "high", "xhigh", "max"] for m in claude_res.models)
```

Add to `tests/test_orchestrator.py`:
```python
def test_run_council_rejects_placeholder_brief_md_and_placeholder_task(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_blackboard(repo)

    with pytest.raises(OrchestrationError, match="placeholder"):
        run_council(repo)

    for bad_task in ("   \n", "\ufeff# Brief\n\n", "## brief:"):
        with pytest.raises(OrchestrationError):
            run_council(repo, task=bad_task)
```

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run --offline pytest tests/test_config.py::test_extract_agy_model_effort_suffix_parses_known_tiers tests/test_blackboard.py::test_starter_brief_placeholder_detection_and_model_cache_path tests/test_adapters.py::test_agy_family_collapsing_noise_filter_and_codex_claude_supported_efforts tests/test_orchestrator.py::test_run_council_rejects_placeholder_brief_md_and_placeholder_task -v --basetemp C:\tmp\rika-bt1`
Expected: FAIL (`ImportError` on missing helpers / missing `supported_efforts` / unrejected `# Brief\n\n`).

- [ ] **Step 3: Implement Task 1 changes across `config.py`, `blackboard.py`, `adapters/`, and `orchestrator.py`**

1. **`src/rika/config.py`**: Add `_AGY_SUFFIX_RE = re.compile(r"^(.+)-(none|low|medium|high|xhigh|max)$", re.IGNORECASE)` and `extract_agy_model_effort_suffix(model: str) -> tuple[str, str] | None` (stripping whitespace; returning `None` if no match or `base_id` empty after `-` split). Leave `AgentProfileConfig`, `load_config()`, and `AgyAdapter.build_turn_argv()` unchanged.
2. **`src/rika/blackboard.py`**: Export `STARTER_BRIEF = "# Brief\n\n"`, `_PLACEHOLDER_BRIEF_RE = re.compile(r"#+\s*brief\s*:?", re.IGNORECASE)`, `is_placeholder_brief(text: str) -> bool` (stripping `"\ufeff"` and whitespace, matching empty or `_PLACEHOLDER_BRIEF_RE.fullmatch`), and `get_model_cache_path() -> Path` returning `_default_cache_root() / "rika" / "model_cache.json"`. Replace literal `"# Brief\n\n"` in `init_blackboard()` with `STARTER_BRIEF`.
3. **`src/rika/adapters/base.py`**: Add `supported_efforts: list[str] | None = None` to `ModelOption`.
4. **`src/rika/adapters/agy.py`**:
   - Define `_AGY_EFFORT_ORDER = ("none", "low", "medium", "high", "xhigh", "max")` and `_BENIGN_DISCOVERY_STDERR_RE = re.compile(r"^fetching available models(?:\.{1,3}|…)?$", re.IGNORECASE)`.
   - On `out.exit_code == 0 and not out.timed_out`, filter `out.stderr` split across `\r` and `\n`, dropping empty lines and `_BENIGN_DISCOVERY_STDERR_RE` matches and joining kept lines via `"\n".join(kept)` before redacting/bounding `detail[:200]`.
   - When parsing `out.stdout` tab-separated lines: replace `seen: set[str]` with an insertion-ordered `families_by_id: dict[str, ...]` accumulator so unsuffixed `base_id` rows merge cleanly with collapsed `base_id-{tier}` rows regardless of whether the unsuffixed row appears before or after suffixed rows. Only collapse a row if **both** `raw_id` ends with `-{tier}` (`tier in _AGY_EFFORT_ORDER`) **and** `raw_label.strip()` ends with `({tier})` case-insensitively and `_validate_discovered_model_id(base_id)` is non-None; merge tiers sorted by `_AGY_EFFORT_ORDER` preserving first-seen label and discovery appearance order. Note: in `tests/test_adapters.py:935` (`gemini-4-carbon-low\tGemini 4 Carbon`), label lacks `(Low)`, and `:1016` (`gemini-4-carbon-low\tFirst Label`) lacks `(Low)`, so BOTH remain uncollapsed `supported_efforts=None`! For uncollapsed non-family rows with `"orchestrator"` in `model_id.lower()` or `label.lower()`, set `supported_efforts=[]`; otherwise `supported_efforts=None`.
5. **`src/rika/adapters/codex.py` & `claude.py`**: Set `supported_efforts=list(get_supported_efforts("codex"))` / `list(get_supported_efforts("claude"))` on discovered `ModelOption` entries.
6. **`src/rika/orchestrator.py`**: In `_prepare_council_plan()`, replace bare `not task.strip()` / `not brief_md.strip()` with `is_placeholder_brief(...)` raising `OrchestrationError("Task brief must not be empty or placeholder '# Brief'. Use '--task' or edit .rika/BRIEF.md.")`.

- [ ] **Step 4: Run targeted & full regression tests for Task 1**

Run: `uv run --offline pytest tests/test_config.py tests/test_blackboard.py tests/test_adapters.py tests/test_orchestrator.py -v -W error --basetemp C:\tmp\rika-bt1`
Expected: PASS (`0` warnings; verify `tests/test_adapters.py:889` and `:1016` pass unchanged).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/config.py src/rika/blackboard.py src/rika/adapters/base.py src/rika/adapters/agy.py src/rika/adapters/codex.py src/rika/adapters/claude.py src/rika/orchestrator.py tests/test_config.py tests/test_blackboard.py tests/test_adapters.py tests/test_orchestrator.py
git commit -m "feat: add agy family deduplication, supported_efforts, and starter brief guard"
```

---

### Task 2: Shared `prepare_domain_config`, Out-of-Tree Disk Model Cache & Pre-Save Capability Validation

**Files:**
- Modify: `src/rika/queries.py:375-386,765-800`
- Modify: `src/rika/settings.py:1-171`
- Test: `tests/test_queries.py`, `tests/test_settings.py`

**Interfaces:**
- Consumes: `rika.config.extract_agy_model_effort_suffix`, `rika.config.get_supported_efforts`, `rika.blackboard.get_model_cache_path`, `rika.fs_safety.{SymlinkEscapeError, assert_contained_dir, assert_contained_file, atomic_write_text}`, `rika.adapters.{AgentDiscoveryResult, ModelOption, get_adapter}`, `rika.adapters.base.{_validate_discovered_model_id, resolve_adapter_binary}`
- Produces:
  - `rika.queries.prepare_domain_config(repo_root: Path) -> tuple[Path, Path, Path, Path, RikaConfig]` (exported in `__all__`)
  - `rika.settings.DiscoveryFingerprint = tuple[tuple[str, str, str, tuple[str, ...]], ...]`
  - `rika.settings._MODEL_CACHE_TTL_SEC = 86400`
  - `rika.settings.compute_binary_cache_key(adapter: str, prefix: list[str]) -> str`
  - `rika.settings.compute_discovery_fingerprint(cfg: RikaConfig) -> DiscoveryFingerprint`
  - `rika.settings.read_cached_domain_models(repo_root: Path) -> tuple[DiscoveryFingerprint, dict[str, Any] | None, bool, float | None]`
  - `rika.settings.discover_domain_models(repo_root: Path) -> tuple[DiscoveryFingerprint, dict[str, Any]]`

- [ ] **Step 1: Add cache isolation fixture and write failing tests in `tests/test_queries.py` and `tests/test_settings.py`**

Add to `tests/test_queries.py`:
```python
def test_prepare_domain_config_shares_containment_and_loads_config(tmp_path: Path) -> None:
    from rika.queries import prepare_domain_config

    repo = tmp_path / "repo"
    init_blackboard(repo)
    resolved, rika_dir, real_rika, db_path, cfg = prepare_domain_config(repo)
    assert resolved == repo
    assert rika_dir == repo / ".rika"
    assert real_rika.is_dir()
    assert db_path.name == "state.sqlite"
    assert "agy" in cfg.agents
```

In `tests/test_settings.py`, add an `autouse=True` fixture redirecting `LOCALAPPDATA` and `XDG_CACHE_HOME` to `tmp_path / "_rika_cache"` so all tests stay hermetic, plus these tests:
```python
def test_model_cache_persistence_binary_staleness_dedup_and_uninstalled_swr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_agy = tmp_path / "agy.py"
    fake_agy.write_text("# v1\n", encoding="utf-8")

    cfg = load_config(repo / ".rika")
    cfg.agents = {
        "agy_a": AgentProfileConfig(adapter="agy", enabled=True, binary="agy_bin"),
        "agy_b": AgentProfileConfig(adapter="agy", enabled=True, binary="agy_bin"),
        "claude": AgentProfileConfig(adapter="claude", enabled=True),  # uninstalled on host
    }
    save_config(repo / ".rika", cfg)

    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: [sys.executable, str(fake_agy)] if p.adapter == "agy" else None,
    )
    probe_count = 0

    class _CountingAgy:
        def __init__(self, name: str) -> None:
            self.name = name

        async def discover_models(self) -> object:
            nonlocal probe_count
            probe_count += 1
            return AgentDiscoveryResult(
                agent_name=self.name,
                adapter="agy",
                available=True,
                models=[
                    ModelOption(
                        id="gemini-4-neon",
                        label="Gemini 4 Neon",
                        supported_efforts=["low", "medium", "high", "xhigh", "minimal"],
                    ),
                    ModelOption(id="gemini-pro-orchestrator", label="Orchestrator", supported_efforts=[]),
                    ModelOption(id="sk-bad", label="Leaked Secret"),
                ],
                detail="ok sk-leak-1234",
            )

    orig_get_adapter = settings_mod.get_adapter
    monkeypatch.setattr(
        settings_mod,
        "get_adapter",
        lambda name, prof, default_cooldown_sec=300: (
            _CountingAgy(name)
            if prof.adapter == "agy"
            else orig_get_adapter(name, prof, default_cooldown_sec=default_cooldown_sec)
        ),
    )

    _, payload = asyncio.run(settings_mod.discover_domain_models(repo))
    assert probe_count == 1  # deduplicated across agy_a + agy_b
    assert set(payload["agents"]) == {"agy_a", "agy_b", "claude"}
    assert payload["agents"]["claude"]["available"] is False  # NOT written to disk

    _, cached, stale, rem_ttl = settings_mod.read_cached_domain_models(repo)
    assert cached is not None
    assert set(cached["agents"]) == {"agy_a", "agy_b"}
    # Uninstalled `claude` has resolve_adapter_binary == None, so it does NOT force stale=True
    assert stale is False
    assert rem_ttl is not None and 0 < rem_ttl <= 86400
    cached_models = {m["id"]: m for m in cached["agents"]["agy_a"]["models"]}
    assert "sk-bad" not in cached_models
    assert cached_models["gemini-4-neon"]["supported_efforts"] == ["low", "medium", "high", "xhigh"]
    assert cached_models["gemini-pro-orchestrator"]["supported_efforts"] == []
    assert "sk-leak-1234" not in cached["agents"]["agy_a"]["detail"]

    # Touching binary updates mtime_ns/size -> stale becomes True
    fake_agy.write_text("# upgraded binary v2\n", encoding="utf-8")
    _, _, stale_after_upgrade, _ = settings_mod.read_cached_domain_models(repo)
    assert stale_after_upgrade is True


def test_model_cache_uninstalled_cli_does_not_trigger_stale_swr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_bin = tmp_path / "agy.py"
    fake_bin.write_text("# v1\n", encoding="utf-8")
    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: [sys.executable, str(fake_bin)] if p.adapter == "agy" else None,
    )

    class _OkAgy:
        async def discover_models(self) -> object:
            return AgentDiscoveryResult(
                agent_name="agy",
                adapter="agy",
                available=True,
                models=[ModelOption(id="gemini-4-neon", label="Neon", supported_efforts=["low"])],
            )

    orig_get_adapter = settings_mod.get_adapter
    monkeypatch.setattr(
        settings_mod,
        "get_adapter",
        lambda name, prof, default_cooldown_sec=300: (
            _OkAgy()
            if prof.adapter == "agy"
            else orig_get_adapter(name, prof, default_cooldown_sec=default_cooldown_sec)
        ),
    )
    asyncio.run(settings_mod.discover_domain_models(repo))

    _, cached, stale, _ = settings_mod.read_cached_domain_models(repo)
    assert cached is not None and "agy" in cached["agents"]
    assert "codex" not in cached["agents"] and "claude" not in cached["agents"]
    assert stale is False


def test_model_cache_containment_zero_mkdir_on_read_and_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.settings as settings_mod
    from rika.fs_safety import SymlinkEscapeError

    repo = tmp_path / "repo"
    init_blackboard(repo)

    fresh_root = tmp_path / "fresh_cache"
    monkeypatch.setenv("LOCALAPPDATA", str(fresh_root))
    monkeypatch.setenv("XDG_CACHE_HOME", str(fresh_root))
    _, cached, stale, rem_ttl = settings_mod.read_cached_domain_models(repo)
    assert cached is None and stale is False and rem_ttl is None
    assert not (fresh_root / "rika").exists()  # read path never creates dirs

    corrupt_dir = fresh_root / "rika"
    corrupt_dir.mkdir(parents=True)
    (corrupt_dir / "model_cache.json").write_text("{corrupt json", encoding="utf-8")
    assert settings_mod.read_cached_domain_models(repo)[1] is None

    outside = tmp_path / "outside_cache"
    outside.mkdir()
    (corrupt_dir / "model_cache.json").unlink()
    try:
        corrupt_dir.rmdir()
        os.symlink(outside, corrupt_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises((SymlinkEscapeError, ForbiddenPathError)):
        settings_mod.read_cached_domain_models(repo)


def test_update_agent_settings_per_model_capability_and_agy_suffix_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_bin = tmp_path / "agy_bin.py"
    fake_bin.write_text("# v1\n", encoding="utf-8")
    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: [sys.executable, str(fake_bin)] if p.adapter == "agy" else None,
    )

    # 1) Cold cache: unconditional agy suffix conflict still fails without spawning subprocesses
    with pytest.raises(ValueError, match="conflicts|suffix"):
        settings_mod.update_agent_settings(repo, "agy", model="gemini-4-carbon-low", effort="high")

    # 2) Populate fresh cache with catalog models
    class _StubAgy:
        async def discover_models(self) -> object:
            return AgentDiscoveryResult(
                agent_name="agy",
                adapter="agy",
                available=True,
                models=[
                    ModelOption(id="gemini-pro-orchestrator", label="Orch", supported_efforts=[]),
                    ModelOption(id="gemini-4-carbon", label="Carbon", supported_efforts=["low", "medium", "high"]),
                    ModelOption(id="custom-futuristic-max", label="Future Max", supported_efforts=["low", "high"]),
                ],
            )

    orig_get_adapter = settings_mod.get_adapter
    monkeypatch.setattr(
        settings_mod,
        "get_adapter",
        lambda n, p, default_cooldown_sec=300: (
            _StubAgy()
            if p.adapter == "agy"
            else orig_get_adapter(n, p, default_cooldown_sec=default_cooldown_sec)
        ),
    )
    asyncio.run(settings_mod.discover_domain_models(repo))

    with pytest.raises(ValueError, match="does not support"):
        settings_mod.update_agent_settings(repo, "agy", model="gemini-pro-orchestrator", effort="max")
    with pytest.raises(ValueError):
        settings_mod.update_agent_settings(repo, "agy", model="gemini-4-carbon", effort="xhigh")
    # Blank effort on invalid legacy suffixed models still rejected against fresh base capability
    for invalid_legacy in ("gemini-4-carbon-xhigh", "gemini-pro-orchestrator-low"):
        with pytest.raises(ValueError):
            settings_mod.update_agent_settings(repo, "agy", model=invalid_legacy, effort="")
    # Catalog-first exact lookup exempts legitimate future models ending in -max
    res_future = settings_mod.update_agent_settings(repo, "agy", model="custom-futuristic-max", effort="low")
    assert res_future["configured_model"] == "custom-futuristic-max"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --offline pytest tests/test_queries.py::test_prepare_domain_config_shares_containment_and_loads_config tests/test_settings.py -v --basetemp C:\tmp\rika-bt2`
Expected: FAIL (`prepare_domain_config`, `read_cached_domain_models`, `compute_binary_cache_key`, capability guards missing).

- [ ] **Step 3: Implement `queries.prepare_domain_config()` and `settings.py` cache + validation**

1. **`src/rika/queries.py`**:
   - Promote `_prepare_room_access` domain/config boilerplate cleanly: define `prepare_domain_config(repo_root: Path) -> tuple[Path, Path, Path, Path, RikaConfig]` returning `(resolved_repo_root, rika_dir, real_rika, db_path, cfg)` via `_prepare_db_access(repo_root)` + `load_optional_config(rika_dir, real_rika=real_rika)`; update `_prepare_room_access()` to call it; add `"prepare_domain_config"` to `__all__`.
2. **`src/rika/settings.py`**:
   - Define `_MODEL_CACHE_TTL_SEC = 86400`, `_MODEL_CACHE_LOCK = threading.Lock()`, and `DiscoveryFingerprint = tuple[tuple[str, str, str, tuple[str, ...]], ...]`.
   - `compute_binary_cache_key(adapter: str, prefix: list[str]) -> str`: SHA-256 hex digest of `json.dumps([adapter.strip().lower(), [os.path.normcase(os.path.realpath(tok)) for tok in prefix]])`.
   - `compute_discovery_fingerprint(cfg: RikaConfig) -> DiscoveryFingerprint`: returns `tuple((name, prof.adapter, prof.binary, tuple(resolve_adapter_binary(prof) or ())) for name, prof in cfg.agents.items())`.
   - Helper `_lock_cache_file(lock_path: Path)` (context manager validating `assert_contained_dir(cache_dir, cache_root, missing_is_ok=False)` and `assert_contained_file(lock_path, cache_dir, missing_is_ok=True)`): on Windows (`sys.platform == "win32"`), opens/creates the lock file (`"a+b"`), writes `b"\x00"` + `flush()` if empty, calls `fh.seek(0)` before acquiring `msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)` (with bounded sharing-violation retry), and calls `fh.seek(0)` + `msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)` in `finally` before close; on POSIX, uses `fcntl.flock(fh.fileno(), fcntl.LOCK_EX)` / `fcntl.LOCK_UN`.
   - Read helper `_load_model_cache_entries(cfg: RikaConfig) -> tuple[DiscoveryFingerprint, dict[str, Any] | None, bool, float | None]` (called by both `read_cached_domain_models(repo_root)` after `prepare_domain_config(repo_root)` AND `update_agent_settings(...)` inside its active lease without re-reading `.rika/config.toml` or opening SQLite):
     - Computes `fp = compute_discovery_fingerprint(cfg)`.
     - Validates cache directory containment via `assert_contained_dir(cache_dir, cache_root, missing_is_ok=True)` **without** creating directories (`None` -> `(fp, None, False, None)`).
     - Reads JSON via `queries.read_contained_text(cache_file, real_cache_dir, missing_is_ok=True, redact=False)`. Always re-raises `SymlinkEscapeError` and `ForbiddenPathError` **before** fail-open `except (OSError, ValueError, json.JSONDecodeError, ValidationError, InvalidQueryParamError): return (fp, None, False, None)`.
     - For each configured agent `(name, prof)` whose resolved `prefix` maps to `entries[key]`: validate entry `discovered_at` ISO timestamp and treat `age < 0` (future timestamp), `age >= 86400`, unparseable timestamps, or `OSError` when stat-ing `prefix[-1]` / `(binary_mtime_ns, binary_size)` mismatch as stale (`is_fresh = False`, `rem_ttl = 0.0`); sanitize each `ModelOption` (`_validate_discovered_model_id`, filter `supported_efforts` against `get_supported_efforts(prof.adapter)` normalizing non-empty lists reduced to `[]` back to `None` while preserving explicit `[]`, redact labels/detail/default_model, inject `agent_name=name`). Also expose per-agent freshness so `update_agent_settings()` distinguishes fresh vs stale cached entries cleanly.
     - If `0` agents matched -> `(fp, None, False, None)`. Else `stale = True` if any enabled agent's matched entry is stale OR any enabled agent with `resolve_adapter_binary(prof) is not None` is missing from matched entries. Compute `remaining_disk_ttl` from `min(cached_enabled_ttls)` when `cached_enabled_ttls` is non-empty, falling back to matched entries' TTLs (or `0.0`) otherwise, bounded `[0.0, float(_MODEL_CACHE_TTL_SEC)]`.
     - Public `read_cached_domain_models(repo_root: Path) -> tuple[DiscoveryFingerprint, dict[str, Any] | None, bool, float | None]` calls `_, _, _, _, cfg = queries.prepare_domain_config(repo_root)` and delegates to `_load_model_cache_entries(cfg)`.
   - Update `discover_domain_models(repo_root: Path)`:
     - Uses `queries.prepare_domain_config(repo_root)`.
     - Builds dedup key `(prof.adapter.strip().lower(), compute_binary_cache_key(prof.adapter, prefix))` when `prefix` is resolved, else `(prof.adapter.strip().lower(), None, prof.binary)`, probes once per unique key under `try ... except (ValueError, OSError)`, fans out `result.model_copy(update={"agent_name": name})` per agent, and writes resolved `available=True` entries into `model_cache.json` via `_MODEL_CACHE_LOCK` + `.model_cache.lock` read-merge-write + `atomic_write_text`.
   - Update `update_agent_settings()`:
     - Never spawns subprocesses. Calls fail-open cache reader inside `.rika` lease (or reads fresh catalog map `{entry_key: (models_list, is_fresh)}`):
       1. If fresh catalog present and `opt.id == updated_profile.model` matches: validate non-empty `updated_profile.effort` against `opt.supported_efforts` when `opt.supported_efforts is not None`.
       2. Else if `updated_profile.adapter.strip().lower() == "agy"`: extract `suffix_info = extract_agy_model_effort_suffix(updated_profile.model)`:
          - Always reject `updated_profile.effort and updated_profile.effort != implied_tier` even on missing/empty/stale cache.
          - If fresh catalog has `base_opt` matching `base_id` with `base_opt.supported_efforts is not None`, reject `implied_tier not in base_opt.supported_efforts` even when `updated_profile.effort == ""`.

- [ ] **Step 4: Run targeted & regression tests**

Run: `uv run --offline pytest tests/test_queries.py tests/test_settings.py -v -W error --basetemp C:\tmp\rika-bt2`
Expected: PASS (`0` warnings; verify `tests/test_settings.py:71, 81, 197` pass cleanly).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/queries.py src/rika/settings.py tests/test_queries.py tests/test_settings.py
git commit -m "feat: add out-of-tree disk model cache, probe dedup, and per-model save validation"
```

---

### Task 3: Structured `StreamEvent` Telemetry, Verified Adapter Parsers & Sequential Bake-Off Lifecycle Events

**Files:**
- Modify: `src/rika/adapters/base.py:12-16,92-100,150-160,470-505`
- Modify: `src/rika/adapters/__init__.py:1-54`
- Modify: `src/rika/adapters/agy.py:21-93`
- Modify: `src/rika/adapters/codex.py:21-83`
- Modify: `src/rika/adapters/claude.py:20-75`
- Modify: `src/rika/bakeoff.py:710-945`
- Test: `tests/test_adapters.py`, `tests/test_bakeoff.py`

**Interfaces:**
- Consumes: `blackboard.redact_secrets`, existing `CliAdapterBase.run_turn()`, `TurnOutputParser`, `bakeoff._run_tracked_turn`, `bakeoff._run_verification_checks`
- Produces:
  - `rika.adapters.base.ActivityState = Literal["idle", "thinking", "reading", "coding", "testing", "validating", "waiting", "retrying", "cooldown", "done", "error"]`
  - `StreamEvent`: optional `activity: ActivityState | None = None`, `detail: str | None = None`, `sub_activity: str | None = None` (`detail` redacted then bounded `[:120]`, `sub_activity` redacted then bounded `[:32]`)
  - `append_stream_event(stream_log_path: Path, event: StreamEvent, on_event: Callable[[StreamEvent], None] | None = None) -> None` (also re-exported from `rika.adapters`)
  - `_AgyTurnParser.on_stdout_events(line: str, *, mode: Literal["READ_ONLY", "WORKTREE_WRITE"]) -> list[tuple[Literal["stdout", "stderr", "status", "tool"], str, ActivityState | None, str | None, str | None]]` (and same signature on `_CodexTurnParser`, `_ClaudeTurnParser`)

- [ ] **Step 1: Write failing tests for `StreamEvent` redaction/truncation, adapter JSON telemetry mappings, 2-tuple parser fallback, and sequential bakeoff events**

Add to `tests/test_adapters.py`:
```python
def test_stream_event_redacts_before_truncation_and_parsers_emit_verified_activities(
    tmp_path: Path,
) -> None:
    from rika.adapters import ActivityState, StreamEvent, append_stream_event
    from rika.adapters.agy import _AgyTurnParser
    from rika.adapters.claude import _ClaudeTurnParser
    from rika.adapters.codex import _CodexTurnParser

    ev = StreamEvent(
        agent_name="agy",
        kind="tool",
        text="read_file",
        timestamp="2026-12-16T00:00:00Z",
        activity="reading",
        detail=("x" * 115) + " sk-supersecret9999",
        sub_activity="cmd-" + ("y" * 40),
    )
    assert "sk-supersecret9999" not in (ev.detail or "")
    assert len(ev.detail or "") == 120
    assert len(ev.sub_activity or "") == 32

    log_path = tmp_path / "streams" / "b1_agy.ndjson"
    emitted: list[StreamEvent] = []
    append_stream_event(log_path, ev, on_event=emitted.append)
    assert len(emitted) == 1 and "b1_agy.ndjson" in str(log_path)
    assert json.loads(log_path.read_text(encoding="utf-8").strip())["activity"] == "reading"

    ap = _AgyTurnParser()
    assert ap.on_stdout_events(json.dumps({"event": "init", "conversation_id": "c1"}), mode="READ_ONLY")[0][2:] == ("thinking", "Session initialized", "init")
    assert ap.on_stdout_events(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file"}}), mode="READ_ONLY")[0][2:] == ("reading", "read_file", "read_file")
    assert ap.on_stdout_events(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file"}}), mode="WORKTREE_WRITE")[0][2:] == ("coding", "write_file", "edit")
    assert ap.on_stdout_events(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command"}}), mode="WORKTREE_WRITE")[0][2:] == ("testing", "run_command", "cmd")
    assert ap.on_stdout_events(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "hi"}}), mode="WORKTREE_WRITE")[0][2:] == ("coding", "Drafting output", None)
    assert ap.on_stdout_events(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}), mode="READ_ONLY")[0][2] == "done"

    cp = _CodexTurnParser(tmp_path / "c_raw.md")
    assert cp.on_stdout_events(json.dumps({"type": "turn.started"}), mode="READ_ONLY")[0][2] == "thinking"
    assert cp.on_stdout_events(json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}), mode="READ_ONLY")[0][2:] == ("reading", "command_execution", "exec")
    assert cp.on_stdout_events(json.dumps({"type": "item.started", "item": {"type": "command_execution"}}), mode="WORKTREE_WRITE")[0][2:] == ("testing", "command_execution", "exec")
    assert cp.on_stdout_events(json.dumps({"type": "turn.completed"}), mode="WORKTREE_WRITE")[0][2] == "done"

    clp = _ClaudeTurnParser()
    assert clp.on_stdout_events(json.dumps({"type": "assistant", "message": "hello"}), mode="READ_ONLY")[0][2] == "thinking"
    assert clp.on_stdout_events(json.dumps({"type": "result", "is_error": True, "result": "fail"}), mode="READ_ONLY")[0][2] == "error"
```

Also verify in `tests/test_adapters.py` that a custom parser defining ONLY legacy 2-tuple `on_stdout_line()` still works inside `CliAdapterBase.run_turn()`, and add `test_bakeoff_emits_sequential_lifecycle_telemetry` to `tests/test_bakeoff.py` asserting sequential lifecycle `StreamEvent` emission (`validating` for `bootstrap_cmd`, `coding` before turn, `validating` for diff/lint, `testing` for `test_cmd`, and `done`/`error`) in `stream_events` / `.ndjson`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run --offline pytest tests/test_adapters.py::test_stream_event_redacts_before_truncation_and_parsers_emit_verified_activities tests/test_bakeoff.py -k "telemetry or redacts_before_truncation" -v --basetemp C:\tmp\rika-bt3`
Expected: FAIL (`ImportError` on `ActivityState`/`append_stream_event` or missing `on_stdout_events`).

- [ ] **Step 3: Implement Task 3 across `adapters/` and `bakeoff.py`**

1. **`src/rika/adapters/base.py` & `__init__.py`**:
   - Define `ActivityState = Literal["idle", "thinking", "reading", "coding", "testing", "validating", "waiting", "retrying", "cooldown", "done", "error"]`.
   - Extend `StreamEvent(BaseModel)` with `activity: ActivityState | None = None`, `detail: str | None = None`, `sub_activity: str | None = None`. Add `@field_validator("detail", "sub_activity", mode="after")` using `redact_secrets(value.strip())` before truncating (`[:120]` for `detail`, `[:32]` for `sub_activity`), returning `None` if empty.
   - Extract `append_stream_event(stream_log_path: Path, event: StreamEvent, on_event: Callable[[StreamEvent], None] | None = None) -> None` (creating parent dirs, opening `"a"` UTF-8 LF, writing `event.model_dump_json() + "\n"`, flushing, invoking `on_event`), and reuse it from `CliAdapterBase.run_turn()` + export `ActivityState` and `append_stream_event` in `src/rika/adapters/__init__.py`.
   - In `CliAdapterBase.run_turn()`, check `getattr(parser, "on_stdout_events", None)` (calling with `mode=mode`) and fall back cleanly to `[(kind, text, None, None, None) for kind, text in parser.on_stdout_line(line)]` for legacy 2-tuple parsers.
2. **`src/rika/adapters/{agy,codex,claude}.py`**:
   - Implement `on_stdout_events(self, line: str, *, mode: Literal["READ_ONLY", "WORKTREE_WRITE"])` strictly matching `ADAPTER_NOTES.md` and Design Spec §5.3.2 (including `item.started` + `item.completed` in `_CodexTurnParser`). Delegate existing `on_stdout_line(self, line)` to `[(k, t) for k, t, _, _, _ in self.on_stdout_events(line, mode="READ_ONLY")]`.
3. **`src/rika/bakeoff.py`**:
   - Thread `on_event` into `_run_verification_checks(..., stream_log_path=candidate.stream_log_path, agent_name=candidate.agent_name, on_event=on_event)`.
   - Call `append_stream_event(candidate.stream_log_path, StreamEvent(...), on_event=on_event)` strictly *before* `_run_tracked_turn` (`bootstrap_cmd` start/fail -> `validating`/`error`, authoring start -> `coding`) and *after* `_run_tracked_turn` finishes (`diff` -> `validating`, `lint_cmd` -> `validating`, `test_cmd` -> `testing`, final -> `done` or `error`), never concurrently during `run_turn()`.

- [ ] **Step 4: Run targeted & regression tests**

Run: `uv run --offline pytest tests/test_adapters.py tests/test_bakeoff.py -v -W error --basetemp C:\tmp\rika-bt3`
Expected: PASS (`0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/adapters/__init__.py src/rika/adapters/base.py src/rika/adapters/agy.py src/rika/adapters/codex.py src/rika/adapters/claude.py src/rika/bakeoff.py tests/test_adapters.py tests/test_bakeoff.py
git commit -m "feat: add structured StreamEvent telemetry and sequential bakeoff lifecycle events"
```

---

### Task 4: Read-Only `is_running` Projection, Disk-Backed `/api/models/discover` & Replay-Safe SSE Stream

**Files:**
- Modify: `src/rika/db.py:639-655`
- Modify: `src/rika/queries.py:17,580-645`
- Modify: `src/rika/ui_server.py:444-532,670-690,764-835,921-959`
- Test: `tests/test_queries.py:834-855`, `tests/test_ui_server.py:1645-1840`

**Interfaces:**
- Consumes: Tasks 1–3 (`queries.prepare_domain_config`, `settings.DiscoveryFingerprint`, `settings._MODEL_CACHE_TTL_SEC`, `settings.compute_discovery_fingerprint`, `settings.read_cached_domain_models`, `settings.discover_domain_models`, `fs_safety.is_link_or_junction`, `db._is_process_alive`; `/api/council` delegates placeholder checks to Task 1's `orchestrator.run_council`)
- Produces:
  - `db._ReadQueryMixin.list_active_processes(room_id: str = "default") -> list[dict[str, Any]]`
  - `queries.collect_room_state()` adding `is_running: bool` and `active_command: str | None` on each `agents[*]` entry (`read_room_summary()` and `read_hot_context()` unchanged)
  - `ui_server`: `_redact_stream_line(raw_line: str, *, replay: bool = False) -> str`, `_read_new_stream_lines(..., replay: bool = False, staging_root: Path | None = None) -> list[str]`, TTL-capped 3-tuple `cached_discovery` (`(fp, payload, expires_monotonic)`), and disk-cache-backed `discover_models_endpoint`

- [ ] **Step 1: Update `tests/test_queries.py:838-855` contract split and write failing tests in `tests/test_queries.py` and `tests/test_ui_server.py`**

1. In `tests/test_queries.py` (`lines 852-854`), split the assertion cleanly so `summary` (`read_room_summary`) and `hot` (`read_hot_context`) assert `expected_agent_keys` (12 keys unchanged) while `state` (`collect_room_state`) asserts `expected_agent_keys | {"is_running", "active_command"}`. Add a new test:
```python
def test_collect_room_state_projects_live_active_processes_and_ignores_dead_pids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.queries as queries_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    live_pid = os.getpid()
    db.register_process(live_pid, None, None, "agy.exe", "agy", "council", round_no=1)
    db.register_process(999999, None, None, "codex.exe", "codex", "council", round_no=1)
    monkeypatch.setattr(queries_mod, "_is_process_alive", lambda pid, ct: pid == live_pid)

    state = collect_room_state(repo)
    by_name = {a["name"]: a for a in state["agents"]}
    assert by_name["agy"]["is_running"] is True
    assert by_name["agy"]["active_command"] == "council"
    assert by_name["codex"]["is_running"] is False
    assert by_name["codex"]["active_command"] is None
    assert all("is_running" not in a for a in read_room_summary(repo)["agents"])
    assert all("is_running" not in a for a in read_hot_context(repo)["agents"])
```

2. In `tests/test_ui_server.py`, add an `autouse=True` `LOCALAPPDATA`/`XDG_CACHE_HOME` isolation fixture (`tmp_path / "_rika_cache"`) and add failing tests:
   - `test_discover_models_disk_cache_survives_restart_and_ttl_caps_swr`: populate `model_cache.json` via one `create_ui_app`, create a brand-new `create_ui_app` (`app2`) with a fresh probe counter, verify `{cache_only: true}` hits with `0` subprocesses, `{refresh: false}` hits with `0` subprocesses when fresh, stale entries return `cached: True, stale: True`, and disk-promoted TTL does not extend beyond remaining disk TTL.
   - `test_stream_redaction_type_guards_and_replay_ordering`: verify `_redact_stream_line()` redacts secrets in `detail`/`sub_activity` before truncation, drops/ignores non-string `activity`/`detail`/`sub_activity`, sorts `.ndjson` files by `(st_mtime, name)`, tags `GET /api/stream?once=1` lines `"replay": True`, and tags subsequent appended lines on a live connection `"replay": False`.
   - `test_stream_endpoint_handles_symlinked_streams_dir_and_files_safely`: verify `_read_new_stream_lines()` clears `offsets`/`partials` and returns `[]` cleanly when `streams_dir` is a symlink/junction (skipping any symlinked `.ndjson` files cleanly).
   - Verify `POST /api/council` with empty body on a freshly initialized repo (`.rika/BRIEF.md == "# Brief\n\n"`) returns `400`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run --offline pytest tests/test_queries.py -k "active_processes or expected_agent_keys" tests/test_ui_server.py -k "disk_cache_survives or type_guards_and_replay or symlinked_streams_dir" -v --basetemp C:\tmp\rika-bt4`
Expected: FAIL (`is_running` missing, no `list_active_processes`, `discover_models_endpoint` ignores disk cache, no `"replay"` field).

- [ ] **Step 3: Implement Task 4 in `db.py`, `queries.py`, and `ui_server.py`**

1. **`src/rika/db.py`**: Add `list_active_processes(self, room_id: str = "default") -> list[dict[str, Any]]` on `_ReadQueryMixin` executing `SELECT pid, process_create_time, agent_name, command, started_at FROM active_processes WHERE room_id = ? ORDER BY started_at DESC, pid DESC`.
2. **`src/rika/queries.py`**: Import `_is_process_alive` from `rika.db`. Inside `collect_room_state()`'s existing `with ReadOnlyDatabase(db_path).snapshot() as ro_db:` block, query `ro_db.list_active_processes()`, keep the newest entry per `agent_name` passing `_is_process_alive(int(row["pid"]), row["process_create_time"])`, and attach `is_running: bool` and `active_command: str | None` onto each `summary["agents"]` item (`read_room_summary` and `read_hot_context` untouched).
3. **`src/rika/ui_server.py`**:
   - `_current_discovery_fingerprint()` reuses `queries.prepare_domain_config(resolved_repo)` + `settings.compute_discovery_fingerprint(cfg)`.
   - `cached_discovery` in `create_ui_app`: store `tuple[settings.DiscoveryFingerprint, dict[str, Any], float] | None = None` (`(fp, payload, expires_monotonic)`).
   - `cache_only=True`: check fresh in-memory cache (`entry[0] == current_fp and time.monotonic() < entry[2]`) -> return `{**entry[1], "cached": True, "stale": False}`; else call `await anyio.to_thread.run_sync(settings.read_cached_domain_models, resolved_repo)`: full miss -> exact `{"cached": False, "discovered_at": None, "agents": None}`; disk hit -> if `not is_stale and rem_ttl and rem_ttl > 0`, promote to `cached_discovery` **only when** `cached_discovery is None or cached_discovery[0] != fp_disk or time.monotonic() >= cached_discovery[2]` (so lock-free `cache_only` never clobbers a concurrent `refresh=True` write), capped by `min(float(settings._MODEL_CACHE_TTL_SEC), rem_ttl)`, and return `{**disk_payload, "cached": True, "stale": is_stale}`.
   - `refresh=False` (under `discovery_lock`): check fresh memory -> else check `read_cached_domain_models`: if hit and `not is_stale`, promote (capped by `rem_ttl`) and return `{**disk_payload, "cached": True, "stale": False}`; else probe `settings.discover_domain_models(resolved_repo)`, verify TOCTOU `fp_probed == fp_after`, store `expires_monotonic = time.monotonic() + float(settings._MODEL_CACHE_TTL_SEC)`, return `{**fresh_payload, "cached": False, "stale": False}`. `refresh=True` probes live and returns `cached: False, stale: False`.
   - `_redact_stream_line(raw_line: str, *, replay: bool = False) -> str`: check `isinstance` strings for `activity`, `detail`, `sub_activity`, redact via `redact_secrets()` before truncating (`detail[:120]`, `sub_activity[:32]`), drop non-string optional telemetry keys safely, and always set `"replay": bool(replay)` on all serialized dicts (including non-JSON fallback dicts).
   - `_read_new_stream_lines(streams_dir: Path, offsets: dict[Path, int], partials: dict[Path, bytes], flush_partials: bool, *, replay: bool = False, staging_root: Path | None = None) -> list[str]`: check `is_link_or_junction(streams_dir)` (imported from `rika.fs_safety`) and normalized `os.path.normcase` containment under `os.path.realpath(staging_root)` (if given); on violation/missing, clear `offsets`/`partials` and return `[]`; enumerate `streams_dir.glob("*.ndjson")` skipping `is_link_or_junction(p)` / symlinks / uncontained paths, wrapping `p.stat()` in `try/except OSError: continue`, sorting ascending by `(stat.st_mtime, p.name)`; pass `replay=replay` into `_redact_stream_line()`. In `stream_endpoint` (import `functools`, since `anyio.to_thread.run_sync` takes positional args only), resolve `staging_root = get_staging_root(resolved_repo)`, `streams_dir = staging_root / "streams"`, and pass `functools.partial(_read_new_stream_lines, streams_dir, offsets, partials, once_mode, replay=True, staging_root=staging_root)` on connect (`ui_server.py:784`) and `functools.partial(_read_new_stream_lines, streams_dir, offsets, partials, False, replay=False, staging_root=staging_root)` on live tailing reads (`ui_server.py:808`).

- [ ] **Step 4: Run targeted & regression tests**

Run: `uv run --offline pytest tests/test_queries.py tests/test_ui_server.py tests/test_mcp_server.py -v -W error --basetemp C:\tmp\rika-bt4`
Expected: PASS (`0` warnings).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/db.py src/rika/queries.py src/rika/ui_server.py tests/test_queries.py tests/test_ui_server.py
git commit -m "feat: add is_running projection, disk-backed discovery endpoint, and replay-safe SSE stream"
```

---

### Task 5: Stage-First Cyber-Dojo Web Studio (`index.html`, `styles.css`, `app.js`) & Static/Node VM Verification

**Files:**
- Modify: `src/rika/static/index.html`
- Modify: `src/rika/static/styles.css`
- Modify: `src/rika/static/app.js`
- Modify: `tests/test_ui_static.py:131-365,738-875,1161-1361`

**Interfaces:**
- Consumes: all API & SSE endpoints from Task 4 (`/api/state`, `/api/stream`, `/api/models/discover`, `/api/agents/{name}`, `/api/{council,critique,retry,lock,bakeoff,clean}`, `/api/artifacts/...`, `/api/worktrees/.../diff`)
- Produces: complete zero-build Cyber-Dojo UI preserving all 43 contract DOM IDs, strict CSP compliance, accessible tabs + Pause Motion toggle, and migrated Node VM contract tests across all 3 harnesses in `tests/test_ui_static.py`.

- [ ] **Step 1: Update & expand Node `vm` test harnesses and assertions in `tests/test_ui_static.py`**

Update `tests/test_ui_static.py` first (`Red` phase):
1. Expand `_NODE_MAKE_ELEMENT_JS` (`lines 131-230`):
   - Maintain `parentNode: null` in `appendChild`/`removeChild`, sync `data-*` attributes into `dataset` inside `setAttribute` (deleting on `removeAttribute`), and implement `focus()`, `closest(sel)` (supporting `.cls` class, `#id`, and tag ancestor walk via `parentNode`), `contains(target)` (walking `parentNode`), and `getBoundingClientRect()` returning `{left: 0, right: 200, top: 0, bottom: 32, width: 200, height: 32}`.
   - Update `dispatchEvent(type, ev = {})` so passed event object includes `{ preventDefault() {}, stopPropagation() { stopped = true; }, target: el, ...ev }` and bubbles to `parentNode` / `docListeners[type]` only if `!stopped` (so option-click tests genuinely prove `event.stopPropagation()` before detaching option nodes never closes `.agent-popover`).
2. Expand `document` and `window` mocks across **all three** Node VM harnesses (`lines 251-365`, `437-668`, `964-1137`):
   - Add `"motion-toggle-btn"`, `"model-cache-badge"`, `"cyber-dojo-stage"`, `"sse-console-details"`, `"brief-content"`, `tab-*` buttons, and `panel-*` IDs to `elements` map as needed while keeping `.stack-list`, `.list-item-meta`, `#agent-list` (with each `<li class="agent-pill">` owning `.list-item-meta`, `.agent-discovery-detail`, `Configure` button, and anchored `.agent-popover`), `#decisions-md-view`, and all 43 preserved IDs cleanly populated.
   - Add `createElementNS(ns, tag) { return makeElement(tag); }`, `document.body = makeElement("body")`, update `document.querySelectorAll` to return ARIA tab elements alongside `button[data-action]` when queried, and add `window: { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 }` into `context`.
3. Migrate the two Wave 5 `<datalist>`/`.agent-editor` sections (`lines 763-864`, `1191-1352`) AND add `test_app_js_cyber_dojo_popover_effort_guard_swr_and_stage_reconciliation()` to assert all Wave 6 behaviors:
   - Anchored `.agent-popover` open/close (`Configure` -> `Close`, `Escape` closing dropdown first then popover, outside-click ignored while `savingAgents[name]` is true, option click calling `event.stopPropagation()` before closing dropdown so Configure stays open!).
   - Searchable grouped Model Picker ordering (`Default`, `Orchestrator`, `Claude`, `Gemini`, `Codex`, `Other` — e.g. `gemini-pro-orchestrator` lands in `Orchestrator`), custom model fallback option, legacy suffixed `agy` `configured_model` normalization.
   - Per-model Effort Guard: choosing `gemini-pro-orchestrator` (`supported_efforts: []`) immediately clears `effortSelect.value = ""` and disables `<select>` (`disabled === true`); choosing a model with non-empty `supported_efforts` omitting current draft clears `effortSelect.value = ""` while keeping `<select>` enabled (`disabled === false`).
   - Background SWR separation: stale cached response fires background `{refresh: false}`, manual `#detect-models-btn` stays enabled and clickable, and manual `refresh: true` wins over earlier SWR response via monotonic `discoverySeq`.
   - Placeholder `BRIEF.md` guard (`# Brief\n\n` displays `"No brief loaded."`, awaits `fetchState()` re-check, blocks empty council submit cleanly with feedback banner).
   - Replay-safe SSE stage telemetry + `is_running`-aware 1 Hz snapshot settling + `#motion-toggle-btn` (`body.motion-paused` toggle, no `aria-pressed`) + ARIA tab switching preserving `#inspector-output` + 1 Hz in-place draft preservation across SSE updates.

- [ ] **Step 2: Run `tests/test_ui_static.py` to verify new checks fail**

Run: `uv run --offline pytest tests/test_ui_static.py -v --basetemp C:\tmp\rika-bt5`
Expected: FAIL on missing Wave 6 UI components (`agent-popover`, searchable picker, Pause Motion, stage cards, etc.).

- [ ] **Step 3: Rebuild `src/rika/static/index.html`, `src/rika/static/styles.css`, and `src/rika/static/app.js`**

1. **`src/rika/static/index.html`**:
   - Keep `<title>Rika Domain</title>`, `Rika Domain`, `Domain State`, `#detect-models-btn`, `<link rel="stylesheet" href="/static/styles.css" />`, `<script src="/static/app.js" defer></script>`, zero inline `style=` / `on*=` / `<style>` / inline `<script>`.
   - Structure **Layout 1 (Stage-First Cockpit)**:
     - Topbar: `#room-name-badge`, compact `Domain State` strip (`#room-phase`, `#room-status`, `#room-round`, `#room-decisions-rev`, `#room-quorum`), `#sse-badge`, `#heartbeat-meta`, `<button id="motion-toggle-btn" type="button">Pause Motion</button>` (no `aria-pressed`), `<button id="refresh-state-btn" type="button">Refresh</button>`.
     - Agent Pill Strip: `Agent Roster` + `#detect-models-btn` + `#model-cache-badge` + `<ul id="agent-list" class="stack-list agent-pill-strip"></ul>` (where each rendered `<li class="agent-pill">` retains `.list-item-meta`, `.agent-discovery-detail`, the `Configure` button, and its anchored `<div class="agent-popover hidden">` child).
     - Above-the-Fold Task Composer & Phase Command Strip: `#council-form` (`Task prompt` label for `#council-task`), `#critique-form`, `#retry-form`, `#bakeoff-form`, `#clean-form`.
     - Hero Style A Cyber-Dojo Stage: `<section id="cyber-dojo-stage" class="cyber-dojo-stage"></section>` + `<details id="sse-console-details">` collapsed by default wrapping `<div id="sse-stream-feed" class="stream-feed"></div>` and `#clear-stream-btn`.
     - Tabbed Workspace (`role="tablist"` with 5 tabs: **Artifacts**, **Bake-Off**, **Decisions** containing `#decisions-list`, `.decisions-md-view` `#decisions-md-view`, `#toggle-decisions-view-btn`, `#lock-form`, **History** containing `#rounds-list` + `#events-list`, **Brief** containing `#brief-content`, toggled cleanly via `.hidden` without detaching DOM nodes) beside/above persistent shared Inspector (`#inspector-title`, `#inspector-output`, `#inspector-clear-btn`).
     - Verify every single one of the 43 preserved DOM IDs from Spec §5.5.2 is present.
2. **`src/rika/static/styles.css`**:
   - Dark Cyber-Dojo studio palette, crisp borders, glowing active conduits (`desktop >=900px`), responsive stage cards (`>=12px` mobile ticker/meta text on `390x844`), anchored `.agent-popover` + `.popover-align-end` + `@media (max-width: 640px)` sheet, SVG orbital keyframes strictly inside `@media (prefers-reduced-motion: no-preference)`, `body.motion-paused .rika-anim { animation-play-state: paused; }`.
   - Keep `.stack-list`, `.agent-popover`, `.tab-panel`, `.decisions-md-view` (never an `#decisions-md-view` ID selector for `display:`), and `@media` `display:` overrides strictly at `<= (0,1,0)` specificity **before** the final `.hidden { display: none; }` rule (preserving `test_hidden_utility_rule_follows_all_display_declarations`). Also include `"grid"` for `test_static_ui_served_over_authenticated_asgi`.
3. **`src/rika/static/app.js`**:
   - Zero forbidden DOM/CSP patterns (`innerHTML`, `element.style.*`, etc.). Guard optional DOM APIs cleanly for Node `vm`.
   - Maintain per-agent in-place reconciliation (`openEditors`, `editorDrafts`, `savingAgents`, open model dropdown & search filter), `swrInFlight` + `discoverySeq` separated from manual `discoverInFlight`, grouped Searchable Model Picker (`Default > Orchestrator > Claude > Gemini > Codex > Other`) with `event.stopPropagation()` before option DOM cleanup, Effort Guard (disable on `[]`, clear+enable when non-empty omits draft), legacy suffixed `agy` UI normalization (when `agent.adapter === "agy"`, `configured_model` has no exact `opt.id` match in `discoveredModels[name]`, and matches `/^(.+)-(none|low|medium|high|xhigh|max)$/i` whose `base_id` exists in `discoveredModels[name]`, normalize draft to `(base_id, configured_effort || implied_tier)` then apply Effort Guard), `Escape` layered close + focus restore, `deriveStageModel(snapshot, liveActivity)` driving crisp HTML+SVG Mecha-Orb stage cards, replay-safe `replay: true` filtering, `is_running`-aware 1 Hz snapshot settling (`done`/`error`/`cooldown`/`idle` when stopped), placeholder `BRIEF.md` guard with `fetchState()` re-check, Pause Motion button toggle, and ARIA tabs.

- [ ] **Step 4: Run `tests/test_ui_static.py` and `tests/test_ui_server.py`**

Run: `uv run --offline pytest tests/test_ui_static.py tests/test_ui_server.py -v -W error --basetemp C:\tmp\rika-bt5`
Expected: PASS (`0` warnings across all CSP, `.hidden`, ASGI static, and Node `vm` tests).

- [ ] **Step 5: Commit**

```powershell
git add src/rika/static/index.html src/rika/static/styles.css src/rika/static/app.js tests/test_ui_static.py
git commit -m "feat: build Stage-First Cyber-Dojo Web Studio with searchable picker and SVG Mecha-Orbs"
```

---

### Task 6: Packaging, Live Chrome DevTools E2E & Wave 6 Exit Gates

**Files:**
- Create: `docs/designs/2026-12-16_WAVE6_DRIFT_REPORT.md`
- Modify: `docs/CHECKPOINTS.md`
- Verify: built `.whl`, CI env CLI tests, live `rika ui` via `browser` subagent, `sonarqube` MCP, `superpowers:requesting-code-review`

- [ ] **Step 1: Verify offline lockfile, wheel build, and full `-W error` test suite**

Run in PowerShell 5.1 (never `&&`/`||`, external scratch dirs):
```powershell
uv lock --check --offline; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue C:\tmp\rika-wheel-w6
uv build --wheel --offline --out-dir C:\tmp\rika-wheel-w6; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --offline python -c "import zipfile, pathlib; w = next(pathlib.Path(r'C:\tmp\rika-wheel-w6').glob('*.whl')); names = zipfile.ZipFile(w).namelist(); print(len(names), [n for n in names if 'static/' in n]); assert all('rika/static/' + f in names for f in ('index.html', 'styles.css', 'app.js'))"
$env:FORCE_COLOR='1'; $env:GITHUB_ACTIONS='true'; uv run --offline pytest tests/test_cli.py -v -W error --basetemp C:\tmp\rika-bt-ci; Remove-Item Env:FORCE_COLOR,Env:GITHUB_ACTIONS
uv run --offline pytest -v -W error --basetemp C:\tmp\rika-bt6
```
Expected: All commands exit `0` (`0` warnings, `0` skips, static assets verified inside built wheel).

- [ ] **Step 2: Live Chrome DevTools `browser` E2E verification (`1280x800` desktop + `390x844` mobile)**

1. Create a disposable scratch git repo under `C:\tmp\rika-e2e-w6`, run `rika init`, start `rika ui --port 0` as a daemon outside the sandbox (`BypassSandbox: true`, `IsDaemon: true`), and delegate to `browser` subagent to open the `/auth?token=...` URL and test:
   - Desktop (`1280x800`): Task Composer above the fold, compact Agent Pills + `Detect Models` (verify instant warm load + live cache badge), anchored Model Picker Popover searching & selecting `gemini-pro-orchestrator` -> Effort `<select>` disabled `"CLI auto only"`, Pause Motion toggle (`body.motion-paused`), placeholder `# Brief\n\n` rejection banner, Stage cards updating live on mock/SSE state, raw SSE `<details>` collapsed by default, ARIA tab switching + persistent Inspector output, and `0` console/page/CSP errors.
   - Mobile (`390x844`): readable `>=12px` ticker/stage labels, `.agent-popover` mobile sheet fits cleanly without viewport clipping.
2. Kill the daemon task cleanly and delete `C:\tmp\rika-e2e-w6` + `C:\tmp\rika-wheel-w6`.

- [ ] **Step 3: Mandatory Release Gates (`/egm:egm-drift-report`, `sonarqube` MCP, `superpowers:requesting-code-review`, `docs/CHECKPOINTS.md`)**

1. Run `/egm:egm-drift-report` comparing `docs/designs/` + Wave 6 spec against the implemented code and save `docs/designs/2026-12-16_WAVE6_DRIFT_REPORT.md` (`0` Blockers, `0` Majors).
2. Run `sonarqube` MCP checks (per `AGENTS.md` fallback rule if local `sonar` CLI hits Windows sandbox `Access is denied`).
3. Run `superpowers:requesting-code-review` across the full Wave 6 branch diff (`main..HEAD`), resolving all Critical/Important findings and re-running the full `-W error` suite after the final edit.
4. Update [docs/CHECKPOINTS.md](../../CHECKPOINTS.md) with the Wave 6 Exit Gate & Drift Report Ledger row, refresh global install (`uv tool install --offline --force .`) if ready, commit cleanly, and draft the Wave 7 (**Track B** Lead Orchestrator & Bounded Swarms) plan prompt/next step if requested.

```powershell
git add docs/designs/2026-12-16_WAVE6_DRIFT_REPORT.md docs/CHECKPOINTS.md
git commit -m "docs: record Wave 6 drift report, E2E verification, and checkpoint gates"
```
