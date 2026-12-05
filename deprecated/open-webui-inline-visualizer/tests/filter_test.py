#!/usr/bin/env python
"""Unit tests for filter.py — the reason no model entry is needed.

A global Open WebUI filter runs `inlet(body)` for every chat request. These
tests pin the injection rules without a server: the merge must be additive,
per-model valves must win, and a disabled filter must be invisible.

  python tests/filter_test.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("iv_filter", ROOT / "filter.py")
iv_filter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iv_filter)

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


async def main() -> int:
    def fresh() -> object:
        flt = iv_filter.Filter()
        return flt

    # 1. the default: any model gets the tool and the skill
    flt = fresh()
    body = await flt.inlet({"model": "qwen3.8-27b", "messages": []})
    check(body["tool_ids"] == ["inline_visualizer"], "default: tool id injected for a base model", str(body.get("tool_ids")))
    check(body["skill_ids"] == ["visualize"], "default: skill id injected", str(body.get("skill_ids")))

    # 2. a different model is treated identically (no per-model config)
    for model in ("gpt-6", "llama3:70b", "some-preset-id"):
        body = await fresh().inlet({"model": model})
        check(body.get("tool_ids") == ["inline_visualizer"], f"default: {model} gets the tool")

    # 3. tools/skills the user or a preset already selected are preserved, no duplicates
    body = await fresh().inlet({"model": "m", "tool_ids": ["web_search", "inline_visualizer"],
                                "skill_ids": ["other"]})
    check(body["tool_ids"] == ["web_search", "inline_visualizer"], "merge: existing tools kept, no duplicate",
          str(body["tool_ids"]))
    check(body["skill_ids"] == ["other", "visualize"], "merge: existing skills kept", str(body["skill_ids"]))

    # 4. a comma string (older clients) is accepted
    body = await fresh().inlet({"model": "m", "tool_ids": "web_search, time"})
    check(body["tool_ids"] == ["web_search", "time", "inline_visualizer"],
          "merge: comma-string tool_ids handled", str(body["tool_ids"]))

    # 5. disabled is invisible
    flt = fresh()
    flt.valves.enabled = False
    body = await flt.inlet({"model": "m"})
    check("tool_ids" not in body and "skill_ids" not in body, "valve: enabled=False injects nothing", str(body))

    # 6. inject_skill=False leaves the tools
    flt = fresh()
    flt.valves.inject_skill = False
    body = await flt.inlet({"model": "m"})
    check(body.get("tool_ids") == ["inline_visualizer"] and "skill_ids" not in body,
          "valve: inject_skill=False injects tools only", str(body))

    # 7. only_models / skip_models globs
    flt = fresh()
    flt.valves.only_models = "qwen*, gpt-6"
    check((await flt.inlet({"model": "qwen3.8-27b"})).get("tool_ids") == ["inline_visualizer"],
          "valve: only_models match injects")
    check("tool_ids" not in await flt.inlet({"model": "llama3:70b"}),
          "valve: only_models non-match does not inject")

    flt = fresh()
    flt.valves.skip_models = "gpt-*"
    check("tool_ids" not in await flt.inlet({"model": "gpt-6"}), "valve: skip_models wins")
    check((await flt.inlet({"model": "qwen3.8-27b"})).get("tool_ids") == ["inline_visualizer"],
          "valve: skip_models leaves others alone")

    # 8. custom ids
    flt = fresh()
    flt.valves.tool_ids = "my_tool, other_tool"
    flt.valves.skill_ids = "my_skill"
    body = await flt.inlet({"model": "m"})
    check(body["tool_ids"] == ["my_tool", "other_tool"], "valve: tool_ids is configurable", str(body["tool_ids"]))
    check(body["skill_ids"] == ["my_skill"], "valve: skill_ids is configurable", str(body["skill_ids"]))

    # 9. odd bodies do not raise
    check(await fresh().inlet({}) == {"tool_ids": ["inline_visualizer"], "skill_ids": ["visualize"]},
          "robust: a body without a model still gets the ids")
    check(await fresh().inlet("nope") == "nope", "robust: a non-dict body is returned untouched")

    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
