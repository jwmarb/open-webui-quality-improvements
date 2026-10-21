#!/usr/bin/env python
"""End-to-end test against a live Open WebUI + model.

What it proves (the things unit tests cannot):
  1. the installed model preset offers the tool to the model,
  2. the model actually calls `show_widget` / `show_chart`,
  3. the embed is painted inline at the tool call,
  4. the browser preflight round-trip (`__event_call__` -> execute) works,
  5. the widget inside the iframe rendered content and reported no error.

Run:
  python tests/e2e.py --base-url http://localhost:3111 \
      --email admin@example.com --password ... --model inline-visualizer

Env overrides: OWUI_URL, OWUI_EMAIL, OWUI_PASSWORD, OWUI_MODEL.
Requires the Playwright browser (same env that installed it) and
LD_LIBRARY_PATH pointing at libnspr4/libnss3 if they are not system libraries.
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

PROMPTS = [
    ("widget-svg", "Draw a simple diagram of how an HTTP request reaches a model and comes back. "
                   "Use a diagram, not a table."),
    ("chart", "Show me a bar chart of p95 latency for gateway, auth, catalog, cart and search: "
              "182, 96, 141, 128 and 310 milliseconds."),
]


def api_login(base: str, email: str, password: str) -> tuple[str, dict]:
    req = urllib.request.Request(
        base.rstrip("/") + "/api/v1/auths/signin",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    return data["token"], data


def api_settings(base: str, token: str) -> dict:
    req = urllib.request.Request(base.rstrip("/") + "/api/v1/users/user/settings",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def api_save_settings(base: str, token: str, settings: dict) -> None:
    req = urllib.request.Request(
        base.rstrip("/") + "/api/v1/users/user/settings/update",
        data=json.dumps(settings).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


async def run(args) -> int:
    from playwright.async_api import async_playwright

    base = args.base_url.rstrip("/")
    token, session = api_login(base, args.email, args.password)
    print(f"signed in as {session.get('email')} ({session.get('role')})")

    # Same-origin is what a user enabling the setting gets: prompt buttons submit,
    # state persists, and the theme syncs live. The visual must work either way.
    # The settings endpoint merges a partial `ui`, so this only flips the one toggle.
    same_origin = args.same_origin == "on"
    api_save_settings(base, token, {"ui": {"iframeSandboxAllowSameOrigin": same_origin}})
    saved = (api_settings(base, token) or {}).get("ui") or {}
    print("iframeSandboxAllowSameOrigin =", saved.get("iframeSandboxAllowSameOrigin"))
    print(f"same-origin sandbox: {args.same_origin}")

    SHOTS.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--use-gl=swiftshader"])
        page = await browser.new_page(viewport={"width": 1280, "height": 900})
        logs: list[str] = []
        page.on("console", lambda m: logs.append(f"{m.type}: {m.text}"))
        page.on("pageerror", lambda e: logs.append("pageerror: " + str(e)))

        # Seed the session before any app script runs, on the app's own origin.
        await page.add_init_script(
            "(() => { const s = " + json.dumps(
                {"token": token, "id": session["id"], "email": session["email"], "theme": args.theme}
            ) + "; try { localStorage.token = s.token; localStorage.userId = s.id;"
              " localStorage.userEmail = s.email; localStorage.theme = s.theme; } catch (e) {} })()"
        )
        await page.goto(f"{base}/?model={args.model}", wait_until="domcontentloaded")
        await page.wait_for_timeout(4000)
        print("chat page:", page.url)

        # Fresh profiles get a "What's New" / onboarding modal that swallows clicks.
        for _ in range(4):
            closed = await page.evaluate("""() => {
                const m = document.querySelector('.modal');
                if (!m) return false;
                const buttons = [...m.querySelectorAll('button')];
                const cta = buttons.find(b => /okay|close|got it|dismiss|let's go/i.test(b.innerText || ''));
                (cta || buttons[buttons.length - 1] || m).click();
                return true;
            }""")
            if not closed:
                break
            await page.wait_for_timeout(700)
        print("model from URL:", page.url.split("model=")[-1] if "model=" in page.url else "(none)")

        for name, prompt in PROMPTS:
            before = await page.locator("iframe").count()
            # The composer is a ProseMirror contenteditable in 0.12.x.
            box = page.locator("#chat-input")
            await box.click()
            await page.keyboard.type(prompt, delay=2)
            await page.wait_for_timeout(300)
            await page.keyboard.press("Enter")

            # Wait for a new iframe (the embed) and for the answer to settle.
            found = False
            for _ in range(90):
                await page.wait_for_timeout(2000)
                if await page.locator("iframe").count() > before:
                    found = True
                    break
            if not found:
                failures.append(f"{name}: no embed iframe appeared")
                await page.screenshot(path=str(SHOTS / f"e2e-{name}-none.png"), full_page=True)
                print(f"[FAIL] {name}: no embed iframe appeared")
                continue

            await page.wait_for_timeout(6000)  # let CDNs land inside the frame
            frames = [f for f in page.frames if f != page.main_frame]
            target = None
            for frame in frames:
                try:
                    build = await frame.evaluate(
                        "document.documentElement && document.documentElement.getAttribute('data-iv-build')"
                    )
                except Exception:
                    continue
                if build:
                    target = (frame, build)
            if not target:
                failures.append(f"{name}: iframe is not the visualizer wrapper")
                print(f"[FAIL] {name}: iframe is not the visualizer wrapper")
                continue

            frame, build = target
            info = await frame.evaluate(
                """() => {
                    const root = document.getElementById('iv-root');
                    const err = document.querySelector('.iv-error');
                    const painted = root ? root.getBoundingClientRect().height : 0;
                    return {
                        build: document.documentElement.getAttribute('data-iv-build'),
                        theme: document.documentElement.getAttribute('data-theme'),
                        height: Math.round(painted),
                        hasCanvas: !!root && !!root.querySelector('canvas'),
                        nodes: root ? root.querySelectorAll('*').length : 0,
                        error: err ? err.textContent.slice(0, 240) : null,
                        ivErrors: (window.IV && IV.errors) || [],
                        toolbar: document.querySelectorAll('.iv-bar button').length,
                    };
                }"""
            )
            # The parent must size the iframe from the message we post. With
            # same-origin off this is the ONLY sizing path, so an empty
            # style.height is the exact failure the message type guards against.
            frame_el = page.locator("iframe").last
            parent_height = await frame_el.evaluate("el => el.style.height")
            ok = info["error"] is None and info["height"] > 20 and info["nodes"] > 3
            if not parent_height:
                ok = False
                failures.append(f"{name}: parent never sized the iframe (iframe:height not honoured)")
            if args.theme in ("light", "dark") and info["theme"] != args.theme:
                ok = False
                failures.append(f"{name}: theme {info['theme']} != {args.theme}")
            print(f"[{'PASS' if ok else 'FAIL'}] {name}: build={info['build']} h={info['height']} "
                  f"nodes={info['nodes']} canvas={info['hasCanvas']} toolbar={info['toolbar']} "
                  f"theme={info['theme']}"
                  + (f" error={info['error']}" if info["error"] else ""))
            if not ok:
                failures.append(f"{name}: {info['error'] or 'empty render'}")
            await page.screenshot(path=str(SHOTS / f"e2e-{name}-{args.theme}.png"), full_page=True)

            # With same-origin on, the frame must follow a live theme flip. With it
            # off the frame is opaque and reads the theme at render time only.
            if args.same_origin != "on":
                print(f"[SKIP] {name}: live theme sync needs same-origin")
                await page.screenshot(path=str(SHOTS / f"e2e-{name}-{args.theme}.png"), full_page=True)
                continue
            before_theme = info["theme"]
            flipped = "light" if before_theme == "dark" else "dark"
            await page.evaluate("(t) => { document.documentElement.classList.toggle('dark', t === 'dark');"
                                " document.documentElement.classList.toggle('light', t === 'light');"
                                " localStorage.theme = t; }", flipped)
            await page.wait_for_timeout(1500)
            live = await frame.evaluate(
                "() => ({ theme: document.documentElement.getAttribute('data-theme'),"
                " text: getComputedStyle(document.getElementById('iv-root')).color })")
            check_live = live["theme"] == flipped
            print(f"[{'PASS' if check_live else 'FAIL'}] {name}: live theme sync {before_theme} -> {live['theme']}")
            if not check_live:
                failures.append(f"{name}: live theme sync did not follow the parent")
            # Leave the app in the theme the run asked for before the next prompt.
            await page.evaluate("(t) => { document.documentElement.classList.toggle('dark', t === 'dark');"
                                " document.documentElement.classList.toggle('light', t === 'light');"
                                " localStorage.theme = t; }", args.theme)
            await page.wait_for_timeout(800)

        answer_log = [line for line in logs if "pageerror" in line or "error" in line.lower()][:10]
        if answer_log:
            print("page console (first 10 error-ish lines):")
            for line in answer_log:
                print("   ", line[:220])
        await browser.close()

    print()
    if failures:
        print("FAILURES:")
        for f in failures:
            print(" -", f)
        return 1
    print("e2e passed")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("OWUI_URL", "http://localhost:3111"))
    ap.add_argument("--email", default=os.environ.get("OWUI_EMAIL", "admin@example.com"))
    ap.add_argument("--password", default=os.environ.get("OWUI_PASSWORD", "inline-viz-admin"))
    ap.add_argument("--model", default=os.environ.get("OWUI_MODEL", "qwen3.8-27b"),
                    help="any model id on the instance - the global filter supplies the tool")
    ap.add_argument("--theme", default="light", choices=["light", "dark"])
    ap.add_argument("--same-origin", default="on", choices=["on", "off"],
                    help="off reproduces the default Open WebUI setup, where only the iframe:height message can size the frame")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
