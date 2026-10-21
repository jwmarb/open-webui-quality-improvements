#!/usr/bin/env python
"""Filter tests (no Open WebUI). python tests/test_filter.py"""
import asyncio, importlib.util, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("subagents_filter", ROOT / "filter.py")
F = importlib.util.module_from_spec(spec); spec.loader.exec_module(F)
PASSED, FAILED = [], []

def check(name, cond, detail=""):
    (PASSED if cond else FAILED).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))

async def main():
    f = F.Filter()
    b = await f.inlet({"model": "m", "tool_ids": ["a"], "x": 1})
    check("inlet: merges, keeps order and unrelated keys", b["tool_ids"] == ["a", "subagents"] and b["x"] == 1, b)
    check("inlet: idempotent", (await f.inlet({"model": "m", "tool_ids": ["subagents"]}))["tool_ids"] == ["subagents"])
    check("inlet: missing list", (await f.inlet({"model": "m"}))["tool_ids"] == ["subagents"])
    check("inlet: comma string", (await f.inlet({"model": "m", "tool_ids": "a, b"}))["tool_ids"] == ["a", "b", "subagents"])
    check("inlet: malformed body passes through", await f.inlet("nope") == "nope")
    f.valves.enabled = False
    check("inlet: disabled", "tool_ids" not in await f.inlet({"model": "m"}))
    f.valves.enabled = True; f.valves.only_models = "qwen*"
    check("inlet: only_models excludes", "tool_ids" not in await f.inlet({"model": "gpt"}))
    check("inlet: only_models glob includes", "tool_ids" in await f.inlet({"model": "qwen3"}))
    f.valves.skip_models = "qwen3"
    check("inlet: skip wins over only", "tool_ids" not in await f.inlet({"model": "qwen3"}))
    f.valves.only_models = f.valves.skip_models = ""

    reg = F.shared_registry()
    reg.finish_reasons.clear()
    body = {"chat_id": "c", "id": "m2", "messages": [{"id": "m1", "finish_reason": "stop"}, {"id": "m2", "finish_reason": "length"}]}
    out = await f.outlet(body)
    check("outlet: returns the body unchanged", out is body)
    check("outlet: records the finish_reason of the target message", reg.finish_reasons.get(("c", "m2"), (None,))[0] == "length", reg.finish_reasons)
    check("outlet: other messages ignored", ("c", "m1") not in reg.finish_reasons)
    check("outlet: garbage never raises", await f.outlet({"messages": "x", "chat_id": "c", "id": "z"}) is not None)

    # The tool reads the same registry (two dynamically-loaded modules, one process).
    tspec = importlib.util.spec_from_file_location("subagents_tool_f", ROOT / "tool.py")
    T = importlib.util.module_from_spec(tspec); sys.modules["subagents_tool_f"] = T; tspec.loader.exec_module(T)
    check("shared: the tool takes what the filter recorded (once)", T.take_finish_reason("c", "m2") == "length" and T.take_finish_reason("c", "m2") is None)

    reg.finish_reasons.clear()
    for i in range(F.FINISH_REASON_MAX_ENTRIES + 10):
        F.record_finish_reason("c", str(i), "stop", now=float(i))
    check("registry: bounded", len(reg.finish_reasons) <= F.FINISH_REASON_MAX_ENTRIES)

asyncio.run(main())
print(f"\n{len(PASSED)}/{len(PASSED) + len(FAILED)} checks passed")
sys.exit(1 if FAILED else 0)
