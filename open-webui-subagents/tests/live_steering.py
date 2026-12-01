#!/usr/bin/env python
"""Live steering test: nesting (worker -> reviewer), message, interrupt, cancel — real model, real server.

  python tests/live_steering.py --base-url http://localhost:3112
"""
from __future__ import annotations

import argparse
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import live_smoke as L  # noqa: E402

check = L.check


def child_run(api, child):
    return (api.call("GET", f"/api/v1/chats/{child}").get("meta") or {}).get("subagent_run") or {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:3112")
    L.add_auth_args(ap)
    ap.add_argument("--model", default="qwen3.8-27b")
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    L.validate_other_args(a)
    api = L.connect(a)

    print("== nesting: worker delegates to reviewer")
    cid, am = L.send(api, a.model, "Delegate to the worker agent with the subagent tool. The worker's task, verbatim: "
                     "'Write a Python one-liner that reverses a string s. Then you MUST delegate a review of that one-liner "
                     "to the reviewer agent with the subagent tool, end your turn, and when the review arrives, give the "
                     "final answer including the reviewer's verdict.' Then end your turn without doing it yourself.")
    print("parent chat:", cid)
    idx = L.wait(lambda: L.run_index(api, cid), a.timeout, "worker indexed")
    wid, wchild = next(iter(idx.items()))
    wchild = L.child_chat(wchild)
    sub = L.wait(lambda: L.run_index(api, wchild), a.timeout, "reviewer indexed on the worker's chat", step=3)
    rid, rchild = next(iter(sub.items()))
    rchild = L.child_chat(rchild)
    rr = child_run(api, rchild)
    check("nest: reviewer spawned from the worker's own chat", rr.get("agent") == "reviewer" and rr.get("lineage") == ["worker"], rr.get("lineage"))
    final = L.wait(lambda: (r := child_run(api, wchild)).get("status") not in (None, "running") and r, a.timeout, "worker finished", step=3)
    check("nest: worker finished after receiving the review", final["status"] == "done" and final["answered"], final.get("status"))
    wmsgs = L.messages(api, wchild)
    check("nest: the reviewer's briefing landed in the worker's chat", any(str(m.get("content", "")).startswith("[SUBAGENT BRIEFING]") and rid in m["content"] for m in wmsgs.values()))
    check("nest: worker's answer reached the orchestrator",
          L.wait(lambda: [b for b in L.briefings(L.messages(api, cid)) if wid in b["content"]], a.timeout, "worker briefing"))

    print("== message + cancel")
    cid2, am2 = L.send(api, a.model, "Delegate to the researcher agent with the subagent tool: 'Write a detailed 1500-word history of "
                       "the printing press, with sections.' Then end your turn.")
    idx2 = L.wait(lambda: L.run_index(api, cid2), a.timeout, "run indexed")
    run2, child2 = next(iter(idx2.items()))
    child2 = L.child_chat(child2)
    L.wait(lambda: L.messages(api, cid2)[am2].get("done"), a.timeout, "parent turn")
    _, am3 = L.send(api, a.model, f"Call subagent_tasks with action='message', ids=['{run2}'], text='Also mention Gutenberg's birth year.' "
                    "Then reply with the tool output verbatim.", chat_id=cid2)
    m = L.wait(lambda: (x := L.messages(api, cid2)[am3]).get("done") and x, a.timeout, "message turn")
    check("message: queued (or the run had already finished)", "Queued" in str(m.get("output")) or "nothing to deliver" in str(m.get("output")), str(m.get("output"))[:300])
    _, am4 = L.send(api, a.model, f"Call subagent_tasks with action='cancel' and ids=['{run2}']. Reply with the tool output verbatim.", chat_id=cid2)
    m = L.wait(lambda: (x := L.messages(api, cid2)[am4]).get("done") and x, a.timeout, "cancel turn")
    r2 = child_run(api, child2)
    check("cancel: run cancelled (or already done) and persisted", r2.get("status") in ("cancelled", "done"), r2.get("status"))
    if r2.get("status") == "cancelled":
        # A stopped child stops growing: its visible text must not change after the cancel.
        before = [len(str(x.get("content") or "")) for x in L.messages(api, child2).values()]
        time.sleep(10)
        after = [len(str(x.get("content") or "")) for x in L.messages(api, child2).values()]
        check("cancel: child stopped producing output", before == after, (before, after))
        check("cancel: no briefing for a run the caller cancelled",
              not [b for b in L.briefings(L.messages(api, cid2)) if run2 in b["content"]])

    print("== interrupt")
    cid3, am5 = L.send(api, a.model, "Delegate to the researcher agent with the subagent tool: 'Write a detailed 2000-word essay on the "
                       "history of bridges, with many sections.' Then end your turn.")
    idx3 = L.wait(lambda: L.run_index(api, cid3), a.timeout, "run indexed")
    run3, child3 = next(iter(idx3.items()))
    child3 = L.child_chat(child3)
    L.wait(lambda: L.messages(api, cid3)[am5].get("done"), a.timeout, "parent turn")
    _, am6 = L.send(api, a.model, f"Call subagent_tasks with action='interrupt', ids=['{run3}'], text='Stop the essay. Instead answer only: "
                    "what is the longest bridge in the world? One sentence.' Reply with the tool output verbatim.", chat_id=cid3)
    m = L.wait(lambda: (x := L.messages(api, cid3)[am6]).get("done") and x, a.timeout, "interrupt turn")
    out = str(m.get("output"))
    check("interrupt: accepted (or the run had already finished)", "Interrupted" in out or "already done" in out or "finished" in out, out[:300])
    r3 = L.wait(lambda: (r := child_run(api, child3)).get("status") not in (None, "running") and r, a.timeout, "interrupted run finished", step=3)
    if "Interrupted" in out:
        check("interrupt: same session continued with the new instructions", r3["status"] == "done" and
              any("Interrupted by the agent" in str(x.get("content")) for x in L.messages(api, child3).values()))
        check("interrupt: answer is about the longest bridge", "bridge" in (r3.get("result") or "").lower(), (r3.get("result") or "")[:200])

    print(f"\n{len(L.PASSED)}/{len(L.PASSED) + len(L.FAILED)} checks passed")
    print("chats:", cid, cid2, cid3)
    return 1 if L.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
