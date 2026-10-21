#!/usr/bin/env python
"""One-shot chat probe: send a prompt, wait for the answer, dump what happened.

This is the diagnostic tool used while tuning the skill: it prints the model's
tool calls, the tool results, the assistant text, and the state inside every
visualizer iframe. Not part of the test suite (it needs a live model).

  python tests/probe_chat.py "Show me a bar chart of ..." [--model inline-visualizer]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "tests" / "artifacts"


def login(base: str, email: str, password: str) -> dict:
    req = urllib.request.Request(
        base.rstrip("/") + "/api/v1/auths/signin",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


async def run(args) -> int:
    from playwright.async_api import async_playwright

    base = args.base_url.rstrip("/")
    session = login(base, args.email, args.password)
    SHOTS.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 1000})
        # Seed the session before any app script runs, on the app's own origin.
        await page.add_init_script(
            "(() => { const s = " + json.dumps(
                {"token": session["token"], "id": session["id"], "email": session["email"]}
            ) + "; try { localStorage.token = s.token; localStorage.userId = s.id; localStorage.userEmail = s.email;"
              + (f" localStorage.theme = '{args.theme}';" if args.theme else "")
              + " } catch (e) {} })()"
        )
        await page.goto(f"{base}/?model={args.model}")
        await page.wait_for_timeout(3000)
        try:
            await page.wait_for_selector("#chat-input", timeout=45000)
        except Exception:
            await page.screenshot(path=str(SHOTS / "probe-load-failed.png"), full_page=True)
            body = await page.evaluate("document.body.innerText.slice(0, 800)")
            print("composer never appeared. page text:\n", body)
            print("url:", page.url)
            await browser.close()
            return 2
        for _ in range(3):
            await page.evaluate("""() => {
                const m = document.querySelector('.modal'); if (!m) return;
                const b = [...m.querySelectorAll('button')];
                (b.find(x => /okay|close|got it|let's go/i.test(x.innerText||'')) || b[b.length-1] || m).click();
            }""")
            await page.wait_for_timeout(500)
        await page.wait_for_selector("#chat-input", timeout=20000)

        await page.locator("#chat-input").click()
        await page.keyboard.type(args.prompt, delay=1)
        await page.keyboard.press("Enter")

        # Wait for the response to finish: the stop button disappears and the
        # message stops growing.
        last_len, stable = -1, 0
        for _ in range(args.timeout // 2):
            await page.wait_for_timeout(2000)
            state = await page.evaluate("""() => {
                const stop = document.querySelector('#stop-generation-button, button[aria-label="Stop"]');
                const text = (document.querySelector('.chat-assistant') || document.body).innerText || '';
                return {streaming: !!stop, len: text.length};
            }""")
            if not state["streaming"] and state["len"] == last_len:
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            last_len = state["len"]
        await page.wait_for_timeout(5000)

        frames = []
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                info = await frame.evaluate("""() => {
                    if (!document.documentElement.getAttribute('data-iv-build')) return null;
                    const root = document.getElementById('iv-root');
                    return {
                        theme: document.documentElement.getAttribute('data-theme'),
                        height: root ? Math.round(root.getBoundingClientRect().height) : 0,
                        nodes: root ? root.querySelectorAll('*').length : 0,
                        canvas: !!(root && root.querySelector('canvas')),
                        svg: !!(root && root.querySelector('svg')),
                        error: (document.querySelector('.iv-error') || {}).textContent || null,
                        ivErrors: (window.IV && IV.errors) || [],
                        html: root ? root.innerHTML.slice(0, 1200) : '',
                        chart: (() => {
                          // Report the resolved Chart.js colours and their contrast
                          // against the card, which is what "contrast is horrible" means.
                          try {
                            if (!window.Chart) return null;
                            const ch = Chart.getChart(document.getElementById('iv-canvas'));
                            if (!ch) return null;
                            const ds = ch.data.datasets[0];
                            const lum = (rgb) => {
                              const [r, g, b] = rgb.map((v) => {
                                v /= 255;
                                return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                              });
                              return 0.2126 * r + 0.7152 * g + 0.0722 * b;
                            };
                            const resolve = (css) => {
                              const p = document.createElement('div');
                              p.style.color = css; document.body.appendChild(p);
                              const out = getComputedStyle(p).color; p.remove(); return out;
                            };
                            const rgb = (s) => s.match(/\d+(\.\d+)?/g).slice(0, 3).map(Number);
                            const a = lum(rgb(resolve(ds.backgroundColor || '#000')));
                            const b = lum(rgb(resolve('var(--color-bg-secondary)')));
                            return { type: ch.config.type,
                                     background: resolve(ds.backgroundColor || '#000'),
                                     border: ds.borderColor ? resolve(ds.borderColor) : null,
                                     contrast: Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100 };
                          } catch (e) { return { error: String(e) }; }
                        })(),
                    };
                }""")
            except Exception:
                info = None
            if info:
                frames.append(info)

        text = await page.evaluate("""() => {
            const nodes = [...document.querySelectorAll('.chat-assistant')];
            return nodes.map(n => n.innerText).join('\\n---\\n');
        }""")
        tool_calls = await page.evaluate("""() => {
            return [...document.querySelectorAll('*')].filter(el =>
                el.children.length === 0 && /show_widget|show_chart/.test(el.textContent || '')
            ).map(el => el.textContent.trim().slice(0, 120)).slice(0, 12);
        }""")

        print("=== tool mentions in DOM ===")
        for t in tool_calls:
            print(" ", t)
        print("=== assistant text (first 1200 chars) ===")
        print(text[:1200])
        print("=== frames ===")
        for info in frames:
            print(json.dumps({k: v for k, v in info.items() if k != "html"}, indent=1))
            print("  html:", info["html"][:600].replace("\n", " "))
        await page.screenshot(path=str(SHOTS / "probe.png"), full_page=True)
        print("screenshot:", SHOTS / "probe.png")
        await browser.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("--base-url", default=os.environ.get("OWUI_URL", "http://localhost:3111"))
    ap.add_argument("--email", default=os.environ.get("OWUI_EMAIL", "admin@example.com"))
    ap.add_argument("--password", default=os.environ.get("OWUI_PASSWORD", "inline-viz-admin"))
    ap.add_argument("--model", default=os.environ.get("OWUI_MODEL", "qwen3.8-27b"))
    ap.add_argument("--theme", default=None, choices=["light", "dark"],
                    help="seed localStorage.theme before loading the app")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
