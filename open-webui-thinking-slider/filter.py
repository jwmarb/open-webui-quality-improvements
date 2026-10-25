"""
title: Thinking Slider
author: open-webui-quality-improvements
version: 0.3.0
required_open_webui_version: 0.12.3
description: Translates the Thinking slider (a 0-100 thinking_level from the chat toolbar's Model controls) into the reasoning parameter each model's route actually honours.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping

from pydantic import BaseModel, Field

log = logging.getLogger("thinking_slider_filter")

# ---------------------------------------------------------------------------
# Profiles
#
# Every step below was measured on the target instance (Open WebUI 0.12.3 ->
# LiteLLM) by counting reasoning tokens; see docs/PROBE.md for the numbers. A
# knob only appears here if it changed the model's reasoning and the provider
# accepted it. Routes matter more than families: the same Qwen release behaves
# differently behind llama.cpp, OpenRouter or a proxy that strips params, so
# rules match deployed model ids, not just vendor prefixes.
#
# The installer reads PROFILE_RULES and PROFILES with `ast.literal_eval`, so both
# must stay plain literals.
# ---------------------------------------------------------------------------

#: (profile, regex on the lower-cased model id). First match wins.
PROFILE_RULES = (
    # Claude 4+ on Bedrock: reasoning_effort none..max scales thinking.
    ("claude", r"^anthropic/claude-(opus|sonnet)-[4-9]|^anthropic/claude-haiku-4"),
    # OpenRouter models whose thinking follows the `reasoning` object.
    ("openrouter", r"^openai/gpt-6-|^qwen/qwen3\.8-omni-|^xiaomi/mimo-v2|^anthropic/claude-haiku-5"),
    ("gpt-oss", r"^openai/gpt-oss-"),
    ("deepseek", r"^deepseek/deepseek-v4-"),
    # llama.cpp with reasoning_effort allowed; this build rejects `high`/`minimal`.
    ("qwen3.8-llamacpp", r"^qwen/qwen3\.8-27b$"),
    # llama.cpp chat templates where only enable_thinking works.
    ("chat-template", r"^qwen/qwen3\.6-35b-a3b$|^accio-lab/occamy-|^apodex/apodex-1\.1-mini$"),
    ("spark", r"^xhtoken/spark-x2\.6-"),
    ("ling", r"^inclusionai/ling-"),
    # Reasoning is mandatory on OpenRouter, so no Off step.
    ("muse", r"^meta/muse-spark-"),
    # Gemma 4 on Bedrock thinks only when asked.
    ("gemma", r"^google/gemma-4-31b$"),
)

#: Per profile: the slider steps (key, label, thinking_level, provider params) and the
#: default step key. A default is applied to every request until the user moves the
#: slider, overriding whatever a client sent, so every profile leaves it None: an
#: untouched slider sends nothing and the model keeps its own behaviour.
PROFILES = {
    "claude": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning_effort": "none"}),
            ("low", "Low", 25, {"reasoning_effort": "low"}),
            ("medium", "Medium", 50, {"reasoning_effort": "medium"}),
            ("high", "High", 75, {"reasoning_effort": "high"}),
            ("max", "Max", 100, {"reasoning_effort": "max"}),
        ),
    },
    "openrouter": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning": {"enabled": False}}),
            ("low", "Low", 25, {"reasoning": {"effort": "low"}}),
            ("medium", "Medium", 50, {"reasoning": {"effort": "medium"}}),
            ("high", "High", 75, {"reasoning": {"effort": "high"}}),
            ("max", "Max", 100, {"reasoning": {"effort": "xhigh"}}),
        ),
    },
    "gpt-oss": {
        "default": None,
        "steps": (
            ("low", "Low", 25, {"reasoning_effort": "low"}),
            ("medium", "Medium", 50, {"reasoning_effort": "medium"}),
            ("high", "High", 75, {"reasoning_effort": "high"}),
        ),
    },
    "deepseek": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning_effort": "none"}),
            ("low", "Low", 25, {"reasoning_effort": "low"}),
            ("high", "High", 75, {"reasoning_effort": "high"}),
            ("max", "Max", 100, {"reasoning_effort": "max"}),
        ),
    },
    "qwen3.8-llamacpp": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning_effort": "none"}),
            ("low", "Low", 25, {"reasoning_effort": "low"}),
            ("medium", "Medium", 50, {"reasoning_effort": "medium"}),
            ("max", "Max", 100, {"reasoning_effort": "xhigh"}),
        ),
    },
    "chat-template": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"chat_template_kwargs": {"enable_thinking": False}}),
            ("on", "On", 100, {"chat_template_kwargs": {"enable_thinking": True}}),
        ),
    },
    "spark": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning_effort": "none"}),
            ("low", "Low", 25, {"reasoning_effort": "low"}),
            ("high", "High", 75, {"reasoning_effort": "high"}),
        ),
    },
    "ling": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning": {"enabled": False}}),
            ("on", "On", 100, {"reasoning": {"enabled": True}}),
        ),
    },
    "muse": {
        "default": None,
        "steps": (
            ("low", "Low", 25, {"reasoning": {"effort": "low"}}),
            ("medium", "Medium", 50, {"reasoning": {"effort": "medium"}}),
            ("high", "High", 75, {"reasoning": {"effort": "high"}}),
        ),
    },
    "gemma": {
        "default": None,
        "steps": (
            ("off", "Off", 0, {"reasoning_effort": "none"}),
            ("on", "On", 100, {"reasoning_effort": "high"}),
        ),
    },
}

_COMPILED_RULES = tuple((profile, re.compile(pattern)) for profile, pattern in PROFILE_RULES)


def detect_profile(model_id: str) -> str | None:
    """Return the profile name for a model id, or None when thinking can't be controlled."""
    mid = (model_id or "").strip().lower()
    for profile, pattern in _COMPILED_RULES:
        if pattern.search(mid):
            return profile
    return None


