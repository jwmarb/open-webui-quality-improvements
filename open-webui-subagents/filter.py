"""
title: Subagents (every model)
author: open-webui-subagents
version: 1.0.0
required_open_webui_version: 0.12.3
description: Gives every model the `subagent` / `subagent_tasks` tools (a herdr-style replacement for the built-in delegate_task) and records each completion's finish_reason so the subagent runtime can continue a reply that hit the token limit. A global Filter.
"""

from __future__ import annotations

import fnmatch
import sys
import time
import types

from pydantic import BaseModel, Field

# The tool and this filter are loaded as two separate dynamic modules in the same
# server process. They share state through one registry module in sys.modules —
# Open WebUI 0.12.3 persists no finish_reason on the message, and the outlet is the
# only place it is visible (measured: docs/PROGRESS.md row 6).
SHARED_MODULE = "owui_subagents_shared"
FINISH_REASON_TTL_SECONDS = 3600
FINISH_REASON_MAX_ENTRIES = 2000


def shared_registry() -> types.ModuleType:
    mod = sys.modules.get(SHARED_MODULE)
    if mod is None:
        mod = types.ModuleType(SHARED_MODULE)
        sys.modules[SHARED_MODULE] = mod
    if not hasattr(mod, "finish_reasons"):
        mod.finish_reasons = {}  # (chat_id, message_id) -> (finish_reason, recorded_at)
    return mod


def record_finish_reason(chat_id: str, message_id: str, reason: str, now: float | None = None) -> None:
    reg = shared_registry().finish_reasons
    now = time.time() if now is None else now
    reg[(chat_id, message_id)] = (reason, now)
    if len(reg) > FINISH_REASON_MAX_ENTRIES:
        cutoff = now - FINISH_REASON_TTL_SECONDS
        for key in [k for k, (_, at) in reg.items() if at < cutoff]:
            reg.pop(key, None)
        while len(reg) > FINISH_REASON_MAX_ENTRIES:
            reg.pop(next(iter(reg)))


class Filter:
    """Adds the subagents tool to every chat request; records finish_reason on the way out."""

    class Valves(BaseModel):
        enabled: bool = Field(default=True, description="Turn the injection off without deleting the function.")
        tool_ids: str = Field(
            default="subagents",
            description="Comma-separated tool ids to add to every chat request (Workspace -> Tools ids).",
        )
        only_models: str = Field(
            default="",
            description="Comma-separated model ids or globs to limit this to. Empty means every model.",
        )
        skip_models: str = Field(
            default="",
            description="Comma-separated model ids or globs that must NOT get the tools (wins over only_models).",
        )

    def __init__(self):
        self.valves = self.Valves()

    @staticmethod
    def _split(value) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        return [part.strip() for part in str(value or "").split(",") if part.strip()]

    @staticmethod
    def _matches(model: str, patterns: list[str]) -> bool:
        return any(fnmatch.fnmatchcase(model, pattern) or model == pattern for pattern in patterns)

    def _applies_to(self, model: str) -> bool:
        if self._matches(model, self._split(self.valves.skip_models)):
            return False
        only = self._split(self.valves.only_models)
        return not only or self._matches(model, only)

    async def inlet(self, body: dict, __user__: dict | None = None) -> dict:
        if not isinstance(body, dict) or not self.valves.enabled:
            return body
        if not self._applies_to(str(body.get("model") or "")):
            return body
        current = body.get("tool_ids")
        current = list(current) if isinstance(current, (list, tuple, set)) else self._split(current)
        body["tool_ids"] = list(dict.fromkeys([*current, *self._split(self.valves.tool_ids)]))
        return body

    async def outlet(self, body: dict, __user__: dict | None = None) -> dict:
        try:
            chat_id, message_id = body.get("chat_id"), body.get("id")
            if chat_id and message_id:
                for message in body.get("messages") or []:
                    if isinstance(message, dict) and message.get("id") == message_id and message.get("finish_reason"):
                        record_finish_reason(str(chat_id), str(message_id), str(message["finish_reason"]))
        except Exception:
            pass  # observation only — never break a completion
        return body
