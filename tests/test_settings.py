"""Tests for Rika Layer 1 agent settings and model discovery service."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from rika.adapters import AgentDiscoveryResult, ModelOption
from rika.blackboard import init_blackboard
from rika.config import AgentProfileConfig, load_config, save_config
from rika.db import Database, LeaseError
from rika.queries import ForbiddenPathError


@pytest.fixture(autouse=True)
def _isolate_model_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "_rika_cache"
    monkeypatch.setenv("LOCALAPPDATA", str(cache_root))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))


def test_update_agent_settings_noop_preserves_comments_and_change_heals_state(
    tmp_path: Path,
) -> None:
    from rika.settings import (
        compute_discovery_fingerprint,
        discover_domain_models,
        update_agent_settings,
    )

    repo = tmp_path / "repo"
    init_blackboard(repo)
    cfg_path = repo / ".rika" / "config.toml"
    cfg_path.write_text("# user comment\n" + cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("seed", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy",
            "READY",
            lease_token=tok,
            reported_model="m1",
            configured_model="other",
            configured_effort="",
        )
        db.upsert_session(
            "agy",
            "s1",
            1,
            2,
            0,
            str(repo),
            "OK",
            "2026-12-15T00:00:00Z",
            lease_token=tok,
            model="other",
            effort="",
        )

    # No-op save keeps TOML comments while still healing mismatched SQLite provenance/session.
    res_noop = update_agent_settings(repo, "agy", model=None)
    assert "# user comment" in cfg_path.read_text(encoding="utf-8")
    assert res_noop == {
        "agent_name": "agy",
        "adapter": "agy",
        "enabled": True,
        "configured_model": None,
        "configured_effort": None,
        "session_archived": True,
    }
    assert db.get_agent_health("agy")["reported_model"] is None
    assert db.get_active_session("agy") is None

    # Fingerprint invariant across model/effort/enabled edits; sensitive to adapter/binary changes.
    fp_before = compute_discovery_fingerprint(load_config(repo / ".rika"))
    res_changed = update_agent_settings(
        repo, "agy", enabled=False, model="gemini-4-carbon-low", effort="low"
    )
    assert res_changed == {
        "agent_name": "agy",
        "adapter": "agy",
        "enabled": False,
        "configured_model": "gemini-4-carbon-low",
        "configured_effort": "low",
        "session_archived": False,
    }
    assert compute_discovery_fingerprint(load_config(repo / ".rika")) == fp_before
    update_agent_settings(repo, "codex", enabled=False)
    update_agent_settings(repo, "claude", enabled=False)
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", enabled=None)
    with pytest.raises(KeyError):
        update_agent_settings(repo, "missing", enabled=False)

    # Unknown adapter in discover_domain_models degrades to available=False instead of raising.
    cfg = load_config(repo / ".rika")
    cfg.agents["broken"] = AgentProfileConfig(adapter="nonexistent")
    save_config(repo / ".rika", cfg)
    fp_broken, payload = asyncio.run(discover_domain_models(repo))
    assert fp_broken != fp_before
    assert payload["discovered_at"]
    assert payload["agents"]["broken"]["available"] is False
    assert payload["agents"]["broken"]["detail"]


def test_update_agent_settings_rejects_leased_room_and_invalid_inputs(tmp_path: Path) -> None:
    from rika.settings import update_agent_settings

    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")

    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy")
    with pytest.raises(ValueError):
        update_agent_settings(repo, "../bad", enabled=False)
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", enabled="true")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", model=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", effort=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", model="-bad-flag")
    with pytest.raises(ValueError):
        update_agent_settings(repo, "agy", effort="minimal")

    with db.lease_session("busy", os.getpid(), None):
        with pytest.raises(LeaseError):
            update_agent_settings(repo, "agy", enabled=False)


def test_update_agent_settings_save_config_failure_leaves_sqlite_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    db = Database(repo / ".rika" / "state.sqlite")
    with db.lease_session("seed", os.getpid(), None) as tok:
        db.set_agent_health(
            "agy",
            "READY",
            lease_token=tok,
            reported_model="gemini-4-carbon-low",
            configured_model="",
            configured_effort="",
        )
        db.upsert_session(
            "agy",
            "s1",
            1,
            2,
            0,
            str(repo),
            "OK",
            "2026-12-15T00:00:00Z",
            lease_token=tok,
            model="",
            effort="",
        )

    call_order: list[str] = []
    orig_verify = Database.verify_lease_held

    def _spy_verify(self: Database, lease_token: str, room_id: str = "default") -> None:
        call_order.append("verify_lease_held")
        orig_verify(self, lease_token, room_id=room_id)

    def _failing_save(rika_dir: Path, cfg: object) -> Path:
        del rika_dir, cfg
        call_order.append("save_config")
        raise OSError("disk full")

    monkeypatch.setattr(Database, "verify_lease_held", _spy_verify)
    monkeypatch.setattr(settings_mod, "save_config", _failing_save)

    with pytest.raises(OSError, match="disk full"):
        settings_mod.update_agent_settings(repo, "agy", model="gemini-4-carbon-low")

    assert call_order == ["verify_lease_held", "save_config"]
    assert db.get_agent_health("agy")["reported_model"] == "gemini-4-carbon-low"
    sess = db.get_active_session("agy")
    assert sess is not None and sess["turn_count"] == 2
    assert db.is_lease_active() is False


def test_discover_domain_models_redacts_bounds_detail_and_checks_containment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    cfg = load_config(repo / ".rika")
    cfg.agents = {
        "a1": AgentProfileConfig(adapter="agy"),
        "a2": AgentProfileConfig(adapter="codex"),
    }
    save_config(repo / ".rika", cfg)

    class _ExplodingAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def discover_models(self) -> object:
            raise OSError(f"Bearer sk-secret-token-12345 {'x' * 300}")

    monkeypatch.setattr(
        settings_mod,
        "get_adapter",
        lambda name, profile, default_cooldown_sec=300: _ExplodingAdapter(name),
    )

    _, payload = asyncio.run(settings_mod.discover_domain_models(repo))
    for name in ("a1", "a2"):
        entry = payload["agents"][name]
        assert entry["available"] is False
        assert "sk-secret-token-12345" not in entry["detail"]
        assert len(entry["detail"]) <= 200


def test_discover_domain_models_rejects_symlinked_config(tmp_path: Path) -> None:
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)

    outside_cfg = tmp_path / "outside.toml"
    outside_cfg.write_text("", encoding="utf-8")
    cfg_path = repo / ".rika" / "config.toml"
    cfg_path.unlink()
    try:
        os.symlink(outside_cfg, cfg_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises(ForbiddenPathError):
        asyncio.run(settings_mod.discover_domain_models(repo))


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
        lambda p: [sys.executable, str(fake_agy)] if p.adapter == "agy" and p.binary == "agy_bin" else None,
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
                    ModelOption(id="sk-bad-1234", label="Leaked Secret"),
                ],
                detail="ok sk-leak-1234",
            )

    orig_get_adapter = settings_mod.get_adapter
    monkeypatch.setattr(
        settings_mod,
        "get_adapter",
        lambda name, prof, default_cooldown_sec=300: (
            _CountingAgy(name)
            if prof.adapter == "agy" and prof.binary == "agy_bin"
            else orig_get_adapter(name, prof, default_cooldown_sec=default_cooldown_sec)
        ),
    )

    _, payload = asyncio.run(settings_mod.discover_domain_models(repo))
    assert probe_count == 1  # deduplicated across agy_a + agy_b
    assert set(payload["agents"]) == {"agy", "codex", "claude", "agy_a", "agy_b"}
    assert payload["agents"]["agy"]["available"] is False  # NOT written to disk
    assert payload["agents"]["claude"]["available"] is False  # NOT written to disk

    _, cached, stale, rem_ttl = settings_mod.read_cached_domain_models(repo)
    assert cached is not None
    assert set(cached["agents"]) == {"agy_a", "agy_b"}
    # Uninstalled `claude` has resolve_adapter_binary == None, so it does NOT force stale=True
    assert stale is False
    assert rem_ttl is not None and 0 < rem_ttl <= 86400
    cached_models = {m["id"]: m for m in cached["agents"]["agy_a"]["models"]}
    assert "sk-bad-1234" not in cached_models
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
    outside_file = outside / "model_cache.json"
    outside_file.write_text('{"version": 1, "entries": {}}', encoding="utf-8")
    (corrupt_dir / "model_cache.json").unlink()
    try:
        os.symlink(outside_file, corrupt_dir / "model_cache.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises((SymlinkEscapeError, ForbiddenPathError)):
        settings_mod.read_cached_domain_models(repo)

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

    # Toggling enabled alone on a legacy misconfigured profile succeeds without triggering model/effort guards
    cfg = load_config(repo / ".rika")
    cfg.agents["agy"] = AgentProfileConfig(
        adapter="agy", enabled=True, model="gemini-4-carbon-xhigh", effort=""
    )
    save_config(repo / ".rika", cfg)
    res_disable = settings_mod.update_agent_settings(repo, "agy", enabled=False)
    assert res_disable["enabled"] is False
    assert res_disable["configured_model"] == "gemini-4-carbon-xhigh"
    # Updating effort alone still triggers the guard against the legacy model
    with pytest.raises(ValueError):
        settings_mod.update_agent_settings(repo, "agy", effort="low")


def test_model_cache_ttl_staleness_and_merge_newer_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rika.adapters.base as adapter_base
    import rika.settings as settings_mod
    from rika.blackboard import get_model_cache_path

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_bin = tmp_path / "agy_bin.py"
    fake_bin.write_text("# v1\n", encoding="utf-8")
    prefix = [sys.executable, str(fake_bin)]
    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: prefix if p.adapter == "agy" else None,
    )

    class _StubAgy:
        async def discover_models(self) -> object:
            return AgentDiscoveryResult(
                agent_name="agy",
                adapter="agy",
                available=True,
                models=[ModelOption(id="gemini-4-carbon", label="Carbon", supported_efforts=["low"])],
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

    cache_file = get_model_cache_path()
    entry_key = settings_mod.compute_binary_cache_key("agy", prefix)

    # Expired (> 86400s), future (< 0s), and invalid timestamps mark entry stale and disable fresh capability guard
    raw_doc = json.loads(cache_file.read_text(encoding="utf-8"))
    for bad_ts in (
        (datetime.now(timezone.utc) - timedelta(seconds=86405)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        (datetime.now(timezone.utc) + timedelta(seconds=3600)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "not-an-iso-timestamp",
    ):
        raw_doc["entries"][entry_key]["discovered_at"] = bad_ts
        cache_file.write_text(json.dumps(raw_doc), encoding="utf-8")
        _, cached, stale, rem_ttl = settings_mod.read_cached_domain_models(repo)
        assert cached is not None
        assert stale is True
        assert rem_ttl == 0.0
        # Stale cache skips fresh-catalog effort restrictions (only unconditional agy suffix conflict applies)
        res = settings_mod.update_agent_settings(repo, "agy", model="gemini-4-carbon", effort="high")
        assert res["configured_effort"] == "high"

    # Merge preserves an entry on disk if its discovered_at is strictly newer than the probe timestamp
    future_ts = (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_doc["entries"][entry_key]["discovered_at"] = future_ts
    raw_doc["entries"][entry_key]["result"]["default_model"] = "newer-disk-model"
    cache_file.write_text(json.dumps(raw_doc), encoding="utf-8")

    asyncio.run(settings_mod.discover_domain_models(repo))
    merged_doc = json.loads(cache_file.read_text(encoding="utf-8"))
    assert merged_doc["entries"][entry_key]["discovered_at"] == future_ts
    assert merged_doc["entries"][entry_key]["result"]["default_model"] == "newer-disk-model"

    # Boolean version is rejected (True == 1 in Python)
    cache_file.write_text(json.dumps({"version": True, "entries": merged_doc["entries"]}), encoding="utf-8")
    assert settings_mod.read_cached_domain_models(repo)[1] is None

    # Symlinked lock file is rejected before writing
    from rika.fs_safety import SymlinkEscapeError

    lock_file = cache_file.parent / ".model_cache.lock"
    lock_file.unlink(missing_ok=True)
    outside_lock = tmp_path / "outside.lock"
    outside_lock.write_text("", encoding="utf-8")
    try:
        os.symlink(outside_lock, lock_file)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this Windows configuration")
    with pytest.raises((SymlinkEscapeError, ForbiddenPathError)):
        asyncio.run(settings_mod.discover_domain_models(repo))
    lock_file.unlink(missing_ok=True)

    # update_agent_settings also propagates SymlinkEscapeError on symlinked model_cache.json
    outside_cache = tmp_path / "outside_model_cache.json"
    outside_cache.write_text("{}", encoding="utf-8")
    cache_file.unlink()
    os.symlink(outside_cache, cache_file)
    with pytest.raises((SymlinkEscapeError, ForbiddenPathError)):
        settings_mod.update_agent_settings(repo, "agy", model="gemini-4-carbon", effort="low")


def test_discover_domain_models_offloads_config_and_cache_writes_from_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    import rika.adapters.base as adapter_base
    import rika.queries as queries_mod
    import rika.settings as settings_mod

    repo = tmp_path / "repo"
    init_blackboard(repo)
    fake_bin = tmp_path / "agy_bin.py"
    fake_bin.write_text("# v1\n", encoding="utf-8")
    prefix = [sys.executable, str(fake_bin)]
    monkeypatch.setattr(
        adapter_base,
        "resolve_binary",
        lambda p: prefix if p.adapter == "agy" else None,
    )

    class _StubAgy:
        async def discover_models(self) -> object:
            return AgentDiscoveryResult(
                agent_name="agy",
                adapter="agy",
                available=True,
                default_model="gemini-4-neon",
                models=[ModelOption(id="gemini-4-neon", label="Gemini 4 Neon")],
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

    orig_prepare = queries_mod.prepare_domain_config
    orig_write = settings_mod._write_model_cache_entries
    prepare_threads: list[int] = []
    write_threads: list[int] = []

    def _spy_prepare(repo_root: Path) -> Any:
        prepare_threads.append(threading.get_ident())
        return orig_prepare(repo_root)

    def _slow_spy_write(entries: dict[str, dict[str, Any]]) -> None:
        write_threads.append(threading.get_ident())
        time.sleep(0.12)
        orig_write(entries)

    monkeypatch.setattr(queries_mod, "prepare_domain_config", _spy_prepare)
    monkeypatch.setattr(settings_mod, "_write_model_cache_entries", _slow_spy_write)

    async def _run_with_heartbeat() -> dict[str, Any]:
        loop_thread = threading.get_ident()
        ticks = 0
        done = False

        async def _heartbeat() -> None:
            nonlocal ticks
            while not done:
                await asyncio.sleep(0.01)
                ticks += 1

        hb = asyncio.create_task(_heartbeat())
        try:
            _, payload = await settings_mod.discover_domain_models(repo)
        finally:
            done = True
            await hb

        assert prepare_threads and all(tid != loop_thread for tid in prepare_threads)
        assert write_threads and all(tid != loop_thread for tid in write_threads)
        assert ticks >= 3
        return payload

    payload = asyncio.run(_run_with_heartbeat())
    assert payload["agents"]["agy"]["default_model"] == "gemini-4-neon"


def test_reprobe_agent_health_preserves_active_cooldown_and_zero_write_fast_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio
    import os
    from datetime import datetime, timedelta, timezone
    from rika.adapters import AdapterHealth
    from rika.blackboard import init_blackboard
    from rika.db import Database, LeaseError
    from rika.proc import get_process_create_time
    from rika.settings import reprobe_agent_health

    init_blackboard(tmp_path)
    db = Database(tmp_path / ".rika" / "state.sqlite")
    pid = os.getpid()
    ctime = get_process_create_time(pid)
    now = datetime.now(timezone.utc)
    past = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.lease_session("t", pid, ctime) as tok:
        db.set_agent_health("agy", "ERROR", last_error="timeout", reported_model="m1", lease_token=tok)
        db.set_agent_health("codex", "RATE_LIMITED", cooldown_until=past, last_error="old 429", lease_token=tok)
        db.set_agent_health("claude", "RATE_LIMITED", cooldown_until=future, last_error="live 429", lease_token=tok)

    class _FakeAdapter:
        def __init__(self, name: str) -> None:
            self.name = name

        async def check_health(self, *, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            assert smoke is False
            return AdapterHealth(agent_name=self.name, found=True, binary_path=f"/bin/{self.name}", version="1.0", authenticated=True, detail="authenticated")

    monkeypatch.setattr("rika.settings.get_adapter", lambda name, prof, default_cooldown_sec=300: _FakeAdapter(name))
    res = anyio.run(reprobe_agent_health, tmp_path, None)
    assert res["reset_count"] == 2
    assert res["agents"]["agy"]["reset"] is True
    assert res["agents"]["codex"]["reset"] is True
    assert res["agents"]["claude"]["reset"] is False
    assert db.get_agent_health("agy")["reported_model"] == "m1"
    assert db.get_agent_health("claude")["status"] == "RATE_LIMITED"  # active cooldown preserved

    # Clean DB rows -> zero-write fast path (succeeds even while another live-PID lease is active!)
    with db.lease_session("other", pid, ctime):
        res_clean = anyio.run(reprobe_agent_health, tmp_path, "agy")
        assert res_clean["reset_count"] == 0 and res_clean["agents"]["agy"]["ok"] is True

    # Pre-probe 409 when live-PID lease active + clearable dirty row; auth=False never resets
    with db.lease_session("other", pid, ctime) as tok2:
        db.set_agent_health("agy", "ERROR", last_error="err", lease_token=tok2)
        with pytest.raises(LeaseError):
            anyio.run(reprobe_agent_health, tmp_path, "agy")

    class _UnauthAdapter:
        async def check_health(self, *, smoke: bool = False, smoke_timeout_sec: int = 90) -> AdapterHealth:
            return AdapterHealth(agent_name="agy", found=True, binary_path="/bin/agy", version="1.0", authenticated=False, detail="auth expired")

    monkeypatch.setattr("rika.settings.get_adapter", lambda name, prof, default_cooldown_sec=300: _UnauthAdapter())
    res_fail = anyio.run(reprobe_agent_health, tmp_path, "agy")
    assert res_fail["reset_count"] == 0 and res_fail["agents"]["agy"]["ok"] is False and db.get_agent_health("agy")["status"] == "ERROR"

    with pytest.raises(ValueError, match="reserved"):
        anyio.run(reprobe_agent_health, tmp_path, "HEALTH-CHECK")
    with pytest.raises(KeyError):
        anyio.run(reprobe_agent_health, tmp_path, "missing_agent")