# ---------------------------------------------------------------------------
# Translation
# ---------------------------------------------------------------------------


def translate(profile: str, level: int) -> dict[str, Any]:
    """Provider params for a 0-100 level: the step nearest the level (ties go to the
    lower step, so an in-between value never asks for more thinking than either side)."""
    spec = PROFILES.get(profile)
    if not spec:
        return {}
    steps = spec["steps"]
    best = min(steps, key=lambda step: (abs(step[2] - level), step[2]))
    return json.loads(json.dumps(best[3]))  # a copy: callers may mutate it


def parse_level(value: Any) -> int | None:
    """0-100 int from a number or numeric string; None when it isn't one."""
    if isinstance(value, bool):
        return None
    try:
        level = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, min(100, level))


def _as_dict(value: Any) -> dict | None:
    """A dict param as stored by Open WebUI: a dict, or a JSON object string."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return dict(value) if isinstance(value, Mapping) else None


def apply_params(body: dict, params: Mapping[str, Any]) -> None:
    """Write provider params into the body. Dict-valued params (chat_template_kwargs,
    reasoning) are merged one level deep so keys an admin preset set survive; for the
    `reasoning` object the switch keys replace each other (`enabled` vs `effort`)."""
    for key, value in params.items():
        if isinstance(value, Mapping):
            merged = _as_dict(body.get(key)) or {}
            if key == "reasoning":
                for switch in ("enabled", "effort", "max_tokens"):
                    merged.pop(switch, None)
            merged.update(value)
            body[key] = merged
        else:
            body[key] = value


# ---------------------------------------------------------------------------
# Filter plugin
# ---------------------------------------------------------------------------


class Filter:
    """Global inlet filter: `thinking_level` (0-100) -> provider reasoning parameters."""

    class Valves(BaseModel):
        enabled: bool = Field(default=True, description="Master switch for the Thinking Slider filter")
        excluded_models: str = Field(
            default="",
            description=(
                "Comma-separated model ids the filter leaves alone (thinking_level is still stripped). "
                "Their slider stays visible; delete it under Workspace > Models if unwanted."
            ),
        )
        debug: bool = Field(default=False, description="Log each translation")

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        known = set(self.Valves.model_fields)
        self.valves = self.Valves.model_validate({k: v for k, v in (config or {}).items() if k in known})

    def _excluded(self, model_id: str) -> bool:
        return model_id in {m.strip() for m in self.valves.excluded_models.split(",") if m.strip()}

    async def inlet(
        self,
        body: dict,
        __user__: Mapping[str, object] | None = None,
        __metadata__: Mapping[str, object] | None = None,
        __model__: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict:
        """Open WebUI merges the slider's custom param into the body before inlet
        filters run, so `thinking_level` arrives as a top-level key (inside `options`
        for Ollama-owned models). It is always removed: it is not a provider parameter."""
        try:
            raw = body.pop("thinking_level", None)
            options = body.get("options")
            if isinstance(options, dict) and "thinking_level" in options:
                options_raw = options.pop("thinking_level")
                raw = options_raw if raw is None else raw
            if raw is None or not self.valves.enabled:
                return body
            level = parse_level(raw)
            model_id = str(body.get("model") or "")
            if level is None or not model_id or self._excluded(model_id):
                return body
            profile = detect_profile(model_id)
            if profile is None:
                if self.valves.debug:
                    log.info("thinking_slider: %s has no thinking profile; level %s dropped", model_id, level)
                return body
            params = translate(profile, level)
            apply_params(body, params)
            if self.valves.debug:
                log.info("thinking_slider: %s [%s] level %d -> %s", model_id, profile, level, params)
            return body
        except Exception as exc:  # never break a chat over a thinking preference
            log.warning("thinking_slider_filter error: %s", exc)
            return body
