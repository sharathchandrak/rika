"""Verified CLI adapters and factory for Rika."""

from __future__ import annotations

from rika.adapters.agy import AgyAdapter
from rika.adapters.base import (
    ActivityState,
    AdapterHealth,
    AgentDiscoveryResult,
    BaseAdapter,
    ModelOption,
    StreamEvent,
    TurnResult,
    append_stream_event,
    classify_error,
)
from rika.adapters.claude import ClaudeAdapter
from rika.adapters.codex import CodexAdapter
from rika.config import AgentProfileConfig

_ADAPTER_CLASSES: dict[str, type[AgyAdapter | CodexAdapter | ClaudeAdapter]] = {
    "agy": AgyAdapter,
    "codex": CodexAdapter,
    "claude": ClaudeAdapter,
}


def get_adapter(
    name: str,
    profile: AgentProfileConfig,
    default_cooldown_sec: int = 300,
) -> BaseAdapter:
    """Instantiate the verified CLI adapter for `profile.adapter`."""
    adapter_cls = _ADAPTER_CLASSES.get(profile.adapter)
    if adapter_cls is None:
        raise ValueError(f"Unsupported adapter: {profile.adapter!r}")
    return adapter_cls(
        agent_name=name,
        profile=profile,
        default_cooldown_sec=default_cooldown_sec,
    )


__all__ = [
    "ActivityState",
    "AdapterHealth",
    "AgentDiscoveryResult",
    "AgyAdapter",
    "BaseAdapter",
    "ClaudeAdapter",
    "CodexAdapter",
    "ModelOption",
    "StreamEvent",
    "TurnResult",
    "append_stream_event",
    "classify_error",
    "get_adapter",
]
