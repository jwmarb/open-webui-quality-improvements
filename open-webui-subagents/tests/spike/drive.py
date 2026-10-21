#!/usr/bin/env python
"""Drive the spike tool through the real HTTP API (no browser).

  python tests/spike/drive.py --base-url http://localhost:3112 --email admin@example.com --password sub-admin
"""
from __future__ import annotations

import argparse
import json
import pathlib
import time
import urllib.error
import urllib.request
from uuid import uuid4

HERE = pathlib.Path(__file__).resolve().parent


class Api:
    def __init__(self, base, token=None):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method, path, body=None, timeout=120):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> {e.code} {e.read()[:400]!r}") from None


def new_chat(api, model, prompt, tool_ids):
    um, am = str(uuid4()), str(uuid4())
    now = int(time.time())
    chat = api.call("POST", "/api/v1/chats/new", {"chat": {
        "title": "spike parent", "models": [model],
        "history": {"currentId": am, "messages": {
            um: {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": prompt,
                 "timestamp": now, "models": [model]},
            am: {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "",
                 "done": False, "model": model, "timestamp": now}}},
        "messages": [{"role": "user", "content": prompt}]}})
    cid = chat["id"]
    res = api.call("POST", "/api/chat/completions", {
        "model": model, "stream": True, "chat_id": cid, "id": am, "parent_id": um,
        "user_message": {"id": um, "role": "user", "content": prompt},
        "messages": [{"role": "user", "content": prompt}], "session_id": "spike-" + uuid4().hex[:6],
        "tool_ids": tool_ids, "params": {"function_calling": "native"}, "features": {}, "background_tasks": {}})
    return cid, am, res


def wait_done(api, cid, mid, timeout=300):
    end = time.time() + timeout
    while time.time() < end:
        chat = api.call("GET", f"/api/v1/chats/{cid}")
        m = chat["chat"]["history"]["messages"].get(mid) or {}
        if m.get("done") is True:
            return chat
        time.sleep(2)
    raise TimeoutError(cid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:3112")
    ap.add_argument("--email", default="admin@example.com")
    ap.add_argument("--password", default="sub-admin")
    ap.add_argument("--model", default="qwen3.8-27b")
    ap.add_argument("--step", default="all")
    a = ap.parse_args()
    api = Api(a.base_url)
    api.token = api.call("POST", "/api/v1/auths/signin", {"email": a.email, "password": a.password})["token"]
    src = (HERE / "spike_tool.py").read_text()
    form = {"id": "subagent_spike", "name": "Subagent spike", "content": src, "meta": {"description": "spike"}}
    try:
        api.call("POST", "/api/v1/tools/id/subagent_spike/update", form)
    except RuntimeError:
        api.call("POST", "/api/v1/tools/create", form)
    api.call("POST", "/api/v1/tools/id/subagent_spike/valves/update", {}) if False else None

    prompt = ("Call the tool spike_spawn exactly once with task='Reply with exactly: CHILD-OK. Before that, call "
              "spike_env with note=child.' Then also call spike_env with note=parent. Then end your turn with the "
              "single word DISPATCHED. Do not call spike_log.")
    cid, am, res = new_chat(api, a.model, prompt, ["subagent_spike"])
    print("parent chat", cid, "completion response:", json.dumps(res)[:300])
    chat = wait_done(api, cid, am)
    print("parent turn 1 done:", chat["chat"]["history"]["messages"][am].get("content", "")[:200])
    # wait for wake: a new assistant message after the pending notice
    end = time.time() + 300
    while time.time() < end:
        chat = api.call("GET", f"/api/v1/chats/{cid}")
        msgs = chat["chat"]["history"]["messages"]
        notices = [m for m in msgs.values() if (m.get("meta") or {}).get("type") == "subagent"]
        followups = [m for m in msgs.values() if m.get("role") == "assistant" and m["id"] != am]
        if notices and followups and all(f.get("done") for f in followups):
            break
        time.sleep(3)
    print("notices:", [(n["id"][:8], n["content"][:120], n.get("meta")) for n in notices])
    print("followups:", [(f.get("content") or "")[:200] for f in followups])
    print("current_id:", chat["chat"]["history"].get("currentId"))
    # child readable by owner?
    log_cid, log_am, _ = new_chat(api, a.model, "Call spike_log once with clear=false and paste its raw output verbatim.", ["subagent_spike"])
    wait_done(api, log_cid, log_am)
    tool_out = [o for o in api.call("GET", f"/api/v1/chats/{log_cid}")["chat"]["history"]["messages"][log_am].get("output") or []]
    raw = [o for o in tool_out if o.get("type") == "function_call_output"]
    log = None
    for o in raw:
        txt = o.get("output")
        if isinstance(txt, list):
            txt = "".join(p.get("text", "") for p in txt if isinstance(p, dict))
        try:
            log = json.loads(txt)
        except Exception:
            pass
    print("=== SPIKE LOG ===")
    print(json.dumps(log, indent=1, default=str)[:8000] if log else ("no log parsed; raw=" + json.dumps(raw)[:1500]))
    if log:
        child = next((e["child_chat_id"] for e in log if e.get("kind") == "spawned"), None)
        if child:
            c = api.call("GET", f"/api/v1/chats/{child}")
            print("owner can read child:", bool(c), "meta:", c.get("meta"))
            bob = Api(a.base_url)
            try:
                bob.token = bob.call("POST", "/api/v1/auths/signin", {"email": "bob@example.com", "password": "sub-bob"})["token"]
                try:
                    bob.call("GET", f"/api/v1/chats/{child}")
                    print("OTHER USER CAN READ CHILD (bad)")
                except RuntimeError as e:
                    print("other user denied:", str(e)[:80])
            except RuntimeError as e:
                print("bob signin failed:", str(e)[:120])
            lst = api.call("GET", "/api/v1/chats/?page=1")
            print("child in sidebar list:", any(x["id"] == child for x in lst))


if __name__ == "__main__":
    main()
