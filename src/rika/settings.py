"""Layer 1 lease-fenced agent settings persistence and concurrent model discovery."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from rika import queries
from rika.adapters import AgentDiscoveryResult, get_adapter
from rika.adapters.base import utc_now_iso
from rika.blackboard import redact_secrets
from rika.config import AGENT_NAME_RE, AgentProfileConfig, RikaConfig, save_config
from rika.db import Database
from rika.proc import get_process_create_time, reap_process_tree

_UNSET: Any = object()
_MAX_DISCOVERY_DETAIL_CHARS = 200


def _validate_agent_update_args(
    agent_name: str,
    enabled: bool | Any,
    model: str | None | Any,
    effort: str | None | Any,
) -> None:
    if not isinstance(agent_name, str) or not agent_name or AGENT_NAME_RE.fullmatch(agent_name) is None:
        raise ValueError(
            "Parameter 'agent_name' must match ^[A-Za-z0-9_-]+$."
        )
    if enabled is _UNSET and model is _UNSET and effort is _UNSET:
        raise ValueError("At least one of 'enabled', 'model', or 'effort' must be provided.")
    if enabled is not _UNSET and not isinstance(enabled, bool):
        raise ValueError("Parameter 'enabled' must be a boolean.")
    if model is not _UNSET and model is not None and not isinstance(model, str):
        raise ValueError("Parameter 'model' must be a string or None.")
    if effort is not _UNSET and effort is not None and not isinstance(effort, str):
        raise ValueError("Parameter 'effort' must be a string or None.")


def update_agent_settings(
    repo_root: Path,
    agent_name: str,
    *,
    enabled: bool | Any = _UNSET,
    model: str | None | Any = _UNSET,
    effort: str | None | Any = _UNSET,
) -> dict[str, Any]:
    """Validate, lease-fence, persist `.rika/config.toml`, and heal SQLite config drift."""
    _validate_agent_update_args(agent_name, enabled, model, effort)

    repo_root = Path(repo_root)
    rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
    db_path = queries.assert_contained_regular_file(
        rika_dir / "state.sqlite",
        real_rika,
        missing_is_ok=False,
        missing_exc=queries.RoomNotInitializedError,
    )
    assert db_path is not None

    db = Database(db_path)
    db.reconcile_startup_recovery(reap_process_tree)
    with db.lease_session(
        "ui_agent_config",
        os.getpid(),
        get_process_create_time(os.getpid()),
        ttl_sec=60,
    ) as lease_token:
        cfg = queries.load_optional_config(rika_dir, real_rika=real_rika)
        if agent_name not in cfg.agents:
            raise KeyError(f"Unknown agent '{agent_name}' in configuration")

        existing_profile = cfg.agents[agent_name]
        updated_profile = AgentProfileConfig(
            adapter=existing_profile.adapter,
            enabled=existing_profile.enabled if enabled is _UNSET else enabled,
            binary=existing_profile.binary,
            model=(
                existing_profile.model
                if model is _UNSET
                else ("" if model is None else model)
            ),
            effort=(
                existing_profile.effort
                if effort is _UNSET
                else ("" if effort is None else effort)
            ),
        )

        if updated_profile != existing_profile:
            updated_agents = dict(cfg.agents)
            updated_agents[agent_name] = updated_profile
            updated_cfg = cfg.model_copy(update={"agents": updated_agents})
            db.verify_lease_held(lease_token)
            save_config(rika_dir, updated_cfg)

        session_archived = db.reconcile_agent_config_drift(
            agent_name,
            configured_model=updated_profile.model,
            configured_effort=updated_profile.effort,
            lease_token=lease_token,
        )

    return {
        "agent_name": agent_name,
        "adapter": updated_profile.adapter,
        "enabled": updated_profile.enabled,
        "configured_model": updated_profile.model or None,
        "configured_effort": updated_profile.effort or None,
        "session_archived": session_archived,
    }


def compute_discovery_fingerprint(cfg: RikaConfig) -> tuple[tuple[str, str, str], ...]:
    """Return a cache key sensitive to agent names, adapters, and binary paths only."""
    return tuple((name, prof.adapter, prof.binary) for name, prof in cfg.agents.items())


async def discover_domain_models(
    repo_root: Path,
) -> tuple[tuple[tuple[str, str, str], ...], dict[str, Any]]:
    """Concurrently probe available/default models for all configured domain agents."""
    repo_root = Path(repo_root)
    rika_dir, real_rika = queries.assert_contained_rika_dir(repo_root)
    queries.assert_contained_regular_file(
        rika_dir / "state.sqlite",
        real_rika,
        missing_is_ok=False,
        missing_exc=queries.RoomNotInitializedError,
    )
    cfg = queries.load_optional_config(rika_dir, real_rika=real_rika)
    fingerprint = compute_discovery_fingerprint(cfg)

    async def _probe_agent(
        name: str, profile: AgentProfileConfig
    ) -> tuple[str, AgentDiscoveryResult]:
        try:
            adapter = get_adapter(
                name,
                profile,
                default_cooldown_sec=cfg.room.default_cooldown_sec,
            )
            result = await adapter.discover_models()
            return name, result
        except (ValueError, OSError) as exc:
            detail = redact_secrets(str(exc)).strip()[:_MAX_DISCOVERY_DETAIL_CHARS]
            return name, AgentDiscoveryResult(
                agent_name=name,
                adapter=profile.adapter,
                available=False,
                detail=detail,
            )

    discovered = await asyncio.gather(
        *(_probe_agent(name, profile) for name, profile in cfg.agents.items())
    )
    payload: dict[str, Any] = {
        "discovered_at": utc_now_iso(),
        "agents": {name: result.model_dump() for name, result in discovered},
    }
    return fingerprint, payload


__all__ = [
    "_UNSET",
    "compute_discovery_fingerprint",
    "discover_domain_models",
    "update_agent_settings",
]
