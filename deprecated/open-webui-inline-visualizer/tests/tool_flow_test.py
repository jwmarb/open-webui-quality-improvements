#!/usr/bin/env python
"""Exercise the Tools class itself with a browser-backed fake __event_call__.

The tool decides what the model is told: render, retry, or give up. That logic
is invisible in a render test, so this suite drives it directly, with the real
preflight JavaScript executing in Chromium.

  python tests/tool_flow_test.py
"""

from __future__ import annotations

import asyncio
import json
import sys

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tool  # noqa: E402

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


GOOD = """
<div class="card"><div class="metric">42</div><p class="muted">answer</p></div>
<script>document.querySelector('.metric').textContent = '43';</script>
"""
THROWS = """
<div id="a">x</div>
<script>document.getElementById('missing').textContent = 'boom';</script>
"""


async def main() -> int:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        # Record any prompt submission the preflight frame tries to make.
        await page.evaluate(
            """() => {
                window.__prompts = [];
                window.addEventListener('message', (e) => {
                    const d = e.data || {};
                    if (d.type === 'input:prompt:submit' || d.type === 'input:prompt') window.__prompts.push(d);
                });
            }"""
        )

        async def event_call(event: dict):
            """Stand-in for Open WebUI's websocket `execute` event."""
            if event.get("type") != "execute":
                return None
            code = event["data"]["code"]
            return await page.evaluate("(async () => {" + code + "})()")

        emitted: list[dict] = []

        async def emitter(event: dict):
            emitted.append(event)

        tools = tool.Tools()

        # --- a good widget renders, and is delivered over the embeds event ----
        ctx = await tools.show_widget(
            title="Good", widget_code=GOOD, __event_call__=event_call, __event_emitter__=emitter,
            __message_id__="m-good")
        check(isinstance(ctx, dict) and ctx.get("status") == "ok", "good widget: status ok", str(ctx)[:200])
        check(ctx.get("rendered") is True, "good widget: rendered true")
        check("preflight" not in ctx, "good widget: preflight ran (not skipped)", str(ctx.get("preflight")))
        check(bool(emitted) and emitted[-1]["type"] == "embeds" and len(emitted[-1]["data"]["embeds"]) == 1,
              "good widget: emitted an embeds event", str(emitted[-1:])[:200])
        check("<div id=\"iv-root\">" in emitted[-1]["data"]["embeds"][0],
              "good widget: embed carries the fragment")
        check("data-iv-build" in emitted[-1]["data"]["embeds"][0],
              "good widget: embed is a wrapper document")

        # --- without an emitter it falls back to HTMLResponse -----------------
        response = await tools.show_widget(title="Fallback", widget_code=GOOD, __event_call__=event_call,
                                           __message_id__="m-fallback")
        check(isinstance(response, tuple) and hasattr(response[0], "body"),
              "no emitter: returns (HTMLResponse, context)", type(response).__name__)
        check(response[0].headers.get("Content-Disposition") == "inline",
              "no emitter: Content-Disposition is inline")

        # --- a throwing widget is rejected once, then shown after the budget --
        first = await tools.show_widget(title="Bad", widget_code=THROWS, __event_call__=event_call,
                                        __event_emitter__=emitter, __message_id__="m-bad")
        check(first.get("status") == "error" and first.get("stage") == "preflight",
              "broken widget: first attempt is an error", str(first)[:200])
        check(first.get("not_shown") is True, "broken widget: not_shown is set so the model retries")
        check("properties of null" in json.dumps(first),
              "broken widget: the real browser error reaches the model", json.dumps(first)[:200])

        second = await tools.show_widget(title="Bad", widget_code=THROWS, __event_call__=event_call,
                                         __event_emitter__=emitter, __message_id__="m-bad")
        check(second.get("status") == "error", "broken widget: second attempt is still an error")

        third = await tools.show_widget(title="Bad", widget_code=THROWS, __event_call__=event_call,
                                        __event_emitter__=emitter, __message_id__="m-bad")
        check(third.get("status") == "ok" and third.get("shown_with_errors"),
              "broken widget: third attempt renders anyway (budget spent)", str(third)[:200])

        # --- empty code is a spec error, not a render -------------------------
        empty = await tools.show_widget(title="Empty", widget_code="  ", __event_call__=event_call)
        check(empty.get("status") == "error" and "empty" in json.dumps(empty),
              "empty widget_code: error before rendering", str(empty)[:160])

        # --- a hostile title cannot break out of the wrapper's <script> ------
        evil = await tools.show_widget(
            title='a</script><script>window.PWN=1</script>', widget_code=GOOD,
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-evil")
        embed = emitted[-1]["data"]["embeds"][0]
        # The only safe form is an escaped closing tag: the browser's parser then
        # never ends the script block early.
        check(evil.get("status") == "ok"
              and "<\\/script>" in embed
              and "</script><script>window.PWN" not in embed,
              "title: </script> in the title is escaped",
              str(embed[embed.find("IV.title") : embed.find("IV.title") + 90]))

        # --- malformed arguments do not raise --------------------------------
        bad_height = await tools.show_chart(
            title="H", library="chartjs", height="not-a-number",
            spec=json.dumps({"type": "bar", "data": {"labels": [], "datasets": []}}),
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-h2")
        check(bad_height.get("status") == "ok" and bad_height.get("height") == 340,
              "show_chart: a non-numeric height falls back to 340", str(bad_height)[:120])
        bool_height = await tools.show_chart(
            title="B", library="chartjs", height=True,
            spec=json.dumps({"type": "bar", "data": {"labels": [], "datasets": []}}),
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-h3")
        check(bool_height.get("height") == 340, "show_chart: height=True is not coerced to 1 px",
              str(bool_height.get("height")))
        obj_spec = await tools.show_chart(
            title="O", library="chartjs", spec={"type": "bar", "data": {"labels": ["a"], "datasets": []}},
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-o")
        check(obj_spec.get("status") == "ok", "show_chart: an object spec is accepted", str(obj_spec)[:120])
        num_spec = await tools.show_chart(title="N", library="chartjs", spec=5, __event_call__=event_call)
        check(num_spec.get("status") == "error", "show_chart: a numeric spec is an error, not a crash", str(num_spec)[:120])

        # --- preflight must not fire the widget's side effects ---------------
        loud = await tools.show_widget(
            title="Loud", widget_code="<div>x</div><script>sendPrompt('leak'); window.open('https://example.com');</script>",
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-loud")
        await page.wait_for_timeout(300)
        prompts = await page.evaluate("() => window.__prompts")
        check(loud.get("status") == "ok", "preflight: a widget calling sendPrompt still renders", str(loud)[:120])
        check(prompts == [], "preflight: sendPrompt in the probe frame posts nothing", str(prompts)[:200])

        # --- a *successful* render resets the retry budget -------------------
        good_again = await tools.show_widget(title="Good", widget_code=GOOD, __event_call__=event_call,
                                             __event_emitter__=emitter, __message_id__="m-bad")
        check(good_again.get("status") == "ok", "retry budget: a success on the same message renders")
        after_reset = await tools.show_widget(title="Bad", widget_code=THROWS, __event_call__=event_call,
                                              __event_emitter__=emitter, __message_id__="m-bad")
        check(after_reset.get("status") == "error" and after_reset.get("stage") == "preflight",
              "retry budget: a failure after that success is reported again (budget was reset)",
              str(after_reset)[:140])

        # --- oversized input is refused with a readable error ---------------
        huge = await tools.show_widget(title="Huge", widget_code="<div>" + "x" * (tool.MAX_WIDGET_BYTES + 10) + "</div>",
                                       __event_call__=event_call)
        check(huge.get("status") == "error" and "limit" in json.dumps(huge),
              "oversized widget_code: refused before rendering", str(huge)[:140])
        big_spec = await tools.show_chart(title="Big", library="chartjs",
                                          spec=json.dumps({"type": "bar", "data": {"labels": ["x" * 10], "datasets": []}}) + " " * (tool.MAX_SPEC_BYTES),
                                          __event_call__=event_call)
        check(big_spec.get("status") == "error" and big_spec.get("stage") == "spec",
              "oversized spec: refused as a spec error", str(big_spec)[:140])

        # --- a full document is unwrapped, not rendered nested ---------------
        doc = await tools.show_widget(
            title="Document", widget_code="<!DOCTYPE html><html><head><style>b{}</style></head>"
                                          "<body><p>hi</p></body></html>",
            __event_call__=event_call, __event_emitter__=emitter, __message_id__="m-doc")
        embed = emitted[-1]["data"]["embeds"][0]
        check(doc.get("status") == "ok" and embed.count("<html") == 1,
              "full document: unwrapped into a single wrapper", str(embed.count("<html")))

        # --- show_chart: bad JSON, bad library, good mermaid ------------------
        bad_json = await tools.show_chart(title="x", library="chartjs", spec="{oops}", __event_call__=event_call)
        check(bad_json.get("status") == "error" and bad_json.get("stage") == "spec",
              "show_chart: invalid JSON is a spec error", str(bad_json)[:160])
        check("line 1" in json.dumps(bad_json), "show_chart: the JSON error names the position")

        bad_lib = await tools.show_chart(title="x", library="nope", spec="{}", __event_call__=event_call)
        check(bad_lib.get("status") == "error" and bad_lib.get("stage") == "library",
              "show_chart: unknown library is a library error", str(bad_lib)[:160])

        mmd = await tools.show_chart(title="flow", library="mermaid", spec="graph LR\n A-->B",
                                     __event_call__=event_call, __event_emitter__=emitter,
                                     __message_id__="m-mmd")
        check(mmd.get("status") == "ok" and mmd.get("library") == "mermaid", "show_chart: mermaid renders")
        check("graph LR" in emitted[-1]["data"]["embeds"][0], "show_chart: mermaid source reaches the document")

        height = await tools.show_chart(title="h", library="chartjs",
                                        spec=json.dumps({"type": "bar", "data": {"labels": [], "datasets": []}}),
                                        height=5000, __event_call__=event_call, __event_emitter__=emitter,
                                        __message_id__="m-h")
        check(height.get("height") == 900, "show_chart: height is clamped", str(height.get("height")))

        # --- no browser: preflight is skipped and says so --------------------
        async def no_browser(event):
            raise TimeoutError("no page")

        skipped = await tools.show_widget(title="NoPage", widget_code=GOOD, __event_call__=no_browser,
                                          __event_emitter__=emitter, __message_id__="m-nopage")
        check(skipped.get("status") == "ok" and skipped.get("preflight") == "skipped",
              "no browser: preflight skipped and reported", str(skipped)[:160])

        # --- preflight can be turned off entirely ----------------------------
        tools.valves.preflight = False
        off = await tools.show_widget(title="NoPreflight", widget_code=THROWS, __event_call__=event_call,
                                      __event_emitter__=emitter, __message_id__="m-off")
        check(off.get("status") == "ok", "preflight off: a broken widget is still delivered", str(off)[:120])
        tools.valves.preflight = True

        # --- valves reach the document ---------------------------------------
        tools.valves.show_toolbar = False
        no_bar = await tools.show_widget(title="NoBar", widget_code=GOOD, __event_call__=event_call,
                                         __event_emitter__=emitter, __message_id__="m-nobar")
        check('data-toolbar="off"' in emitted[-1]["data"]["embeds"][0], "toolbar valve reaches the document")
        tools.valves.show_toolbar = True

        await browser.close()

    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
