"""Typed canonical configuration for open-webui-blackhole.

The canonical admin JSON (Open WebUI Filter Valves, or the ``blackhole_config``
row) is a single mapping with camelCase keys. This module turns that mapping
into a tree of frozen dataclasses, applying per-field fallback to the built-in
defaults and ignoring unknown keys. Nothing here imports ``openwebui``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Mapping

__all__ = [
    "BlackholeConfig",
    "CompactionConfig",
    "MemoryConfig",
    "ModelsConfig",
    "config_to_dict",
    "config_to_json",
    "default_config",
    "parse_config",
]

# Lower bound on the worker retry gate, in seconds.
_COOLDOWN_SECONDS_FLOOR = 30


@dataclass(frozen=True)
class CompactionConfig:
    """Deterministic compaction trigger settings."""

    enabled: bool = True
    compact_after_tokens: int | None = 24000
    compact_after_ratio: float = 0.75
    compact_reserve_tokens: int = 4000
    keep_recent_messages: int = 6


@dataclass(frozen=True)
class MemoryConfig:
    """Observational-memory worker trigger and budget settings."""

    enabled: bool = True
    observer_threshold_tokens: int = 8000
    observer_max_observations: int = 40
    reflector_trigger_observations: int = 12
    dropper_trigger_observations: int = 25
    preamble_token_budget: int = 1500


@dataclass(frozen=True)
class ModelsConfig:
    """Per-worker model fallback chains; empty chains inherit the chat model."""

    observer: tuple[str, ...] = ()
    reflector: tuple[str, ...] = ()
    dropper: tuple[str, ...] = ()


@dataclass(frozen=True)
class BlackholeConfig:
    """The full canonical configuration."""

    compaction: CompactionConfig = field(default_factory=CompactionConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    cooldown_seconds: int = 60
    debug: bool = False
    #: Ask worker models not to reason (``reasoning_effort: "none"``). Cheap
    #: reasoning models otherwise spend the whole completion budget thinking
    #: and return no JSON. Turning it off restores the bare worker payload.
    worker_disable_reasoning: bool = True


# ── Field coercion helpers (per-field fallback to defaults) ──────────────────


def _as_mapping(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def _bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _positive_int(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if value >= 1 else default


def _ratio(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    number = float(value)
    return number if 0.0 <= number <= 1.0 else default


def _compact_after_tokens(value: object, default: int) -> int | None:
    # An explicit ``None`` is a valid value: it means "no fixed token threshold"
    # and the ratio path governs. Any other non-positive or non-int value falls back.
    # (An *absent* key is the caller's responsibility, not this helper's.)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if value >= 1 else default


def _model_chain(value: object, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    # A fresh, immutable tuple of non-empty string candidates.
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str) and item)
    return default


def _cooldown_seconds(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(_COOLDOWN_SECONDS_FLOOR, value)


# ── Sub-config parsers ────────────────────────────────────────────────────────


def _parse_compaction(value: object) -> CompactionConfig:
    data = _as_mapping(value)
    if data is None:
        return CompactionConfig()
    if "compactAfterTokens" in data:
        compact_after_tokens = _compact_after_tokens(data["compactAfterTokens"], 24000)
    else:
        compact_after_tokens = 24000
    return CompactionConfig(
        enabled=_bool(data.get("enabled"), True),
        compact_after_tokens=compact_after_tokens,
        compact_after_ratio=_ratio(data.get("compactAfterRatio"), 0.75),
        compact_reserve_tokens=_positive_int(data.get("compactReserveTokens"), 4000),
        keep_recent_messages=_positive_int(data.get("keepRecentMessages"), 6),
    )


def _parse_memory(value: object) -> MemoryConfig:
    data = _as_mapping(value)
    if data is None:
        return MemoryConfig()
    return MemoryConfig(
        enabled=_bool(data.get("enabled"), True),
        observer_threshold_tokens=_positive_int(data.get("observerThresholdTokens"), 8000),
        observer_max_observations=_positive_int(data.get("observerMaxObservations"), 40),
        reflector_trigger_observations=_positive_int(data.get("reflectorTriggerObservations"), 12),
        dropper_trigger_observations=_positive_int(data.get("dropperTriggerObservations"), 25),
        preamble_token_budget=_positive_int(data.get("preambleTokenBudget"), 1500),
    )


def _parse_models(value: object) -> ModelsConfig:
    data = _as_mapping(value)
    if data is None:
        return ModelsConfig()
    return ModelsConfig(
        observer=_model_chain(data.get("observer")),
        reflector=_model_chain(data.get("reflector")),
        dropper=_model_chain(data.get("dropper")),
    )


def _coerce_to_mapping(
    value: Mapping[str, object] | str | None,
) -> Mapping[str, object] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


# ── Public API ────────────────────────────────────────────────────────────────


def default_config() -> BlackholeConfig:
    """The built-in default configuration (all sub-configs at their defaults)."""
    return BlackholeConfig()


def parse_config(value: Mapping[str, object] | str | None) -> BlackholeConfig:
    """Parse a canonical config mapping or JSON string into a BlackholeConfig.

    Missing, invalid, or unknown fields fall back to their defaults; a
    ``None`` / unparseable value yields the full default configuration.
    """
    data = _coerce_to_mapping(value)
    if data is None:
        return default_config()
    return BlackholeConfig(
        compaction=_parse_compaction(data.get("compaction")),
        memory=_parse_memory(data.get("memory")),
        models=_parse_models(data.get("models")),
        cooldown_seconds=_cooldown_seconds(data.get("cooldownSeconds"), 60),
        debug=_bool(data.get("debug"), False),
        worker_disable_reasoning=_bool(data.get("workerDisableReasoning"), True),
    )


def config_to_dict(config: BlackholeConfig) -> dict[str, object]:
    """Serialize a BlackholeConfig back to the canonical camelCase mapping."""
    return {
        "compaction": {
            "enabled": config.compaction.enabled,
            "compactAfterTokens": config.compaction.compact_after_tokens,
            "compactAfterRatio": config.compaction.compact_after_ratio,
            "compactReserveTokens": config.compaction.compact_reserve_tokens,
            "keepRecentMessages": config.compaction.keep_recent_messages,
        },
        "memory": {
            "enabled": config.memory.enabled,
            "observerThresholdTokens": config.memory.observer_threshold_tokens,
            "observerMaxObservations": config.memory.observer_max_observations,
            "reflectorTriggerObservations": config.memory.reflector_trigger_observations,
            "dropperTriggerObservations": config.memory.dropper_trigger_observations,
            "preambleTokenBudget": config.memory.preamble_token_budget,
        },
        "models": {
            "observer": list(config.models.observer),
            "reflector": list(config.models.reflector),
            "dropper": list(config.models.dropper),
        },
        "cooldownSeconds": config.cooldown_seconds,
        "debug": config.debug,
        "workerDisableReasoning": config.worker_disable_reasoning,
    }


def config_to_json(config: BlackholeConfig) -> str:
    """Serialize a BlackholeConfig to a canonical camelCase JSON string."""
    return json.dumps(config_to_dict(config), indent=2)
