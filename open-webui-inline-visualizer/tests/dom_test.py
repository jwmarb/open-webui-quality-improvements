#!/usr/bin/env python
"""Assertions that a screenshot cannot make: tokens, bridges, height, CSP, preflight.

Runs the widget in the same opaque-origin sandbox Open WebUI uses and checks
computed styles and message traffic. No fixture here needs a CDN, so this
suite is fast and works offline.
"""

from __future__ import annotations

import asyncio
import html
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tool  # noqa: E402

PARENT = """<!DOCTYPE html>
<html><head><meta charset="utf-8"></head><body>
<script>
  window.__events = [];
  window.addEventListener('message', function (e) {
    var d = e.data || {};
    if (d.__iv || d.type === 'input:prompt:submit' || d.type === 'input:prompt') window.__events.push(d);
  });
</script>
<iframe id="frame" sandbox="allow-scripts" srcdoc="__SRCDOC__"></iframe>
</body></html>"""

results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -> {detail}"))


BODY = """
<div class="card" id="card">
  <div class="metric" id="metric">42</div>
  <div class="muted" id="muted">caption</div>
</div>
<svg id="svg" viewBox="0 0 200 60"><path id="arrow" class="arr" d="M10 30 H120"/></svg>
<button id="ask" onclick="sendPrompt('why?')">ask</button>
<button id="fill" onclick="fillPrompt('draft')">fill</button>
<button id="save" onclick="saveState('k', 7)">save</button>
<button id="load" onclick="var v=loadState('k','none'); document.getElementById('metric').textContent=String(v)">load</button>
<button id="wide" onclick="var d=document.createElement('div'); d.style.height='300px'; d.textContent='tall'; document.body.appendChild(d)">grow</button>
"""


