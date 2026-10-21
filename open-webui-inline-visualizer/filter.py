"""
title: Inline Visualizer (every model)
author: inline-visualizer
version: 1.0.0
required_open_webui_version: 0.10.2
description: Gives every model the Inline Visualizer tools and the Visualize skill without a per-model preset or model entry. A global Filter: on each chat request it adds the tool and skill ids, so whichever model the user picked can draw inline visualizations. Turn it off per model with the valves.
"""

from __future__ import annotations

import fnmatch

from pydantic import BaseModel, Field


class Filter:
    """Adds the visualizer tool + skill to every chat request.

    Open WebUI applies a filter with `is_global = True` to every model, which is
    what makes a per-model attach unnecessary. The injection is a merge: tools
    and skills the user or a model preset already selected are preserved.
    """

    class Valves(BaseModel):
        enabled: bool = Field(
            default=True,
            description="Turn the injection off without deleting or disabling the function.",
        )
        tool_ids: str = Field(
            default="inline_visualizer",
            description="Comma-separated tool ids to add to every chat request (Workspace -> Tools ids).",
        )
        skill_ids: str = Field(
            default="visualize",
            description=(
                "Comma-separated skill ids to add to every chat request (Workspace -> Skills ids). "
                "The skill text is injected into each request, so keep it lean."
            ),
        )
        inject_skill: bool = Field(
            default=True,
            description=(
                "Inject the skill as well as the tools. Off means the model still has the tools but no "
                "design-system guidance unless the user mentions the skill."
            ),
        )
        only_models: str = Field(
            default="",
            description=(
                "Comma-separated model ids or globs (e.g. `qwen*, gpt-*`) to limit this to. "
                "Empty means every model."
            ),
        )
        skip_models: str = Field(
            default="",
            description="Comma-separated model ids or globs that must NOT get the visualizer (wins over only_models).",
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

    def _merge(self, body: dict, key: str, ids: list[str]) -> None:
        current = body.get(key)
        # The client may send a comma string instead of a list.
        current = self._split(current) if not isinstance(current, (list, tuple, set)) else list(current)
        body[key] = list(dict.fromkeys([*current, *ids]))

    async def inlet(self, body: dict, __user__: dict | None = None) -> dict:
        """Attach the tool and skill ids to the outgoing chat request."""
        if not isinstance(body, dict) or not self.valves.enabled:
            return body

        model = str(body.get("model") or "")
        skip = self._split(self.valves.skip_models)
        if skip and self._matches(model, skip):
            return body
        only = self._split(self.valves.only_models)
        if only and not self._matches(model, only):
            return body

        tools = self._split(self.valves.tool_ids)
        if tools:
            self._merge(body, "tool_ids", tools)
        if self.valves.inject_skill:
            skills = self._split(self.valves.skill_ids)
            if skills:
                self._merge(body, "skill_ids", skills)
        return body
