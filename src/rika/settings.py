"""Layer 1 lease-fenced agent settings persistence, disk model cache, and discovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

import rika.adapters.base as adapter_base
from rika import queries
from rika.adapters import AgentDiscoveryResult, ModelOption, get_adapter
from rika.adapters.base import _validate_discovered_model_id, utc_now_iso
from rika.blackboard import get_model_cache_path, redact_secrets
from rika.config import (
    AGENT_NAME_RE,
    AgentProfileConfig,
    RikaConfig,
    extract_agy_model_effort_suffix,
    get_supported_efforts,
    save_config,
)
from rika.db import Database, LeaseError, ReadOnlyDatabase
from rika.fs_safety import (
    SymlinkEscapeError,
    assert_contained_dir,
    assert_contained_file,
    atomic_write_text,
)
from rika.proc import get_process_create_time, reap_process_tree

_UNSET: Any = object()
_MAX_DISCOVERY_DETAIL_CHARS = 200
_MODEL_CACHE_TTL_SEC = 86400
_MODEL_CACHE_VERSION = 1
_MODEL_CACHE_LOCK = threading.Lock()
_LOCK_MAX_ATTEMPTS = 5
_LOCK_RETRY_DELAY_SEC = 0.05

DiscoveryFingerprint = tuple[tuple[str, str, str, tuple[str, ...]], ...]


def compute_binary_cache_key(adapter: str, prefix: list[str]) -> str:
    """Return a collision-free SHA-256 cache key for an adapter and resolved argv prefix."""
    normalized_prefix = [os.path.normcase(os.path.realpath(tok)) for tok in prefix]
    canonical = json.dumps([adapter.strip().lower(), normalized_prefix])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_discovery_fingerprint(cfg: RikaConfig) -> DiscoveryFingerprint:
    """Return a cache key sensitive to agent names, adapters, and resolved binaries."""
    return tuple(
        (
            name,
            prof.adapter,
            prof.binary,
            tuple(adapter_base.resolve_adapter_binary(prof) or ()),
        )
        for name, prof in cfg.agents.items()
    )


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _stat_binary_tail(prefix: list[str]) -> tuple[int, int] | None:
    if not prefix:
        return None
    try:
        st = Path(prefix[-1]).stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _sanitize_supported_efforts(raw_efforts: Any, adapter: str) -> list[str] | None:
    if raw_efforts is None or not isinstance(raw_efforts, list):
        return None
    if len(raw_efforts) == 0:
        return []
    allowed = set(get_supported_efforts(adapter))
    filtered: list[str] = []
    seen: set[str] = set()
    for item in raw_efforts:
        if not isinstance(item, str):
            continue
        tier = item.strip().lower()
        if tier in allowed and tier not in seen:
            seen.add(tier)
            filtered.append(tier)
    return filtered if filtered else None


def _sanitize_model_option(raw_opt: Any, adapter: str) -> ModelOption | None:
    if isinstance(raw_opt, ModelOption):
        raw_id: Any = raw_opt.id
        raw_label: Any = raw_opt.label
        raw_efforts: Any = raw_opt.supported_efforts
    elif isinstance(raw_opt, dict):
        raw_id = raw_opt.get("id")
        raw_label = raw_opt.get("label")
        raw_efforts = raw_opt.get("supported_efforts")
    else:
        return None

    model_id = _validate_discovered_model_id(raw_id)
    if model_id is None:
        return None

    label_text = (
        redact_secrets(raw_label.strip()).strip()[:_MAX_DISCOVERY_DETAIL_CHARS]
        if isinstance(raw_label, str)
        else ""
    )
    label = label_text or model_id
    supported_efforts = _sanitize_supported_efforts(raw_efforts, adapter)
    return ModelOption(
        id=model_id,
        label=label,
        supported_efforts=supported_efforts,
    )


def _sanitize_discovery_result(
    raw_result: Any,
    *,
    agent_name: str,
    adapter: str,
) -> AgentDiscoveryResult | None:
    if isinstance(raw_result, AgentDiscoveryResult):
        available: Any = raw_result.available
        raw_adapter: Any = raw_result.adapter
        raw_default: Any = raw_result.default_model
        raw_models: Any = raw_result.models
        raw_detail: Any = raw_result.detail
    elif isinstance(raw_result, dict):
        available = raw_result.get("available")
        raw_adapter = raw_result.get("adapter", adapter)
        raw_default = raw_result.get("default_model")
        raw_models = raw_result.get("models")
        raw_detail = raw_result.get("detail")
    else:
        return None

    if not isinstance(available, bool):
        return None
    if not isinstance(raw_adapter, str) or raw_adapter.strip().lower() != adapter.strip().lower():
        return None

    default_model: str | None = None
    if isinstance(raw_default, str) and raw_default.strip():
        cleaned_default = redact_secrets(raw_default.strip()).strip()[:_MAX_DISCOVERY_DETAIL_CHARS]
        default_model = cleaned_default or None

    detail = ""
    if isinstance(raw_detail, str) and raw_detail.strip():
        detail = redact_secrets(raw_detail.strip()).strip()[:_MAX_DISCOVERY_DETAIL_CHARS]

    models: list[ModelOption] = []
    if isinstance(raw_models, list):
        for item in raw_models:
            sanitized_opt = _sanitize_model_option(item, adapter)
            if sanitized_opt is not None:
                models.append(sanitized_opt)

    return AgentDiscoveryResult(
        agent_name=agent_name,
        adapter=adapter,
        available=available,
        default_model=default_model,
        models=models,
        detail=detail,
    )


@contextmanager
def _lock_cache_file(lock_path: Path) -> Iterator[None]:
    """Acquire an inter-process byte lock on `.model_cache.lock` after containment checks."""
    cache_dir = lock_path.parent
    cache_root = cache_dir.parent
    real_cache_dir = assert_contained_dir(cache_dir, cache_root, missing_is_ok=False)
    assert real_cache_dir is not None
    assert_contained_file(lock_path, real_cache_dir, missing_is_ok=True)

    fh = None
    for attempt in range(_LOCK_MAX_ATTEMPTS):
        try:
            fh = lock_path.open("a+b")
            break
        except OSError:
            if attempt + 1 >= _LOCK_MAX_ATTEMPTS:
                raise
            time.sleep(_LOCK_RETRY_DELAY_SEC)
    assert fh is not None
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\x00")
                fh.flush()
            locked = False
            for attempt in range(_LOCK_MAX_ATTEMPTS):
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    locked = True
                    break
                except OSError:
                    if attempt + 1 >= _LOCK_MAX_ATTEMPTS:
                        raise
                    time.sleep(_LOCK_RETRY_DELAY_SEC)
            try:
                yield
            finally:
                if locked:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _read_cache_entries(
    cache_file: Path,
    real_cache_dir: Path,
) -> dict[str, Any] | None:
    """Read and validate `version == 1` cache entries, failing open on corrupt data."""
    try:
        raw_text = queries.read_contained_text(
            cache_file,
            real_cache_dir,
            missing_is_ok=True,
            redact=False,
        )
        if not raw_text:
            return None
        raw_doc = json.loads(raw_text)
    except (SymlinkEscapeError, queries.ForbiddenPathError):
        raise
    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        ValidationError,
        queries.InvalidQueryParamError,
    ):
        return None

    if not isinstance(raw_doc, dict):
        return None
    version = raw_doc.get("version")
    if isinstance(version, bool) or version != _MODEL_CACHE_VERSION:
        return None
    entries = raw_doc.get("entries")
    if not isinstance(entries, dict):
        return None
    return dict(entries)


def _inspect_model_cache(
    cfg: RikaConfig,
) -> tuple[
    DiscoveryFingerprint,
    dict[str, Any] | None,
    bool,
    float | None,
    dict[str, list[ModelOption]],
]:
    fp = compute_discovery_fingerprint(cfg)
    cache_file = get_model_cache_path()
    cache_dir = cache_file.parent
    cache_root = cache_dir.parent

    try:
        real_cache_dir = assert_contained_dir(cache_dir, cache_root, missing_is_ok=True)
    except (SymlinkEscapeError, queries.ForbiddenPathError):
        raise
    except OSError:
        return (fp, None, False, None, {})

    if real_cache_dir is None:
        return (fp, None, False, None, {})

    entries = _read_cache_entries(cache_file, real_cache_dir)
    if entries is None:
        return (fp, None, False, None, {})

    now = datetime.now(timezone.utc)
    matched_agents: dict[str, dict[str, Any]] = {}
    fresh_models_by_agent: dict[str, list[ModelOption]] = {}
    enabled_ttls: list[float] = []
    all_ttls: list[float] = []
    enabled_timestamps: list[tuple[datetime, str]] = []
    all_timestamps: list[tuple[datetime, str]] = []
    any_enabled_stale = False
    any_enabled_installed_missing = False

    for name, prof in cfg.agents.items():
        prefix = adapter_base.resolve_adapter_binary(prof)
        if not prefix:
            continue
        key = compute_binary_cache_key(prof.adapter, prefix)
        entry = entries.get(key)
        if not isinstance(entry, dict):
            if prof.enabled:
                any_enabled_installed_missing = True
            continue

        entry_adapter = entry.get("adapter")
        if (
            not isinstance(entry_adapter, str)
            or entry_adapter.strip().lower() != prof.adapter.strip().lower()
        ):
            if prof.enabled:
                any_enabled_installed_missing = True
            continue

        sanitized = _sanitize_discovery_result(
            entry.get("result"),
            agent_name=name,
            adapter=prof.adapter,
        )
        if sanitized is None or sanitized.available is not True:
            if prof.enabled:
                any_enabled_installed_missing = True
            continue

        raw_ts = entry.get("discovered_at")
        parsed_dt = _parse_iso_utc(raw_ts)
        if parsed_dt is not None:
            ts_str = raw_ts.strip()
            all_timestamps.append((parsed_dt, ts_str))
            if prof.enabled:
                enabled_timestamps.append((parsed_dt, ts_str))

        is_fresh = False
        rem_ttl = 0.0
        if parsed_dt is not None:
            age_sec = (now - parsed_dt).total_seconds()
            if 0.0 <= age_sec < float(_MODEL_CACHE_TTL_SEC):
                stored_mtime = entry.get("binary_mtime_ns")
                stored_size = entry.get("binary_size")
                cur_stat = _stat_binary_tail(prefix)
                if (
                    cur_stat is not None
                    and isinstance(stored_mtime, int)
                    and not isinstance(stored_mtime, bool)
                    and isinstance(stored_size, int)
                    and not isinstance(stored_size, bool)
                    and cur_stat == (stored_mtime, stored_size)
                ):
                    is_fresh = True
                    rem_ttl = max(
                        0.0,
                        min(float(_MODEL_CACHE_TTL_SEC), float(_MODEL_CACHE_TTL_SEC) - age_sec),
                    )

        matched_agents[name] = sanitized.model_dump()
        all_ttls.append(rem_ttl)
        if prof.enabled:
            enabled_ttls.append(rem_ttl)
            if not is_fresh:
                any_enabled_stale = True
        if is_fresh:
            fresh_models_by_agent[name] = sanitized.models

    if not matched_agents:
        return (fp, None, False, None, {})

    stale = any_enabled_stale or any_enabled_installed_missing
    ttl_pool = enabled_ttls if enabled_ttls else all_ttls
    remaining_disk_ttl = (
        max(0.0, min(float(_MODEL_CACHE_TTL_SEC), min(ttl_pool)))
        if ttl_pool
        else 0.0
    )

    ts_pool = enabled_timestamps if enabled_timestamps else all_timestamps
    discovered_at: str | None = (
        min(ts_pool, key=lambda item: item[0])[1] if ts_pool else None
    )

    payload: dict[str, Any] = {
        "discovered_at": discovered_at,
        "agents": matched_agents,
    }
    return (fp, payload, stale, remaining_disk_ttl, fresh_models_by_agent)


def _load_model_cache_entries(
    cfg: RikaConfig,
) -> tuple[DiscoveryFingerprint, dict[str, Any] | None, bool, float | None]:
    fp, payload, stale, rem_ttl, _ = _inspect_model_cache(cfg)
    return fp, payload, stale, rem_ttl


def read_cached_domain_models(
    repo_root: Path,
) -> tuple[DiscoveryFingerprint, dict[str, Any] | None, bool, float | None]:
    """Read cached domain model catalogs from disk without spawning subprocesses."""
    _, _, _, _, cfg = queries.prepare_domain_config(repo_root)
    return _load_model_cache_entries(cfg)


def _write_model_cache_entries(entries_to_write: dict[str, dict[str, Any]]) -> None:
    if not entries_to_write:
        return
    cache_file = get_model_cache_path()
    cache_dir = cache_file.parent
    cache_root = cache_dir.parent
    lock_path = cache_dir / ".model_cache.lock"

    with _MODEL_CACHE_LOCK:
        assert_contained_dir(cache_dir, cache_root, missing_is_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        real_cache_dir = assert_contained_dir(cache_dir, cache_root, missing_is_ok=False)
        assert real_cache_dir is not None
        assert_contained_file(lock_path, real_cache_dir, missing_is_ok=True)
        assert_contained_file(cache_file, real_cache_dir, missing_is_ok=True)

        with _lock_cache_file(lock_path):
            existing_entries = _read_cache_entries(cache_file, real_cache_dir) or {}

            for entry_key, new_entry in entries_to_write.items():
                old_entry = existing_entries.get(entry_key)
                if isinstance(old_entry, dict):
                    old_dt = _parse_iso_utc(old_entry.get("discovered_at"))
                    new_dt = _parse_iso_utc(new_entry.get("discovered_at"))
                    if old_dt is not None and new_dt is not None and old_dt > new_dt:
                        continue
                existing_entries[entry_key] = new_entry

            doc = {
                "version": _MODEL_CACHE_VERSION,
                "entries": existing_entries,
            }
            atomic_write_text(
                cache_file,
                json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
            )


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
    if agent_name.lower() in ("health-check", "rika"):
        raise ValueError(f"Agent name '{agent_name}' is reserved.")
    if enabled is _UNSET and model is _UNSET and effort is _UNSET:
        raise ValueError("At least one of 'enabled', 'model', or 'effort' must be provided.")
    if enabled is not _UNSET and not isinstance(enabled, bool):
        raise ValueError("Parameter 'enabled' must be a boolean.")
    if model is not _UNSET and model is not None and not isinstance(model, str):
        raise ValueError("Parameter 'model' must be a string or None.")
    if effort is not _UNSET and effort is not None and not isinstance(effort, str):
        raise ValueError("Parameter 'effort' must be a string or None.")


def _validate_model_capabilities(
    agent_name: str,
    profile: AgentProfileConfig,
    fresh_models: list[ModelOption] | None,
) -> None:
    if not profile.model:
        return

    if fresh_models is not None:
        exact_opt = next((opt for opt in fresh_models if opt.id == profile.model), None)
        if exact_opt is not None:
            if profile.effort and exact_opt.supported_efforts is not None:
                if not exact_opt.supported_efforts:
                    raise ValueError(
                        f"Model '{profile.model}' for agent '{agent_name}' does not support "
                        f"reasoning effort overrides (got '{profile.effort}')."
                    )
                if profile.effort not in exact_opt.supported_efforts:
                    allowed = ", ".join(exact_opt.supported_efforts)
                    raise ValueError(
                        f"Model '{profile.model}' for agent '{agent_name}' does not support "
                        f"effort '{profile.effort}'. Supported efforts: {allowed}."
                    )
            return

    if profile.adapter.strip().lower() == "agy":
        suffix_info = extract_agy_model_effort_suffix(profile.model)
        if suffix_info is not None:
            base_id, implied_tier = suffix_info
            if profile.effort and profile.effort != implied_tier:
                raise ValueError(
                    f"Model '{profile.model}' has effort suffix '{implied_tier}' which conflicts "
                    f"with effort '{profile.effort}'. Use '{base_id}' with effort='{profile.effort}'."
                )
            if fresh_models is not None:
                base_opt = next((opt for opt in fresh_models if opt.id == base_id), None)
                if base_opt is not None and base_opt.supported_efforts is not None:
                    if implied_tier not in base_opt.supported_efforts:
                        allowed = (
                            ", ".join(base_opt.supported_efforts)
                            if base_opt.supported_efforts
                            else "none"
                        )
                        raise ValueError(
                            f"Model '{profile.model}' implies effort '{implied_tier}', "
                            f"which base model '{base_id}' does not support "
                            f"(supported: {allowed})."
                        )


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

        if model is not _UNSET or effort is not _UNSET:
            fresh_models: list[ModelOption] | None = None
            try:
                _, _, _, _, fresh_by_agent = _inspect_model_cache(cfg)
                fresh_models = fresh_by_agent.get(agent_name)
            except (SymlinkEscapeError, queries.ForbiddenPathError):
                raise
            except (
                OSError,
                ValueError,
                json.JSONDecodeError,
                ValidationError,
                queries.InvalidQueryParamError,
            ):
                fresh_models = None
            _validate_model_capabilities(agent_name, updated_profile, fresh_models)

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


async def discover_domain_models(
    repo_root: Path,
) -> tuple[DiscoveryFingerprint, dict[str, Any]]:
    """Concurrently probe available/default models for configured agents and persist disk cache."""
    _, _, _, _, cfg = await asyncio.to_thread(queries.prepare_domain_config, repo_root)
    fingerprint = compute_discovery_fingerprint(cfg)

    dedup_groups: dict[
        tuple[str, str] | tuple[str, None, str],
        tuple[str, AgentProfileConfig, list[str] | None, list[str]],
    ] = {}
    for name, profile in cfg.agents.items():
        norm_adapter = profile.adapter.strip().lower()
        prefix = adapter_base.resolve_adapter_binary(profile)
        if prefix:
            cache_key = compute_binary_cache_key(profile.adapter, prefix)
            dedup_key: tuple[str, str] | tuple[str, None, str] = (norm_adapter, cache_key)
        else:
            dedup_key = (norm_adapter, None, profile.binary)
        if dedup_key not in dedup_groups:
            dedup_groups[dedup_key] = (name, profile, prefix, [name])
        else:
            dedup_groups[dedup_key][3].append(name)

    async def _probe_group(
        dedup_key: tuple[str, str] | tuple[str, None, str],
        rep_name: str,
        rep_profile: AgentProfileConfig,
        prefix: list[str] | None,
        agent_names: list[str],
    ) -> tuple[str | None, list[str] | None, AgentDiscoveryResult, list[str]]:
        try:
            adapter = get_adapter(
                rep_name,
                rep_profile,
                default_cooldown_sec=cfg.room.default_cooldown_sec,
            )
            raw_result = await adapter.discover_models()
            sanitized = _sanitize_discovery_result(
                raw_result,
                agent_name=rep_name,
                adapter=rep_profile.adapter,
            )
            if sanitized is None:
                sanitized = AgentDiscoveryResult(
                    agent_name=rep_name,
                    adapter=rep_profile.adapter,
                    available=False,
                    detail="Invalid discovery payload",
                )
        except (ValueError, OSError) as exc:
            detail = redact_secrets(str(exc)).strip()[:_MAX_DISCOVERY_DETAIL_CHARS]
            sanitized = AgentDiscoveryResult(
                agent_name=rep_name,
                adapter=rep_profile.adapter,
                available=False,
                detail=detail,
            )
        cache_key = dedup_key[1] if prefix else None
        return cache_key, prefix, sanitized, agent_names

    group_results = await asyncio.gather(
        *(
            _probe_group(dedup_key, rep_name, rep_profile, prefix, agent_names)
            for dedup_key, (rep_name, rep_profile, prefix, agent_names) in dedup_groups.items()
        )
    )

    discovered_at = utc_now_iso()
    agents_payload: dict[str, dict[str, Any]] = {}
    entries_to_write: dict[str, dict[str, Any]] = {}

    for cache_key, prefix, result, agent_names in group_results:
        for agent_name in agent_names:
            per_agent = result.model_copy(update={"agent_name": agent_name})
            agents_payload[agent_name] = per_agent.model_dump()
        if cache_key is not None and prefix and result.available is True:
            stat_meta = _stat_binary_tail(prefix)
            entries_to_write[cache_key] = {
                "adapter": result.adapter.strip().lower(),
                "binary_mtime_ns": stat_meta[0] if stat_meta is not None else None,
                "binary_size": stat_meta[1] if stat_meta is not None else None,
                "discovered_at": discovered_at,
                "result": {
                    "adapter": result.adapter,
                    "available": True,
                    "default_model": result.default_model,
                    "models": [m.model_dump() for m in result.models],
                    "detail": result.detail,
                },
            }

    ordered_agents_payload = {
        name: agents_payload[name] for name in cfg.agents if name in agents_payload
    }

    if entries_to_write:
        await asyncio.to_thread(_write_model_cache_entries, entries_to_write)

    payload: dict[str, Any] = {
        "discovered_at": discovered_at,
        "agents": ordered_agents_payload,
    }
    return fingerprint, payload


def clear_agent_health_rows(
    repo_root: Path,
    targets: list[str] | str,
    *,
    lease_command: str = "health_check",
    reconcile_recovery: bool = False,
    preserve_active_cooldown: bool = True,
) -> dict[str, Any]:
    """Clear dirty `agent_health` rows under a domain lease, with optional zero-write fast path."""
    is_all = isinstance(targets, str) and targets == "all"
    if isinstance(targets, str):
        target_list = [] if is_all else [targets]
    else:
        target_list = list(dict.fromkeys(targets))

    _, _, _, db_path, _ = queries.prepare_domain_config(repo_root)

    if not reconcile_recovery:
        if not is_all and not target_list:
            return {"cleared_count": 0, "cleared_agents": []}
        ro_db = ReadOnlyDatabase(db_path)
        dirty_before = ro_db.list_dirty_agent_names(
            None if is_all else target_list,
            include_active_cooldown=not preserve_active_cooldown,
        )
        if not dirty_before:
            return {"cleared_count": 0, "cleared_agents": []}

    db = Database(db_path)
    if reconcile_recovery:
        db.reconcile_startup_recovery(reap_process_tree)

    cleared_count = 0
    cleared_agents: list[str] = []
    with db.lease_session(
        lease_command,
        os.getpid(),
        get_process_create_time(os.getpid()),
        ttl_sec=30,
    ) as lease_token:
        ro_db = ReadOnlyDatabase(db_path)
        now_utc = datetime.now(timezone.utc)
        live_dirty = ro_db.list_dirty_agent_names(
            None if is_all else target_list,
            include_active_cooldown=not preserve_active_cooldown,
            now_utc=now_utc,
        )
        if is_all:
            if not preserve_active_cooldown:
                cleared_count = db.clear_cooldown("all", lease_token=lease_token)
                cleared_agents = sorted(live_dirty) if cleared_count > 0 else []
            else:
                for agent_name in sorted(live_dirty):
                    updated = db.clear_cooldown(agent_name, lease_token=lease_token)
                    if updated > 0:
                        cleared_count += updated
                        cleared_agents.append(agent_name)
        else:
            for agent_name in target_list:
                if agent_name not in live_dirty:
                    continue
                updated = db.clear_cooldown(agent_name, lease_token=lease_token)
                if updated > 0:
                    cleared_count += updated
                    cleared_agents.append(agent_name)

    return {
        "cleared_count": cleared_count,
        "cleared_agents": cleared_agents,
    }


async def reprobe_agent_health(
    repo_root: Path,
    agent_name: str | None = None,
) -> dict[str, Any]:
    """Run zero-token health probes (`smoke=False`) and reset clearable dirty rows when healthy."""
    if agent_name is not None:
        if (
            not isinstance(agent_name, str)
            or not agent_name
            or AGENT_NAME_RE.fullmatch(agent_name) is None
        ):
            raise ValueError("Parameter 'agent_name' must match ^[A-Za-z0-9_-]+$.")
        if agent_name.lower() in ("health-check", "rika"):
            raise ValueError(f"Agent name '{agent_name}' is reserved.")

    _, _, _, db_path, cfg = await asyncio.to_thread(queries.prepare_domain_config, repo_root)

    if agent_name is not None:
        if agent_name not in cfg.agents:
            raise KeyError(f"Unknown agent '{agent_name}'.")
        target_names = [agent_name]
    else:
        target_names = list(cfg.agents.keys())

    enabled_targets = [name for name in target_names if cfg.agents[name].enabled]

    def _pre_probe_guard() -> set[str]:
        ro_db = ReadOnlyDatabase(db_path)
        dirty = ro_db.list_dirty_agent_names(
            enabled_targets,
            include_active_cooldown=False,
        )
        if dirty and ro_db.is_lease_active():
            raise LeaseError(
                "Cannot reset agent health while another command holds the domain lease."
            )
        return dirty

    clearable_dirty = await asyncio.to_thread(_pre_probe_guard)

    async def _probe_target(name: str, profile: AgentProfileConfig) -> dict[str, Any]:
        if not profile.enabled:
            return {
                "agent_name": name,
                "adapter": profile.adapter,
                "enabled": False,
                "found": False,
                "authenticated": None,
                "version": None,
                "ok": False,
                "reset": False,
                "detail": "Disabled in config.toml",
            }
        try:
            adapter = get_adapter(
                name,
                profile,
                default_cooldown_sec=cfg.room.default_cooldown_sec,
            )
            health = await adapter.check_health(smoke=False)
        except (ValueError, OSError) as exc:
            return {
                "agent_name": name,
                "adapter": profile.adapter,
                "enabled": True,
                "found": False,
                "authenticated": None,
                "version": None,
                "ok": False,
                "reset": False,
                "detail": redact_secrets(str(exc)),
            }

        ok = health.found is True and health.authenticated is True
        return {
            "agent_name": name,
            "adapter": profile.adapter,
            "enabled": True,
            "found": bool(health.found),
            "authenticated": health.authenticated,
            "version": health.version,
            "ok": ok,
            "reset": False,
            "detail": redact_secrets(health.detail) if health.detail else "",
        }

    probe_results = await asyncio.gather(
        *(_probe_target(name, cfg.agents[name]) for name in target_names)
    )

    passed_dirty = [
        entry["agent_name"]
        for entry in probe_results
        if entry["ok"] and entry["agent_name"] in clearable_dirty
    ]
    reset_agents: set[str] = set()
    if passed_dirty:
        clear_res = await asyncio.to_thread(
            clear_agent_health_rows,
            repo_root,
            passed_dirty,
            lease_command="health_check",
            reconcile_recovery=False,
            preserve_active_cooldown=True,
        )
        reset_agents = set(clear_res["cleared_agents"])

    agents_by_name: dict[str, dict[str, Any]] = {}
    for entry in probe_results:
        name = entry["agent_name"]
        if name in reset_agents:
            entry["reset"] = True
        agents_by_name[name] = entry

    ordered_agents = {
        name: agents_by_name[name] for name in target_names if name in agents_by_name
    }
    return {
        "checked_at": utc_now_iso(),
        "reset_count": len(reset_agents),
        "agents": ordered_agents,
    }


__all__ = [
    "_UNSET",
    "DiscoveryFingerprint",
    "clear_agent_health_rows",
    "compute_binary_cache_key",
    "compute_discovery_fingerprint",
    "discover_domain_models",
    "read_cached_domain_models",
    "reprobe_agent_health",
    "update_agent_settings",
]