async def main() -> int:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--use-gl=swiftshader"])
        page = await browser.new_page(viewport={"width": 800, "height": 700})
        pageerrors: list[str] = []
        page.on("pageerror", lambda e: pageerrors.append(str(e)))

        async def load(doc: str) -> "object":
            await page.set_content(PARENT.replace("__SRCDOC__", html.escape(doc, quote=True)))
            await page.wait_for_timeout(700)
            return [f for f in page.frames if f != page.main_frame][0]

        async def frame_eval(frame, expr):
            return await frame.evaluate(expr)

        # ---- theme tokens -------------------------------------------------
        for theme, expected_rgb in (("light", (31, 41, 55)), ("dark", (231, 233, 238))):
            doc = tool.build_document(BODY, "tokens", theme=theme)
            frame = await load(doc)
            got = await frame_eval(
                frame,
                """() => {
                  const cs = getComputedStyle(document.body);
                  const m = cs.color.match(/\\d+/g).map(Number);
                  const card = getComputedStyle(document.getElementById('card'));
                  return { color: m, bodyBg: cs.backgroundColor,
                           cardBg: card.backgroundColor, radius: card.borderTopLeftRadius,
                           metric: getComputedStyle(document.getElementById('metric')).fontSize,
                           muted: getComputedStyle(document.getElementById('muted')).color,
                           htmlTheme: document.documentElement.getAttribute('data-theme') };
                }""",
            )
            check(got["color"][:3] == list(expected_rgb), f"{theme}: body text is the token color", str(got["color"]))
            check("rgba(0, 0, 0, 0)" in got["bodyBg"] or got["bodyBg"] == "transparent", f"{theme}: page background is transparent", got["bodyBg"])
            check(got["cardBg"] != got["bodyBg"], f"{theme}: card surface differs from page", got["cardBg"])
            check(got["radius"] == "12px", f"{theme}: card radius is 12px", got["radius"])
            check(got["metric"] == "26.4px", f"{theme}: metric is 1.65rem", got["metric"])
            check(got["htmlTheme"] == theme, f"{theme}: data-theme attribute", got["htmlTheme"])

        # ---- SVG utilities -------------------------------------------------
        doc = tool.build_document(BODY, "svg")
        frame = await load(doc)
        svg = await frame_eval(
            frame,
            """() => {
              const a = document.getElementById('arrow');
              const cs = getComputedStyle(a);
              return { marker: cs.markerEnd, strokeWidth: cs.strokeWidth, fill: cs.fill,
                       defs: !!document.getElementById('iv-arrow'),
                       markerFill: document.querySelector('#iv-arrow path').getAttribute('fill') };
            }""",
        )
        check("iv-arrow" in svg["marker"], "svg: .arr points at the shared arrow marker", str(svg["marker"]))
        check(svg["defs"], "svg: marker defs are injected")
        check(svg["markerFill"] == "context-stroke", "svg: marker inherits stroke color", str(svg["markerFill"]))
        check(svg["fill"] == "none", "svg: .arr has fill none (paths default to black)", str(svg["fill"]))

        # ---- ramps actually apply ------------------------------------------
        ramps = await frame_eval(
            frame,
            """() => {
              const out = {};
              for (const name of ['purple','teal','coral','pink','gray','blue','green','amber','red']) {
                const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
                g.setAttribute('class', 'c-' + name);
                const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
                rect.setAttribute('class', 'box'); rect.setAttribute('width', '10'); rect.setAttribute('height', '10');
                g.appendChild(rect);
                document.getElementById('svg').appendChild(g);
                out[name] = getComputedStyle(rect).fill;
                g.remove();
              }
              return out;
            }""",
        )
        distinct = len(set(ramps.values()))
        check(distinct == 9, "ramps: all nine ramps resolve to distinct fills", f"{distinct} distinct: {ramps}")
        check(ramps["gray"] != ramps["teal"], "ramps: teal is not overridden by the gray fallback", ramps["teal"])

        # ---- noise must not become an error card ---------------------------
        await frame_eval(
            frame,
            """() => {
              const e = new Error('ResizeObserver loop completed with undelivered notifications.');
              window.dispatchEvent(new ErrorEvent('error', { message: e.message, error: e }));
            }""",
        )
        await page.wait_for_timeout(200)
        noisy = await frame_eval(frame, "() => ({ cards: document.querySelectorAll('.iv-error').length, errors: (window.IV && IV.errors) || [] })")
        check(noisy["cards"] == 0 and not noisy["errors"],
              "noise: a ResizeObserver loop does not raise the error card", str(noisy))
        # A cross-origin "Script error." is real but unactionable: record it for the
        # model, do not put a card the user cannot do anything with.
        await frame_eval(
            frame,
            """() => window.dispatchEvent(new ErrorEvent('error', { message: 'Script error.' }))""",
        )
        await page.wait_for_timeout(200)
        low = await frame_eval(frame, "() => ({ cards: document.querySelectorAll('.iv-error').length, errors: (window.IV && IV.errors) || [] })")
        check(low["cards"] == 0 and any("Script error." in e for e in low["errors"]),
              "noise: a low-information Script error is recorded but shows no card", str(low))

        # ---- bridges -------------------------------------------------------
        probes = await frame_eval(frame, "({send: typeof sendPrompt, fill: typeof fillPrompt, copy: typeof copyText})")
        check(all(v == "function" for v in probes.values()), "bridge: globals are installed", str(probes))
        await frame_eval(frame, "document.getElementById('ask').click()")
        await page.wait_for_timeout(250)
        await frame_eval(frame, "document.getElementById('fill').click()")
        await page.wait_for_timeout(250)
        events = await page.evaluate("window.__events")
        prompts = [e for e in events if e.get("type") == "input:prompt:submit"]
        fills = [e for e in events if e.get("type") == "input:prompt"]
        check(prompts and prompts[0].get("text") == "why?", "bridge: sendPrompt posts input:prompt:submit", str(prompts[:1]))
        check(fills and fills[0].get("text") == "draft", "bridge: fillPrompt posts input:prompt", str(fills[:1]))

        # ---- state (opaque origin: in-memory fallback) ---------------------
        await frame_eval(frame, "document.getElementById('save').click(); document.getElementById('load').click()")
        value = await frame_eval(frame, "document.getElementById('metric').textContent")
        check(value == "7", "state: saveState/loadState round-trips without storage access", value)

        # ---- height --------------------------------------------------------
        before = await page.evaluate("window.__events.filter(e => e.type === 'iframe:height').map(e => e.height)")
        await frame_eval(frame, "document.getElementById('wide').click()")
        await page.wait_for_timeout(500)
        after = await page.evaluate("window.__events.filter(e => e.type === 'iframe:height').map(e => e.height)")
        check(bool(after) and max(after) > max(before or [0]), "height: grows with content",
              f"{before[-3:]} -> {after[-3:]}")

        # ---- toolbar -------------------------------------------------------
        bar = await frame_eval(frame, "document.querySelectorAll('.iv-bar button').length")
        check(bar == 3, "toolbar: fullscreen/png/html buttons", str(bar))
        doc_off = tool.build_document(BODY, "off", toolbar=False)
        frame_off = await load(doc_off)
        bar_off = await frame_eval(frame_off, "document.querySelectorAll('.iv-bar button').length")
        check(bar_off == 0, "toolbar: valve can turn it off", str(bar_off))

        # ---- chart colours when the spec names none (contrast regression) ---
        CHART = {"type": "bar", "data": {"labels": ["Gateway", "Auth", "Search"],
                                        "datasets": [{"label": "p95", "data": [182, 96, 310]}]},
                 "options": {"scales": {"y": {"beginAtZero": True,
                                              "ticks": {"callback": "v => v + ' ms'"}}}}}
        for theme in ("light", "dark"):
            chart_frame = await load(tool.build_library_document(
                "chartjs", json.dumps(CHART), "contrast", theme=theme, message_id="c"))
            chart_frame_wait = 2500
            await page.wait_for_timeout(chart_frame_wait)
            colours = await chart_frame.evaluate(
                """() => {
                  const chart = Chart.getChart('iv-canvas');
                  const ds = chart.data.datasets[0];
                  const probe = document.createElement('div');
                  probe.style.color = ds.backgroundColor; document.body.appendChild(probe);
                  const bar = getComputedStyle(probe).color;
                  // Resolve the token through an element: it is a hex string, not rgb.
                  const cardProbe = document.createElement('div');
                  cardProbe.style.color = 'var(--color-bg-secondary)';
                  document.body.appendChild(cardProbe);
                  const card = getComputedStyle(cardProbe).color;
                  const parse = (s) => s.match(/\d+(\.\d+)?/g).slice(0, 3).map(Number);
                  const lum = (rgb) => {
                    const [r, g, b] = rgb.map((v) => {
                      v /= 255;
                      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                    });
                    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
                  };
                  const a = lum(parse(bar)), b = lum(parse(card));
                  const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
                  return { bar, card, ratio: Math.round(ratio * 100) / 100,
                           callback: typeof chart.options.scales.y.ticks.callback,
                           tick: typeof chart.options.scales.y.ticks.callback === 'function'
                                 ? chart.options.scales.y.ticks.callback(182) : null };
                }"""
            )
            check(colours["ratio"] >= 3.0,
                  f"{theme}: an uncoloured bar keeps >= 3:1 contrast on the card",
                  f"bar {colours['bar']} on card {colours['card']} = {colours['ratio']}:1")
            check(colours["callback"] == "function" and colours["tick"] == "182 ms",
                  f"{theme}: a string tick callback is compiled", f"{colours['callback']} -> {colours['tick']}")

        # ---- theme adaptation ---------------------------------------------
        await page.emulate_media(color_scheme="light")
        system_doc = await load(tool.build_document("<div>x</div>", "os", theme="light", follows_system=True))
        before = await system_doc.evaluate("() => document.documentElement.getAttribute('data-theme')")
        await page.emulate_media(color_scheme="dark")
        await page.wait_for_timeout(500)
        after = await system_doc.evaluate("() => document.documentElement.getAttribute('data-theme')")
        check(before == "light" and after == "dark",
              "theme: a 'system' app theme follows the OS inside an isolated frame", f"{before} -> {after}")

        fixed_doc = await load(tool.build_document("<div>x</div>", "fixed", theme="light", follows_system=False))
        await page.emulate_media(color_scheme="light")
        await page.wait_for_timeout(200)
        await page.emulate_media(color_scheme="dark")
        await page.wait_for_timeout(500)
        still = await fixed_doc.evaluate("() => document.documentElement.getAttribute('data-theme')")
        check(still == "light", "theme: a fixed app theme ignores the OS", still)
        await page.emulate_media(color_scheme="no-preference")

        # ---- tooltips follow the theme (contrast regression: white on white) --
        CONTRAST_JS = """(pair) => {
          const [fg, bg] = pair;
          // No regex literals: plain string slicing keeps this readable from Python.
          const parts = (s) => s.substring(s.indexOf('(') + 1, s.indexOf(')')).split(',').slice(0, 3).map(Number);
          const lum = (rgb) => {
            const [r, g, b] = rgb.map((v) => {
              v /= 255;
              return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
            });
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
          };
          const a = lum(parts(fg)), b = lum(parts(bg));
          return Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100;
        }"""
        for theme in ("light", "dark"):
            tokens = await (await load(tool.build_document("<div></div>", "tips", theme=theme))).evaluate(
                """() => {
                  const c = IV.colors();
                  const probe = document.createElement('div');
                  probe.style.color = c.tooltipBg; document.body.appendChild(probe);
                  const bg = getComputedStyle(probe).color;
                  probe.style.color = c.tooltipFg;
                  const fg = getComputedStyle(probe).color;
                  return { bg: c.tooltipBg, fg: c.tooltipFg, bgRgb: bg, fgRgb: fg };
                }"""
            )
            ratio = await page.evaluate(CONTRAST_JS, [tokens["fgRgb"], tokens["bgRgb"]])
            check(ratio >= 4.5, f"{theme}: tooltip text keeps >= 4.5:1 contrast",
                  f"{tokens['fg']} on {tokens['bg']} = {ratio}:1")

            chart_frame = await load(tool.build_library_document("chartjs", json.dumps(CHART), "tips", theme=theme))
            await page.wait_for_timeout(2200)
            tip = await chart_frame.evaluate(
                """() => {
                  const c = IV.colors();
                  const t = Chart.getChart('iv-canvas').options.plugins.tooltip;
                  return { bg: t.backgroundColor, fg: t.titleColor, body: t.bodyColor,
                           wantBg: c.tooltipBg, wantFg: c.tooltipFg };
                }"""
            )
            check(tip["bg"] == tip["wantBg"] and tip["fg"] == tip["wantFg"] and tip["body"] == tip["wantFg"],
                  f"{theme}: chart.js tooltip uses the theme pair", str(tip))

            # a theme flip inside the frame must re-colour the tooltip
            flipped = "dark" if theme == "light" else "light"
            await chart_frame.evaluate("(t) => IV.setTheme(t)", flipped)
            await page.wait_for_timeout(400)
            after = await chart_frame.evaluate(
                """() => {
                  const c = IV.colors();
                  const t = Chart.getChart('iv-canvas').options.plugins.tooltip;
                  return { bg: t.backgroundColor, fg: t.titleColor, wantBg: c.tooltipBg, wantFg: c.tooltipFg };
                }"""
            )
            check(after["bg"] == after["wantBg"] and after["fg"] == after["wantFg"],
                  f"{theme}: chart.js tooltip follows a live theme flip", str(after))

            ec_frame = await load(tool.build_library_document(
                "echarts", json.dumps({"series": [{"type": "bar", "data": [1, 2]}]}), "tips", theme=theme))
            await page.wait_for_timeout(2200)
            ec = await ec_frame.evaluate(
                """() => {
                  const c = IV.colors();
                  const opt = echarts.getInstanceByDom(document.getElementById('iv-chart')).getOption();
                  return { bg: opt.tooltip[0].backgroundColor, fg: opt.tooltip[0].textStyle.color,
                           wantBg: c.tooltipBg, wantFg: c.tooltipFg };
                }"""
            )
            check(ec["bg"] == ec["wantBg"] and ec["fg"] == ec["wantFg"],
                  f"{theme}: echarts tooltip uses the theme pair", str(ec))

        check(".vg-tooltip" in tool.build_document("x", "t") and "--tooltip-bg" in tool.THEME_CSS,
              "vega: the .vg-tooltip rule is themed by tokens")

        # ---- export CSS ----------------------------------------------------
        doc_dark = tool.build_document(BODY + "<style>.iv-test-probe{color:rgb(1,2,3)}</style>",
                                       "export", theme="dark")
        export_frame = await load(doc_dark)
        css = await export_frame.evaluate("() => IV._exportCSS()")
        # Resolved tokens must win over THEME_CSS's plain :root, so they come last.
        check(css.rstrip().endswith("}") and ":root{" in css, "export: resolved tokens block present")
        last_block = css[css.rindex(":root{"):]
        check("--color-text-primary:#E7E9EE" in last_block.replace(" ", ""),
              "export: dark tokens are last and win over :root", last_block[:120])
        check(last_block.count("--color-text-primary:") == 1,
              "export: each token is emitted once (deduped)")
        check("--c-fill" not in last_block,
              "export: a token not set on :root is skipped, not emptied")
        check(".iv-test-probe" in css, "export: the widget's own <style> is included")
        check(css.index(".iv-test-probe") < css.rindex(":root{"),
              "export: widget styles come before the token override")

        # ---- document normalisation ---------------------------------------
        wrapped = "<!DOCTYPE html><html><head><style>.x{}</style></head><body><p>hi</p></body></html>"
        norm = tool.normalize_fragment(wrapped)
        check(norm.startswith("<style>.x{}</style>") and "<p>hi</p>" in norm and "<html" not in norm,
              "normalize: document wrapper becomes style + fragment", norm.replace("\n", " "))
        bare = tool.normalize_fragment("<!DOCTYPE html><div>a</div></html>")
        check(bare == "<div>a</div>", "normalize: a lone doctype is removed", bare)

        # ---- CSP -----------------------------------------------------------
        strict = tool.build_csp("strict")
        offline = tool.build_csp("offline")
        balanced = tool.build_csp("balanced")
        check("cdn.jsdelivr.net" in strict and "connect-src https://cdn.jsdelivr.net" in strict, "csp: strict allows library CDNs")
        check("cdn.jsdelivr.net" not in offline, "csp: offline blocks every CDN")
        check("img-src" in balanced and "https:" in balanced.split("img-src")[1].split(";")[0], "csp: balanced allows remote images")
        check("form-action 'none'" in strict, "csp: forms are blocked")

        # Everything above must be clean; the preflight fixtures below throw on purpose.
        check(not pageerrors, "no uncaught page errors outside the deliberate failures", str(pageerrors[:2]))
        pageerrors.clear()

        # ---- preflight -----------------------------------------------------
        for label, body, expect_ok in (
            ("good", "<div>fine</div><script>1+1</script>", True),
            ("throws", "<div id='x'>a</div><script>null.boom;</script>", False),
            ("syntax", "<script>function ( {</script>", False),
        ):
            frame_pf = await load(tool.build_document(body, "pf"))
            # Open WebUI runs `execute` code inside `new Function("return (async () => { ... })()")`,
            # so the same wrapping is needed here for the top-level `return`.
            code = tool.PREFLIGHT_CODE.replace("__HTML__", json.dumps(tool.build_document(body, "pf")))
            result = await frame_pf.evaluate("(async () => {" + code + "})()")
            check(result.get("ok") is expect_ok, f"preflight: {label} -> ok={expect_ok}", str(result)[:180])
            del frame_pf

        # ---- offline security level actually blocks a CDN ------------------
        frame_off2 = await load(tool.build_document(
            '<div id="c" style="height:120px"></div><script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.min.js"></script>',
            "blocked", security_level="offline"))
        await page.wait_for_timeout(1200)
        ev = await page.evaluate("window.__events")
        blocked = [e for e in ev if e.get("type") == "iv:error"]
        check(any("Could not load" in (e.get("message") or "") for e in blocked),
              "csp: offline blocks a CDN script (resource error surfaced)", str(blocked[:1]))

        # Only the deliberately broken preflight fixtures may surface here.
        allowed = ("boom", "Function statements require a function name")
        unexpected = [e for e in pageerrors if not any(a in e for a in allowed)]
        check(not unexpected, "no unexpected page errors in the parent", str(unexpected[:2]))
        await browser.close()

    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
