#!/usr/bin/env python3
"""Live smoke test: Blackhole on a STOCK Open WebUI 0.12.3 (no custom image, no pip).

Prereq: `python install.py --base-url URL --token JWT` (default bundled install).
Drives the real HTTP API like the browser does and proves the embedded core works:

  1. the Settings action renders (core + ledger tables loaded in the server);
  2. a long chat with the filter on and a tiny compaction threshold is compacted: the
     model quotes the compaction marker line (`... tail_base=N`), which only the
     server-side compiler writes;
  3. the Observer writes memory for the chat (Memory view shows observations);
  4. blackhole_recall answers from the raw history.

Valves are set to small thresholds for the run and restored afterwards.

  python tests/live_smoke.py --base-url https://chat.jwmarb.com --token "$OPENWEBUI_JWT" --model qwen/qwen3.8-27b
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, cond: object, detail: object = "") -> None:
    (PASSED if cond else FAILED).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {str(detail)[:400]}" if detail and not cond else ""), flush=True)


class Api:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: object = None, timeout: int = 300) -> object:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> {e.code} {e.read()[:300]!r}") from None


def chat_messages(api: Api, cid: str) -> dict:
    return api.call("GET", f"/api/v1/chats/{cid}")["chat"]["history"]["messages"]  # type: ignore[index]


def send(api: Api, model: str, cid: str | None, prompt: str, tool_ids: list[str]) -> tuple[str, str]:
    """One user turn exactly as the web client sends it, with the Blackhole filter switched on."""
    um, am, now = str(uuid4()), str(uuid4()), int(time.time())
    if cid is None:
        chat = api.call("POST", "/api/v1/chats/new", {"chat": {"title": "blackhole live smoke", "models": [model],
                        "history": {"currentId": am, "messages": {
                            um: {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": prompt, "timestamp": now, "models": [model]},
                            am: {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False, "model": model, "timestamp": now}}},
                        "messages": []}})
        cid, history = chat["id"], []  # type: ignore[index]
    else:
        chat = api.call("GET", f"/api/v1/chats/{cid}")
        hist = chat["chat"]["history"]  # type: ignore[index]
        parent, msgs = hist["currentId"], hist["messages"]
        history, leaf = [], parent
        while leaf:
            history.append({"role": msgs[leaf]["role"], "content": msgs[leaf].get("content") or ""})
            leaf = msgs[leaf].get("parentId")
        history.reverse()
        msgs[parent]["childrenIds"].append(um)
        msgs[um] = {"id": um, "parentId": parent, "childrenIds": [am], "role": "user", "content": prompt, "timestamp": now, "models": [model]}
        msgs[am] = {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False, "model": model, "timestamp": now}
        hist["currentId"] = am
        api.call("POST", f"/api/v1/chats/{cid}", {"chat": chat["chat"]})  # type: ignore[index]
    api.call("POST", "/api/chat/completions", {
        "model": model, "stream": True, "chat_id": cid, "id": am, "parent_id": um,
        "user_message": {"id": um, "role": "user", "content": prompt},
        "messages": [*history, {"role": "user", "content": prompt}], "session_id": "bh-smoke-" + uuid4().hex[:6],
        "tool_ids": tool_ids, "filter_ids": ["blackhole_filter"], "params": {"function_calling": "native"},
        "features": {}, "background_tasks": {}})
    end = time.time() + 600
    while time.time() < end:
        m = chat_messages(api, cid).get(am) or {}
        if m.get("done"):
            return cid, am
        time.sleep(3)
    raise TimeoutError("assistant turn did not finish")


def action(api: Api, model: str, cid: str, am: str, button: str) -> str:
    """Click one Blackhole button; returns the newest embed HTML it attached to the message."""
    msgs = chat_messages(api, cid)
    api.call("POST", f"/api/chat/actions/blackhole_action.{button}", {
        "model": model, "chat_id": cid, "id": am, "session_id": "bh-smoke",
        "messages": [{"id": k, "role": v["role"], "content": v.get("content") or ""} for k, v in msgs.items()]})
    time.sleep(2)
    embeds = chat_messages(api, cid)[am].get("embeds") or []
    return str(embeds[0]) if embeds else ""  # Open WebUI prepends new embeds


def observations_html(memory: str) -> str:
    """The Observations section of the Memory view, '' when it says None yet."""
    part = memory.split("<h2>Observations</h2>", 1)
    return part[1] if len(part) == 2 and "None yet." not in part[1][:80] else ""


OBS_ID = re.compile(r'<span class="id">[0-9a-f]{12}</span>')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--model", required=True)
    a = ap.parse_args()
    api = Api(a.base_url, a.token)

    fn = api.call("GET", "/api/v1/functions/id/blackhole_filter")
    check("install: filter carries the embedded core bundle", "_BLACKHOLE_BUNDLE" in fn["content"])  # type: ignore[index]
    valves_path = "/api/v1/functions/id/blackhole_filter/valves"
    saved = api.call("GET", valves_path) or {}
    test_valves = {**saved, "compact_after_tokens": 600, "keep_recent_messages": 2, "observer_threshold_tokens": 200,
                   "observer_models": a.model, "memory_enabled": True, "compaction_enabled": True}
    api.call("POST", valves_path + "/update", test_valves)
    try:
        secret = f"ZEBRA-{uuid4().hex[:6].upper()}"
        filler = " ".join(["The quick brown fox jumps over the lazy dog."] * 60)
        cid, am = send(api, a.model, None, f"Remember this project codename: {secret}. Reply only with OK. {filler}", [])
        print("chat", cid)
        settings = action(api, a.model, cid, am, "settings")
        check("action: Settings panel rendered by the server-side core", "compact" in settings.lower() and "600" in settings, settings[:300])
        for i in range(3):
            cid, am = send(api, a.model, cid, f"Turn {i}: say the word 'ack'. {filler}", [])
        cid, am = send(api, a.model, cid,
                       "Call the blackhole_recall tool with query 'codename', then tell me the project codename exactly.",
                       ["blackhole_recall"])
        final = chat_messages(api, cid)[am]
        probe_cid, probe_am = send(api, a.model, cid,
                                   "Does any message in your context contain the literal text OPEN_WEBUI_BLACKHOLE_COMPACTION_V1? "
                                   "Answer YES or NO, then quote that line exactly. Do not call tools.", [])
        probe = chat_messages(api, probe_cid)[probe_am].get("content") or ""
        check("filter: the model was sent the compacted view (marker line with tail_base)", "tail_base=" in probe, probe[:300])
        text = json.dumps(final.get("output") or final.get("content"))
        check("recall: the tool was called", "blackhole_recall" in text, text[:400])
        check("recall: the codename came back from the raw history", secret in (final.get("content") or "") or secret in text, text[:600])
        end, obs = time.time() + 600, ""
        while time.time() < end:
            obs = observations_html(action(api, a.model, cid, am, "memory"))
            if OBS_ID.search(obs) and secret in obs:
                break
            time.sleep(15)
        check("memory: the Observer recorded the codename as an observation with a 12-hex id",
              OBS_ID.search(obs) and secret in obs, obs[:400] or "(no observations)")
        export = action(api, a.model, cid, am, "export")
        check("action: Export carries the observation in its markdown", "Blackhole Memory Export" in export and secret in export,
              export[:300])
    finally:
        api.call("POST", valves_path + "/update", saved)
        if "cid" in locals():
            try:
                api.call("DELETE", f"/api/v1/chats/{cid}")
            except Exception as exc:
                print("note: could not delete the test chat:", exc)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
