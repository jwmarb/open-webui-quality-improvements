#!/usr/bin/env python
"""Live smoke test against a running Open WebUI with the extension installed (install.py) and a real model.

Proves end to end, through the HTTP API only (what a browser does):
  1. a plain model calls `subagent`, gets a run id, and ends its turn;
  2. the child is an internal chat the owner can open (and another user cannot);
  3. ONE briefing lands in the parent and the parent model gets a follow-up turn;
  4. a two-agent fan-out produces ONE briefing for both;
  5. `subagent_tasks` list/result work from the parent chat;
  6. the panel embed was attached to the spawning message.

  python tests/live_smoke.py --base-url http://localhost:3112 --email admin@example.com --password sub-admin
  python tests/live_smoke.py --base-url https://chat.example --token "$OPENWEBUI_TOKEN"   # OIDC-only instances
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4

PASSED, FAILED, SKIPPED = [], [], []


def check(name, cond, detail=""):
    (PASSED if cond else FAILED).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""), flush=True)


def skip(name, why):
    SKIPPED.append(name)
    print(f"[SKIP] {name} — {why}", flush=True)


class ApiError(RuntimeError):
    """An HTTP error from the host, with the numeric status attached. Checks must compare
    `exc.status`, never the message text: the message embeds the chat UUID, so a 500 whose id
    happened to contain "401" used to read as a clean ACL denial when checked as a substring."""

    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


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
            raise ApiError(f"{method} {path} -> {e.code} {e.read()[:300]!r}", e.code) from None

    def signin(self, email, password):
        self.token = self.call("POST", "/api/v1/auths/signin", {"email": email, "password": password})["token"]
        return self


def add_auth_args(ap):
    """Bearer token (OIDC-only instances have no password sign-in) or email+password; plus a second user."""
    ap.add_argument("--token", default=None,
                    help="API key / JWT; skips sign-in (env OPENWEBUI_TOKEN or OPEN_WEBUI_JWT, "
                         "used only when neither --email nor --password was given)")
    ap.add_argument("--email", default=None, help="password sign-in (default admin@example.com when no token)")
    ap.add_argument("--password", default=None, help="password sign-in (default sub-admin when no token)")
    ap.add_argument("--other-email", default=None, help="second user for the cross-user check")
    ap.add_argument("--other-password", default=None)
    ap.add_argument("--other-token", default=None, help="second user's token for the cross-user check")


def connect(a) -> Api:
    # CLI flags > environment: an exported token must not override an explicit --email/--password,
    # so the env token only fills in for a run with no credential flag. Resolved here, not in main(),
    # because live_steering.py shares these args and calls connect() directly.
    if a.token is None and not (a.email or a.password):
        a.token = os.environ.get("OPENWEBUI_TOKEN") or os.environ.get("OPEN_WEBUI_JWT")
    if a.token:
        return Api(a.base_url, a.token)
    return Api(a.base_url).signin(a.email or "admin@example.com", a.password or "sub-admin")


def other_api(a) -> Api | None:
    if (a.other_email is None) != (a.other_password is None):
        raise SystemExit(
            "\n--other-email and --other-password must be given together (or use --other-token "
            "for the second user); one of the two alone would be a silent misfire.")
    if a.other_token:
        return Api(a.base_url, a.other_token)
    if a.other_email:
        return Api(a.base_url).signin(a.other_email, a.other_password)
    if not a.token:  # local dev server, password mode
        return Api(a.base_url).signin("bob@example.com", "sub-bob")
    return None

def validate_other_args(a):
    """Fail fast on a malformed --other-* combination, right after parse_args(): this used to
    fire inside other_api(), i.e. after the first delegation and the child run had already
    started, so a one-flag typo burned minutes of model time before dying mid-suite with no
    summary."""
    if (a.other_email is None) != (a.other_password is None):
        raise SystemExit(
            "\n--other-email and --other-password must be given together (or use --other-token "
            "for the second user); one of the two alone would be a silent misfire.")


def whoami(api) -> dict:
    """GET /api/v1/auths/: the account behind this client's credential."""
    return api.call("GET", "/api/v1/auths/") or {}


