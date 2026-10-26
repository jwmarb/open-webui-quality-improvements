"""
title: Blackhole
author: open-webui-blackhole
version: 0.1.1
required_open_webui_version: 0.12.3
description: Deterministic conversation compaction and session-aware observational memory for Open WebUI.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Coroutine, Mapping

from pydantic import BaseModel, Field

try:
    from open_webui_blackhole.config import (
        BlackholeConfig,
        config_to_json,
        parse_config,
    )
    from open_webui_blackhole.compile import compile_values, estimate_tokens
    from open_webui_blackhole.host import (
        BACKGROUND_TASKS,
        HostReplay,
        build_transcript,
        is_saved_chat_id,
        load_host_replay,
    )
    from open_webui_blackhole.ledger import LedgerStore, create_openwebui_store
    from open_webui_blackhole.om.model_call import create_openwebui_adapter, resolve_context_window
    from open_webui_blackhole.om.projection import project_ledger, render_preamble
    from open_webui_blackhole.om.runtime import (
        RuntimeDependencies,
        run_cycle,
        should_observe,
        unobserved_entries,
    )

    _CORE = True
except Exception:  # missing OR broken core: the plugin still loads and is a no-op
    _CORE = False

log = logging.getLogger("blackhole_filter")

# Strong references to background tasks (the event loop only holds weak refs).
# The set lives in the installed core package, not in this file: Open WebUI
# re-execs this file into a fresh module when its content changes, which would
# drop a module-level set and let in-flight tasks be garbage-collected.
_TASKS: "set[asyncio.Task[Any]]" = BACKGROUND_TASKS if _CORE else set()


def _schedule_background(coro: Coroutine[Any, Any, Any]) -> None:
    """Fire-and-forget: create a task and hold a strong reference until done."""
    task: asyncio.Task[Any] = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _split_models(s: str) -> list[str]:
    """Comma-split a model string, trimming whitespace and dropping empties."""
    return [m.strip() for m in s.split(",") if m.strip()]


def valves_to_config(valves: "Filter.Valves") -> "BlackholeConfig":
    """Build a ``BlackholeConfig`` from flat Valves fields.

    ``compact_after_tokens <= 0`` maps to ``None`` (use the ratio).
    Model strings are comma-split, trimmed, and empties dropped.
    The result goes through ``parse_config`` for per-field fallback and
    the cooldown floor.
    """
    if not _CORE:
        raise RuntimeError("open_webui_blackhole core package not available")
    data: dict[str, object] = {
        "compaction": {
            "enabled": valves.compaction_enabled,
            "compactAfterTokens": None if valves.compact_after_tokens <= 0 else valves.compact_after_tokens,
            "compactAfterRatio": valves.compact_after_ratio,
            "compactReserveTokens": valves.compact_reserve_tokens,
            "keepRecentMessages": valves.keep_recent_messages,
        },
        "memory": {
            "enabled": valves.memory_enabled,
            "observerThresholdTokens": valves.observer_threshold_tokens,
            "observerMaxObservations": valves.observer_max_observations,
            "reflectorTriggerObservations": valves.reflector_trigger_observations,
            "dropperTriggerObservations": valves.dropper_trigger_observations,
            "preambleTokenBudget": valves.preamble_token_budget,
        },
        "models": {
            "observer": _split_models(valves.observer_models),
            "reflector": _split_models(valves.reflector_models),
            "dropper": _split_models(valves.dropper_models),
        },
        "cooldownSeconds": valves.cooldown_seconds,
        "debug": valves.debug,
        "workerDisableReasoning": valves.worker_disable_reasoning,
    }
    return parse_config(data)


class Filter:
    """Open WebUI Filter plugin for blackhole compaction and memory."""

    class Valves(BaseModel):
        """Flat Valves for the Open WebUI filter settings UI.

        Each field maps to a canonical config key. The ``priority`` field
        is consumed by Open WebUI's filter ordering and is not part of the
        blackhole config.
        """

        priority: int = Field(
            default=0,
            description="Open WebUI filter priority (lower runs first); not part of the blackhole config",
        )
        compaction_enabled: bool = Field(
            default=True,
            description="Enable deterministic conversation compaction",
        )
        compact_after_tokens: int = Field(
            default=24000,
            description="Token threshold for compaction; 0 or negative means use the ratio instead",
        )
        compact_after_ratio: float = Field(
            default=0.75,
            description="Fraction of context window for the compaction trigger",
        )
        compact_reserve_tokens: int = Field(
            default=4000,
            description="Tokens reserved for the compaction block",
        )
        keep_recent_messages: int = Field(
            default=6,
            description="Number of recent messages to preserve verbatim",
        )
        memory_enabled: bool = Field(
            default=True,
            description="Enable observational memory workers",
        )
        observer_threshold_tokens: int = Field(
            default=8000,
            description="Unobserved tokens before the observer runs",
        )
        observer_max_observations: int = Field(
            default=40,
            description="Max observations per observer run",
        )
        reflector_trigger_observations: int = Field(
            default=12,
            description="New observations before the reflector runs",
        )
        dropper_trigger_observations: int = Field(
            default=25,
            description="Active observations before the dropper runs",
        )
        preamble_token_budget: int = Field(
            default=1500,
            description="Token budget for the memory preamble injected into the context",
        )
        observer_models: str = Field(
            default="",
            description="Comma-separated observer model ids; empty inherits the chat's model",
        )
        reflector_models: str = Field(
            default="",
            description="Comma-separated reflector model ids; empty inherits the chat's model",
        )
        dropper_models: str = Field(
            default="",
            description="Comma-separated dropper model ids; empty inherits the chat's model",
        )
        cooldown_seconds: int = Field(
            default=60,
            description="Cooldown duration after a worker failure, in seconds",
        )
        debug: bool = Field(
            default=False,
            description="Enable debug logging",
        )
        worker_disable_reasoning: bool = Field(
            default=True,
            description=(
                "Ask worker models not to reason (reasoning_effort: none; think: false for Ollama) so cheap "
                "reasoning models return JSON instead of spending the whole budget thinking. A model that "
                "rejects the option (400/422) is retried once without it, then sent without it for an hour."
            ),
        )

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        # No `toggle` attribute: Open WebUI 0.12.3 only puts filters that define `toggle` behind a
        # per-chat switch, so a global Blackhole filter runs in every chat of every model.
        # Turn parts off with the compaction_enabled / memory_enabled valves.
        known_fields = set(self.Valves.model_fields)
        filtered = {k: v for k, v in (config or {}).items() if k in known_fields}
        self.valves = self.Valves.model_validate(filtered)

        self._store: "LedgerStore | None" = None
        self._store_created = False
        self._last_config_json: str | None = None

        # Injectable seams with production defaults.
        if _CORE:
            self._store_factory = create_openwebui_store
            self._adapter_factory = create_openwebui_adapter
            self._replay_factory = load_host_replay
        else:
            self._store_factory = lambda: None
            self._adapter_factory = lambda app, user, disable_reasoning=True: None
            self._replay_factory = lambda: None
        self._clock = time.time
        self._schedule = _schedule_background

    def _get_store(self) -> "LedgerStore | None":
        """Lazily create and cache the store. A ``None`` result is cached too."""
        if not self._store_created:
            self._store = self._store_factory()
            self._store_created = True
        return self._store

    async def _maybe_write_config(self, config: "BlackholeConfig") -> None:
        """Write config to the store if it changed since the last write."""
        store = self._get_store()
        if store is None:
            return
        json_str = config_to_json(config)
        if json_str != self._last_config_json:
            try:
                await asyncio.to_thread(store.write_config, config)
            except Exception as exc:
                log.debug("config write failed: %s", exc)
                return  # cache untouched, so the next call retries
            # Cache only after a successful write: two concurrent requests with
            # different valves then just write twice, and the last JSON written
            # is never mistaken for one that never landed.
            self._last_config_json = json_str

    async def inlet(
        self,
        body: dict[str, object],
        __user__: Mapping[str, object] | None = None,
        __metadata__: Mapping[str, object] | None = None,
        __model__: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict[str, object]:
        try:
            if not _CORE:
                log.warning("open_webui_blackhole core not available; filter is a no-op")
                return body

            config = valves_to_config(self.valves)
            await self._maybe_write_config(config)

            chat_id = str((__metadata__ or {}).get("chat_id", ""))
            saved = is_saved_chat_id(chat_id)

            messages = body.get("messages")
            if not isinstance(messages, list):
                return body

            # Force compaction (one-shot flag, consumed only when compaction is enabled).
            force = False
            if config.compaction.enabled and saved:
                store = self._get_store()
                if store is not None:
                    force = await asyncio.to_thread(store.consume_force_compact, chat_id)

            # Compaction.
            compacted = False
            if config.compaction.enabled:
                context_window = resolve_context_window(__model__)
                view = compile_values(messages, config.compaction, context_window, force)
                values = list(view.values)
                compacted = view.compacted
            else:
                values = list(messages)

            # Preamble (memory section).
            preamble_inserted = False
            if config.memory.enabled and saved:
                store = self._get_store()
                if store is not None:
                    entries = await asyncio.to_thread(store.list_entries, chat_id)
                    projection = project_ledger(entries, "compaction")
                    preamble = render_preamble(projection, config.memory.preamble_token_budget)
                    if preamble:
                        # Insert right after the leading system run (before the
                        # first non-system message, or at the end if all are system).
                        insert_at = 0
                        while insert_at < len(values) and values[insert_at].get("role") == "system":
                            insert_at += 1
                        values.insert(insert_at, {"role": "system", "content": preamble})
                        preamble_inserted = True

            if not compacted and not preamble_inserted:
                return body
            return {**body, "messages": values}
        except Exception as exc:
            log.debug("inlet filter error: %s", exc)
            return body

    async def outlet(
        self,
        body: dict[str, object],
        __user__: Mapping[str, object] | None = None,
        __metadata__: Mapping[str, object] | None = None,
        __model__: Mapping[str, object] | None = None,
        __request__: Any = None,
        **kwargs: Any,
    ) -> dict[str, object]:
        try:
            if not _CORE:
                log.warning("open_webui_blackhole core not available; filter is a no-op")
                return body

            config = valves_to_config(self.valves)
            await self._maybe_write_config(config)

            chat_id = body.get("chat_id", "")
            if not isinstance(chat_id, str):
                return body
            if not is_saved_chat_id(chat_id):
                return body
            if not config.memory.enabled:
                return body

            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                return body

            # The last message must be the assistant response we just got.
            last = messages[-1]
            if not isinstance(last, Mapping):
                return body
            if last.get("role") != "assistant":
                return body
            if last.get("id") != body.get("id"):
                return body
            if not last.get("content") and not last.get("output"):
                return body

            store = self._get_store()
            if store is None:
                return body

            replay = self._replay_factory()
            if replay is None:
                return body

            transcript = build_transcript(messages, __model__, replay)
            if transcript is None:
                return body

            if __request__ is None:
                return body
            adapter = self._adapter_factory(__request__.app, __user__, config.worker_disable_reasoning)
            if adapter is None:
                return body

            state = await asyncio.to_thread(store.get_state, chat_id)
            unobserved = unobserved_entries(transcript, state)
            tokens = estimate_tokens([e.message for e in unobserved])
            now = self._clock()
            if not should_observe(state, tokens, config, now):
                return body

            deps = RuntimeDependencies(
                config=config,
                store=store,
                adapters=[adapter],
                models=__request__.app.state.MODELS,
                clock=self._clock,
            )
            raw_user_id = __user__.get("id") if __user__ and isinstance(__user__, Mapping) else None
            user_id: str | None = raw_user_id if isinstance(raw_user_id, str) else None
            model_id: str = str(body.get("model", ""))

            self._schedule(run_cycle(chat_id, user_id, model_id, transcript, deps))

            return body
        except Exception as exc:
            log.debug("outlet filter error: %s", exc)
            return body
