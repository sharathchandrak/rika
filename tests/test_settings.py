"""Tests for Rika Layer 1 agent settings and model discovery service."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from rika.blackboard import init_blackboard
from rika.config import AgentProfileConfig, load_config, save_config
from rika.db import Database, LeaseError
from rika.queries import ForbiddenPathError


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