def send(api, model, prompt, chat_id=None):
    """Send one user turn the way the web client does; returns (chat_id, assistant_message_id)."""
    um, am, now = str(uuid4()), str(uuid4()), int(time.time())
    if chat_id is None:
        chat = api.call("POST", "/api/v1/chats/new", {"chat": {"title": "live smoke", "models": [model],
                        "history": {"currentId": am, "messages": {
                            um: {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": prompt, "timestamp": now, "models": [model]},
                            am: {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False, "model": model, "timestamp": now}}},
                        "messages": [{"role": "user", "content": prompt}]}})
        chat_id, parent, history = chat["id"], None, []
    else:
        chat = api.call("GET", f"/api/v1/chats/{chat_id}")
        hist = chat["chat"]["history"]
        parent = hist["currentId"]
        msgs = hist["messages"]
        history, leaf = [], parent
        while leaf:
            history.append({"role": msgs[leaf]["role"], "content": msgs[leaf].get("content") or ""})
            leaf = msgs[leaf].get("parentId")
        history.reverse()
        msgs[parent]["childrenIds"].append(um)
        msgs[um] = {"id": um, "parentId": parent, "childrenIds": [am], "role": "user", "content": prompt, "timestamp": now, "models": [model]}
        msgs[am] = {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False, "model": model, "timestamp": now}
        hist["currentId"] = am
        api.call("POST", f"/api/v1/chats/{chat_id}", {"chat": chat["chat"]})
    api.call("POST", "/api/chat/completions", {
        "model": model, "stream": True, "chat_id": chat_id, "id": am, "parent_id": um,
        "user_message": {"id": um, "role": "user", "content": prompt},
        "messages": [*history, {"role": "user", "content": prompt}], "session_id": "smoke-" + uuid4().hex[:6],
        "tool_ids": [], "params": {"function_calling": "native"}, "features": {}, "background_tasks": {}})
    return chat_id, am


def messages(api, chat_id):
    return api.call("GET", f"/api/v1/chats/{chat_id}")["chat"]["history"]["messages"]


def wait(pred, timeout, what, step=2.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise TimeoutError(what)


def briefings(msgs):
    # Open WebUI's wake step rebuilds the message meta (only internal/type/delegation ids survive), so match
    # on our briefing header rather than on a custom meta key.
    return [m for m in msgs.values() if (m.get("meta") or {}).get("type") == "subagent"
            and str(m.get("content") or "").startswith("[SUBAGENT BRIEFING]")]


def run_index(api, chat_id):
    return (api.call("GET", f"/api/v1/chats/{chat_id}").get("meta") or {}).get("subagent_runs") or {}


def child_chat(entry):
    """Child chat id of a meta.subagent_runs entry: the old bare-string form or the new record form."""
    return entry["chat"] if isinstance(entry, dict) else entry


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:3112")
    add_auth_args(ap)
    ap.add_argument("--model", default="qwen3.8-27b")
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()
    validate_other_args(a)
    api = connect(a)

    print("== single delegation")
    cid, am = send(api, a.model, "Use the subagent tool to delegate this to the researcher agent: "
                   "'State in one sentence what the capital of Australia is.' Then end your turn immediately; "
                   "do not answer it yourself and do not call subagent_tasks.")
    print("parent chat:", cid)
    idx = wait(lambda: run_index(api, cid), a.timeout, "a run indexed on the parent")
    run_id, entry = next(iter(idx.items()))
    child = child_chat(entry)
    check("delegation: run indexed on the parent", run_id.startswith("sub-") and child, idx)
    first = wait(lambda: (m := messages(api, cid)[am]).get("done") and m, a.timeout, "parent turn 1")
    tool_out = json.dumps(first.get("output") or [])
    check("delegation: the tool returned a run id, not the answer", run_id in tool_out and "dispatched" in tool_out)
    check("panel: embed attached to the spawning message", any(run_id in str(e) for e in first.get("embeds") or []),
          str(first.get("embeds"))[:200])

    c = api.call("GET", f"/api/v1/chats/{child}")
    check("child: internal chat owned by the user", (c.get("meta") or {}).get("internal") is True)
    # Resolve the second client first: a failed second-user sign-in is a clean FAIL here, not a
    # traceback — other_api's sign-in used to run after the delegation had already started, so a
    # bad --other-password burned minutes of model time before dying with no summary.
    other_signin_failed = False
    try:
        other = other_api(a)
    except ApiError as e:
        other_signin_failed = True
        other = None
        check("child: another user cannot open it", False,
              f"second user could not sign in: {e}; check --other-email / --other-password (or --other-token)")
    if other is None:
        if not other_signin_failed:
            skip("child: another user cannot open it", "no second credential (--other-token or --other-email/--other-password)")
    else:
        # Identity first, so the probe cannot pass green on a credential that never authenticated.
        # GET /api/v1/auths/ needs a human session, so an API-key --other-token answers 403 "A
        # human session is required" (a dead token 401s): for those, the second client's identity
        # cannot be resolved and the ACL probe alone decides — which is then stated plainly, so a
        # green run is honest about what it actually proved.
        theirs = None
        decided = False
        try:
            theirs = whoami(other)
        except ApiError as e:
            if e.status in (401, 403):
                pass  # no human session for an API-key credential — fall back to the ACL probe alone
            else:
                check("child: another user cannot open it", False,
                      f"second client did not authenticate (GET /api/v1/auths/): {e}; "
                      "check --other-token / --other-email / --other-password")
                decided = True
        if not decided and theirs is not None:
            try:
                mine = whoami(api)
            except RuntimeError:
                mine = {}  # the primary's credential has no /auths/ answer (an API key); id comparison skipped
            if mine.get("id") and mine["id"] == theirs.get("id"):
                check("child: another user cannot open it", False,
                      f"same account: the second credential is {theirs.get('email') or theirs.get('id')!r}, "
                      "the same user as the primary; pass --other-email/--other-password for a different user")
                decided = True
        if not decided:
            try:
                other.call("GET", f"/api/v1/chats/{child}")
                check("child: another user cannot open it", False, "the second user opened the child chat")
            except ApiError as e:
                if theirs is None and e.status == 401:
                    skip("child: another user cannot open it",
                         "the second client's identity could not be resolved (GET /api/v1/auths/ needs a "
                         "human session), and the child-chat probe answered 401: that may be an invalid "
                         "credential rather than a denied cross-user ACL — re-run with a second user that "
                         "has a password or a JWT session")
                else:
                    check("child: another user cannot open it",
                          e.status in ((401, 403, 404) if theirs is not None else (403, 404)),
                          f"child-chat probe answered {e.status}: {e}")
                    if theirs is None and e.status in (403, 404):
                        print("  (second client's identity unresolved: this PASS proves the cross-user "
                              "denial only, not who was denied)", flush=True)

    run = wait(lambda: (r := (api.call("GET", f"/api/v1/chats/{child}").get("meta") or {}).get("subagent_run")) and r["status"] != "running" and r,
               a.timeout, "child finished")
    check("child: finished done with an answer", run["status"] == "done" and run["answered"], run.get("status"))
    check("child: answer mentions Canberra", "canberra" in (run.get("result") or "").lower(), run.get("result"))

    def woke():
        ms = messages(api, cid)
        bs = briefings(ms)
        follow = [m for m in ms.values() if m["role"] == "assistant" and bs and m.get("parentId") in {b["id"] for b in bs} and m.get("done")]
        return (bs, follow) if follow else None
    bs, follow = wait(woke, a.timeout, "briefing + parent follow-up")
    check("wake: exactly one briefing", len(bs) == 1, len(bs))
    check("wake: briefing carries the run id + session link", run_id in bs[0]["content"] and f"/c/{child}" in bs[0]["content"])
    check("wake: parent model replied to the briefing", follow and "canberra" in (follow[0].get("content") or "").lower(),
          (follow[0].get("content") or "")[:200])

    print("== fan-out")
    cid2, am2 = send(api, a.model, "In ONE turn, call the subagent tool twice: delegate to researcher "
                     "'Name the largest planet in the solar system, one sentence.' and delegate to worker "
                     "'Compute 17*23 and give just the number.' Then end your turn without answering and without calling subagent_tasks.")
    print("parent chat:", cid2)
    idx2 = wait(lambda: len(run_index(api, cid2)) >= 2 and run_index(api, cid2), a.timeout, "two runs")
    check("fan-out: two runs indexed", len(idx2) == 2, idx2)

    # Wait until every run has been briefed, however far apart they finish, then a little longer so a
    # duplicate briefing would have time to appear.
    wait(lambda: all(any(f"### {r} " in b["content"] for b in briefings(messages(api, cid2))) for r in idx2),
         a.timeout, "every fan-out run briefed")
    time.sleep(8)
    bs2 = briefings(messages(api, cid2))
    # pi's rule: notices that land within the coalescing window share one briefing; a sibling that
    # finishes later gets its own (the first briefing names it under "Still running"). So: one briefing
    # per completion *cluster*, never one per run when they finish together, and every run briefed once.
    runs = {r: (api.call("GET", f"/api/v1/chats/{child_chat(c)}").get("meta") or {}).get("subagent_run")
            for r, c in idx2.items()}
    gap = abs(runs[list(runs)[0]]["finished_at"] - runs[list(runs)[1]]["finished_at"])
    expect = 1 if gap < 1.0 else 2
    check(f"fan-out: {expect} briefing(s) for finishes {gap:.1f}s apart", len(bs2) == expect, [b["content"][:120] for b in bs2])
    check("fan-out: each run briefed exactly once", all(sum(f"### {r} " in b["content"] for b in bs2) == 1 for r in idx2))
    if len(bs2) == 2:
        check("fan-out: the first briefing names the sibling as still running", "Still running:" in bs2[0]["content"] or "Still running:" in bs2[1]["content"])
    joined = " ".join(b["content"] for b in bs2).lower()
    check("fan-out: both answers present", "jupiter" in joined and "391" in joined, joined[:400])

    print("== subagent_tasks from the parent")
    cid2b, am3 = send(api, a.model, "Call subagent_tasks with action='list' and reply with its raw output verbatim.", chat_id=cid2)
    m = wait(lambda: (x := messages(api, cid2)[am3]).get("done") and x, a.timeout, "list turn")
    out = json.dumps(m.get("output") or [])
    check("tasks: list shows both runs from the parent chat", all(r in out for r in idx2), out[:300])

    print(f"\n{len(PASSED)}/{len(PASSED) + len(FAILED)} checks passed" + (f", {len(SKIPPED)} skipped" if SKIPPED else ""))
    print("chats:", cid, cid2)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
