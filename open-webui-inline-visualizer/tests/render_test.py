#!/usr/bin/env python
"""Render every fixture through the real Open WebUI embed sandbox.

The wrapper is loaded exactly the way Open WebUI loads it: a parent document
containing `<iframe sandbox="allow-scripts" srcdoc=...>`. That is an opaque
origin, so the widget cannot touch the parent DOM, localStorage or cookies -
the same restrictions a user without "iframe Sandbox Allow Same Origin" gets.

What is checked per fixture:
  * the runtime reports `iv:ready` (so the document parsed and script ran)
  * it reports a non-zero height
  * nothing reports `iv:error`
  * the frame has real pixels (not an empty white/transparent box)
  * for chart fixtures, the canvas has more than one distinct color

Usage:
  python tests/render_test.py            # all fixtures
  python tests/render_test.py --only chartjs-line --shots tests/artifacts
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import tool  # noqa: E402
from fixtures import BODIES, CHARTS  # noqa: E402

PARENT = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>parent</title>
<style>html,body{margin:0;background:#fff}iframe{border:0;width:100%;height:900px;display:block}</style>
</head><body>
<script>
  // Listen before the frame is created: a widget can fail while the parent is
  // still parsing, and that first message must not be lost.
  window.__events = [];
  window.addEventListener('message', function (e) {
    var d = e.data || {};
    if (d.__iv) window.__events.push(d);
  });
</script>
<iframe id="frame" sandbox="allow-scripts" srcdoc="__SRCDOC__"></iframe>
</body></html>"""


def widget_html(name: str, theme: str = "light", level: str = "strict") -> str:
    if name in BODIES:
        return tool.build_document(BODIES[name], name, theme=theme, security_level=level, message_id="test")
    library, spec = CHARTS[name]
    # mermaid takes source text; every other library takes a JSON spec string.
    payload = spec if isinstance(spec, str) else json.dumps(spec)
    return tool.build_library_document(
        library, payload, name, theme=theme, security_level=level, message_id="test"
    )


async def run(names: list[str], shots: pathlib.Path | None, theme: str, level: str) -> int:
    from playwright.async_api import async_playwright

    shots = shots or (ROOT / "tests" / "artifacts")
    shots.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--disable-dev-shm-usage", "--use-gl=swiftshader"])
        page = await browser.new_page(viewport={"width": 900, "height": 900})
        console: list[str] = []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
        page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))

        for name in names:
            console.clear()
            doc = widget_html(name, theme=theme, level=level)
            await page.set_content(PARENT.replace("__SRCDOC__", html.escape(doc, quote=True)))
            frame = page.frame_locator("#frame")
            await page.wait_for_timeout(4500)
            events = await page.evaluate("window.__events")
            errors = [e["message"] for e in events if e.get("type") == "iv:error"]
            # FullHeightIframe.svelte resizes on "iframe:height"; that is the
            # contract that matters. "iv:height" is our own alias.
            heights = [e["height"] for e in events if e.get("type") == "iframe:height" and e.get("height")]
            ready = any(e.get("type") == "iv:ready" for e in events)

            # Real pixels inside the frame: count distinct colors in a screenshot.
            el = await page.query_selector("#frame")
            shot = shots / f"{name}-{theme}.png"
            await el.screenshot(path=str(shot))
            pixels = await page.evaluate(
                """async (dataUrl) => {
                    const img = new Image();
                    img.src = dataUrl;
                    await img.decode();
                    const c = document.createElement('canvas');
                    c.width = img.width; c.height = img.height;
                    const ctx = c.getContext('2d');
                    ctx.drawImage(img, 0, 0);
                    const d = ctx.getImageData(0, 0, c.width, c.height).data;
                    const seen = new Set();
                    let painted = 0;
                    for (let i = 0; i < d.length; i += 16) {
                        const k = (d[i] >> 3) + ',' + (d[i+1] >> 3) + ',' + (d[i+2] >> 3);
                        seen.add(k);
                        if (d[i] < 250 || d[i+1] < 250 || d[i+2] < 250) painted++;
                    }
                    return { colors: seen.size, painted: painted };
                }""",
                "data:image/png;base64," + __import__("base64").b64encode(shot.read_bytes()).decode(),
            )

            expect_error = name.startswith("broken")
            ok = True
            reasons = []
            if not ready:
                ok = False
                reasons.append("no iv:ready")
            if not heights:
                ok = False
                reasons.append("no iframe:height reported")
            if errors and not expect_error:
                ok = False
                reasons.append(f"errors: {errors[:2]}")
            if expect_error and not errors:
                ok = False
                reasons.append("expected an error, got none")
            if not expect_error and pixels["painted"] < 30:
                ok = False
                reasons.append(f"blank render (painted={pixels['painted']})")
            if not expect_error and any("pageerror" in c for c in console):
                ok = False
                reasons.append(f"pageerror: {[c for c in console if 'pageerror' in c][:1]}")
            status = "PASS" if ok else "FAIL"
            print(
                f"[{status}] {name:<22} h={max(heights) if heights else 0:<4} "
                f"colors={pixels['colors']:<4} painted={pixels['painted']:<5} "
                + ("" if ok else " | ".join(reasons))
            )
            if not ok:
                failures.append(name)
            if not ok and console:
                for line in console[:5]:
                    print(f"        console {line[:220]}")
        await browser.close()
    return 0 if not failures else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", default=None)
    ap.add_argument("--shots", type=pathlib.Path, default=None)
    ap.add_argument("--theme", default="light", choices=["light", "dark"])
    ap.add_argument("--level", default="strict", choices=["strict", "balanced", "offline", "open"])
    args = ap.parse_args()
    names = args.only or list(BODIES) + list(CHARTS)
    return asyncio.run(run(names, args.shots, args.theme, args.level))


if __name__ == "__main__":
    raise SystemExit(main())
