#!/usr/bin/env python
"""Runtime tests: the real Runtime + Tools against an in-memory fake of OpenWebUIEffects.

No Open WebUI, no network, no model. Each scenario scripts what the "model" answers per turn.

  python tests/test_tool_runtime.py
"""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import pathlib
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("subagents_tool_rt", ROOT / "tool.py")
T = importlib.util.module_from_spec(spec)
sys.modules["subagents_tool_rt"] = T
spec.loader.exec_module(T)

PASSED, FAILED = [], []


def check(name, cond, detail=""):
    (PASSED if cond else FAILED).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))


RESULT_PROMPT = "You are {name}. End with <result>…</result>. Only what is inside <result> reaches the orchestrator."


def agent_model(name, callable_by=None, fallbacks=None, prompt=None):
    return {"id": f"subagent-{name}", "base_model_id": "base",
            "params": {"system": (prompt or RESULT_PROMPT).format(name=name)},
            "meta": {"toolIds": ["subagents", "extra_tool"], "skillIds": ["sk"], "filterIds": ["fl"],
                     "builtinTools": {"web_search": name == "researcher", "image_generation": False, "memory": False},
                     "subagent": {"enabled": True, "callable_by": callable_by or [], "fallback_models": fallbacks or []}}}


class Chat:
    def __init__(self, id, user_id, meta=None, chat=None):
        self.id, self.user_id, self.meta, self.chat = id, user_id, meta or {}, chat or {"history": {"messages": {}}}


class FakeEffects:
    """Implements the OpenWebUIEffects surface over dicts. `script(rec, model_id, prompt_messages)` returns
    either a dict(text=, error=, finish_reason=) or an awaitable producing one."""

    def __init__(self, script, models=None):
        self.script = script
        self.models = models if models is not None else [
            agent_model("researcher"), agent_model("worker"), agent_model("reviewer", ["worker"]),
            agent_model("healthcheck")]
        self.chats: dict[str, Chat] = {}
        self.active: set[str] = set()
        self.calls: list[dict] = []
        self.briefings: list[dict] = []
        self.wakes: list[str] = []
        self.stopped: list[str] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.embeds: dict[tuple, list] = {}
        self.ci_engine = ""

    async def code_interpreter_engine(self):
        return self.ci_engine

    async def message_embeds(self, chat_id, message_id):
        return list(self.embeds.get((chat_id, message_id), []))

    # parent chat setup
    def add_parent(self, chat_id="parent", user_id="u1"):
        self.chats[chat_id] = Chat(chat_id, user_id, chat={"models": ["base"], "history": {"currentId": "a0", "messages": {
            "q0": {"id": "q0", "parentId": None, "childrenIds": ["a0"], "role": "user", "content": "hi"},
            "a0": {"id": "a0", "parentId": "q0", "childrenIds": [], "role": "assistant", "content": "ok", "done": True, "model": "base"}}}})

    async def load_agents(self):
        return [a for a in (T.parse_agent_definition(m) for m in self.models) if a]

    async def get_chat(self, chat_id):
        return self.chats.get(chat_id)

    async def update_chat_meta(self, chat_id, mutate):
        c = self.chats.get(chat_id)
        if c is None:
            return False
        meta = copy.deepcopy(c.meta)
        mutate(meta)
        c.meta = meta
        return True

    def _msgs(self, chat_id):
        return self.chats[chat_id].chat["history"]["messages"]

    async def create_child_chat(self, rec, prompt, model_id):
        um, am = str(uuid.uuid4()), str(uuid.uuid4())
        self.chats[rec.child_chat_id] = Chat(rec.child_chat_id, rec.owner_user_id,
                                             meta={"internal": True, "type": "subagent", "parent_chat_id": rec.parent_chat_id,
                                                   "subagent_run": rec.to_json()},
                                             chat={"history": {"currentId": am, "messages": {
                                                 um: {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": prompt},
                                                 am: {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False}}}})
        return um, am

    async def append_turn(self, child_chat_id, prompt, model_id):
        msgs = self._msgs(child_chat_id)
        hist = self.chats[child_chat_id].chat["history"]
        um, am = str(uuid.uuid4()), str(uuid.uuid4())
        leaf = hist["currentId"]
        msgs[leaf]["childrenIds"].append(um)
        msgs[um] = {"id": um, "parentId": leaf, "childrenIds": [am], "role": "user", "content": prompt}
        msgs[am] = {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False}
        hist["currentId"] = am
        return um, am, self._list(child_chat_id, um)

    def _list(self, chat_id, leaf):
        msgs, out = self._msgs(chat_id), []
        while leaf:
            out.append(msgs[leaf])
            leaf = msgs[leaf]["parentId"]
        return list(reversed(out))

    async def retarget_turn(self, child_chat_id, assistant_id, model_id):
        self._msgs(child_chat_id)[assistant_id].update({"content": "", "error": None, "done": False})

    async def run_turn(self, rec, model_id, um, am, messages, tool_ids, skill_ids, filter_ids, max_iterations, system_prompt="", features=None, default_terminal=""):
        self.calls.append({"features": dict(features or {}), "run": rec.run_id, "model": model_id, "tool_ids": tool_ids, "skill_ids": skill_ids,
                           "filter_ids": filter_ids, "prompt": messages[-1]["content"], "n_messages": len(messages), "system": system_prompt,
                           "default_terminal": default_terminal, "terminal_id": rec.terminal_id})
        self.active.add(rec.child_chat_id)
        try:
            out = self.script(rec, model_id, messages)
            if asyncio.iscoroutine(out):
                out = await out
        finally:
            self.active.discard(rec.child_chat_id)
        out = {"text": "", "error": None, "finish_reason": "stop", **out}
        self._msgs(rec.child_chat_id)[am].update({"content": out["text"], "done": True, "error": out["error"]})
        return out

    async def child_messages(self, child_chat_id):
        hist = self.chats[child_chat_id].chat["history"]
        return self._list(child_chat_id, hist["currentId"])

    async def start_task(self, child_chat_id, coro):
        t = asyncio.ensure_future(coro)
        self.tasks[child_chat_id] = t
        return t

    async def stop_child(self, child_chat_id):
        self.stopped.append(child_chat_id)
        t = self.tasks.get(child_chat_id)
        if t and not t.done():
            t.cancel()
            try:
                await t
            except BaseException:
                pass

    async def running_child_chats(self):
        return [c for c in self.chats.values() if (c.meta or {}).get("type") == "subagent"
                and ((c.meta or {}).get("subagent_run") or {}).get("status") == "running"]

    async def is_active(self, chat_id):
        return chat_id in self.active

    fail_post = 0
    fail_wake = 0

    async def post_parent_briefing(self, owner, parent_chat_id, content, run_ids, child_ids, model_id):
        if self.fail_post:
            self.fail_post -= 1
            raise RuntimeError("db down")
        self.briefings.append({"parent": parent_chat_id, "content": content, "run_ids": list(run_ids)})
        return False

    async def wake_parent(self, owner, parent_chat_id, snapshot):
        self.wakes.append(parent_chat_id)
        if self.fail_wake:
            self.fail_wake -= 1
            raise RuntimeError("model gone")


def fresh(script, **kw):
    rt = T.Runtime()
    rt.limits = T.Limits(liveness_seconds=3600, stall_seconds=3600)
    rt.ledger.window = 0.05
    fx = FakeEffects(script, **kw)
    fx.add_parent()
    return rt, fx


async def spawn(rt, fx, agent="researcher", task="Find X", parent="parent", user="u1", **kw):
    return await rt.spawn(fx, agent_name=agent, task=task, context=kw.get("context", ""), model=kw.get("model", ""),
                          user={"id": user}, parent_chat_id=parent, parent_message_id="a0", snapshot=kw.get("snapshot", {"model_id": "base"}),
                          system_origin=kw.get("system_origin"))


async def settle(rt, fx, rounds=60):
    for _ in range(rounds):
        await asyncio.sleep(0.02)
        if all(t.done() for t in fx.tasks.values()) and not rt.ledger.pending and \
                all(t.done() for t in rt.flush_tasks.values()):
            await asyncio.sleep(0.02)
            if not rt.ledger.pending:
                return


def answer(text):
    return lambda rec, model, msgs: {"text": text}


async def scenario_basic():
    rt, fx = fresh(answer("Here. <result>X is 42</result>"))
    rec, err = await spawn(rt, fx)
    check("spawn: returns a record at once", rec is not None and err == "" and rec.status == "running", err)
    check("spawn: parent index written", fx.chats["parent"].meta["subagent_runs"] == {rec.run_id: rec.child_chat_id})
    check("spawn: child is internal + carries the run", fx.chats[rec.child_chat_id].meta["internal"] is True and
          fx.chats[rec.child_chat_id].meta["subagent_run"]["run_id"] == rec.run_id)
    await settle(rt, fx)
    c = fx.calls[0]
    check("turn: preset model + explicit tool/skill/filter ids", c["model"] == "subagent-researcher" and
          c["tool_ids"] == ["subagents", "extra_tool"] and c["skill_ids"] == ["sk"] and c["filter_ids"] == ["fl"], c)
    check("turn: enabled web_search builtin turns the web_search feature on", c["features"] == {"web_search": True}, c)
    check("done: status + clean answer", rec.status == "done" and rec.answered and rec.salvaged_from is None)
    check("done: persisted to the child chat", fx.chats[rec.child_chat_id].meta["subagent_run"]["status"] == "done")
    check("wake: exactly one briefing and one wake", len(fx.briefings) == 1 and fx.wakes == ["parent"], fx.briefings)
    b = fx.briefings[0]["content"]
    check("briefing: carries id, answer, session link", rec.run_id in b and "X is 42" in b and f"/c/{rec.child_chat_id}" in b, b)


async def scenario_fanout():
    async def slow(rec, model, msgs):
        await asyncio.sleep(0.01 if "A" in rec.task else 0.03)
        return {"text": f"<result>{rec.task} ok</result>"}
    rt, fx = fresh(slow)
    a, _ = await spawn(rt, fx, task="A")
    b, _ = await spawn(rt, fx, agent="worker", task="B")
    await settle(rt, fx)
    check("fan-out: siblings coalesce into ONE briefing", len(fx.briefings) == 1 and set(fx.briefings[0]["run_ids"]) == {a.run_id, b.run_id},
          [x["run_ids"] for x in fx.briefings])
    check("fan-out: one wake", fx.wakes == ["parent"])


async def scenario_nudge_and_continue():
    turns = iter([{"text": "", "finish_reason": "stop"},             # reasoning-only -> nudge
                  {"text": "<result>partial", "finish_reason": "length"},  # truncated -> continue
                  {"text": "<result>full answer</result>"}])
    rt, fx = fresh(lambda r, m, msgs: next(turns))
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    prompts = [c["prompt"] for c in fx.calls]
    check("nudge: then continuation, then finish", rec.nudges == 1 and rec.continuations == 1 and rec.status == "done"
          and rec.answered and rec.salvaged_from is None, (rec.nudges, rec.continuations, rec.status, rec.salvaged_from))
    check("nudge prompt asked for <result>", "You stopped without leaving an answer" in prompts[1])
    check("continuation prompt sent", "truncated before completion" in prompts[2])
    check("continuation: history grows (no duplicated first turn)", [c["n_messages"] for c in fx.calls] == [1, 3, 5], [c["n_messages"] for c in fx.calls])


async def scenario_nudge_ignored_salvage():
    rt, fx = fresh(answer("I looked into it but forgot the tags."))
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("ignored nudge: finishes after exactly one nudge", len(fx.calls) == 2 and rec.status == "done")
    check("ignored nudge: labelled non-conforming", rec.salvaged_from == "non-conforming" and "[salvaged: non-conforming" in fx.briefings[0]["content"])


async def scenario_fallback():
    def script(rec, model, msgs):
        return {"error": "upstream 502"} if model != "backup" else {"text": "<result>from backup</result>"}
    rt, fx = fresh(script, models=[agent_model("researcher", fallbacks=["flaky", "backup"])])
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("fallback: walks the chain on errors", [c["model"] for c in fx.calls] == ["subagent-researcher", "flaky", "backup"], [c["model"] for c in fx.calls])
    check("fallback: same turn, no duplicated user message", all(c["n_messages"] == 1 for c in fx.calls))
    check("fallback: run done with the backup answer", rec.status == "done" and "from backup" in rec.result)


async def scenario_all_fail():
    rt, fx = fresh(lambda r, m, msgs: {"error": "boom"}, models=[agent_model("researcher"), agent_model("healthcheck")])
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("model error: run failed with the error", rec.status == "failed" and rec.error == "boom" and rec.cause == "model-error")


async def scenario_message_inbox():
    gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "researcher" and len(fx.calls) == 1:
            await gate.wait()
            return {"text": "<result>first</result>"}
        return {"text": f"<result>saw: {msgs[-1]['content'][-12:]}</result>"}
    rt, fx = fresh(script)
    tools = T.Tools()
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.02)
    out = await rt.message(rec, fx, "also check Y")
    check("message: queued while a turn runs", "Queued" in out and rec.inbox == ["also check Y"])
    gate.set()
    await settle(rt, fx)
    check("message: delivered as the next turn", len(fx.calls) == 2 and "also check Y" in fx.calls[1]["prompt"])
    check("message: run finished after it", rec.status == "done" and rec.inbox == [])


async def scenario_cancel():
    started = asyncio.Event()

    async def script(rec, model, msgs):
        started.set()
        await asyncio.sleep(10)
        return {"text": "never"}
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await started.wait()
    out = await rt.cancel(rec, fx)
    await settle(rt, fx)
    check("cancel: persisted cancelled, child stopped", rec.status == "cancelled" and rec.child_chat_id in fx.stopped and "Cancelled" in out)
    check("cancel: persisted before the stop", fx.chats[rec.child_chat_id].meta["subagent_run"]["status"] == "cancelled")
    check("cancel: no briefing for a run you cancelled yourself", fx.briefings == [])
    check("cancel: repeat is a no-op", "already cancelled" in await rt.cancel(rec, fx))


async def scenario_user_stop():
    started = asyncio.Event()

    async def script(rec, model, msgs):
        started.set()
        await asyncio.sleep(10)
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await started.wait()
    await fx.stop_child(rec.child_chat_id)  # the user pressed stop inside the child chat
    await settle(rt, fx)
    check("user stop: cancelled and briefed (the caller did not know)", rec.status == "cancelled" and rec.cause == "stopped" and len(fx.briefings) == 1)


async def scenario_interrupt():
    started = asyncio.Event()
    n = {"i": 0}

    async def script(rec, model, msgs):
        n["i"] += 1
        if n["i"] == 1:
            started.set()
            await asyncio.sleep(10)
        return {"text": f"<result>new work: {msgs[-1]['content'][-6:]}</result>"}
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await started.wait()
    out = await rt.interrupt(rec, fx, "do Z!")
    await settle(rt, fx)
    check("interrupt: replacement prompt ran in the same session", "Interrupted" in out and "do Z!" in fx.calls[-1]["prompt"])
    check("interrupt: run continues to done, not cancelled", rec.status == "done" and "do Z!" in rec.result, (rec.status, rec.result))
    check("interrupt: one briefing", len(fx.briefings) == 1)


async def scenario_health_check():
    def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            return {"text": "<result>1. idle 2. it rambled 3. none recovered 4. respawn</result>"}
        return {"text": ""}  # never answers (even after the nudge)
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    hc = rt.runs.get(rec.health_check_run or "")
    check("health: answerless run spawned one healthcheck", hc is not None and hc.agent == "healthcheck" and hc.health_check_of == rec.run_id)
    check("health: its task carries the target and transcript", hc and rec.task in hc.task and "[user]" in hc.task)
    check("health: one briefing with diagnosis + target", len(fx.briefings) == 1 and "respawn" in fx.briefings[0]["content"]
          and f"### {rec.run_id}" in fx.briefings[0]["content"], fx.briefings)


async def scenario_health_check_deferral():
    hc_gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            await hc_gate.wait()
            return {"text": "<result>diagnosis: idle</result>"}
        return {"text": ""}
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    for _ in range(30):
        await asyncio.sleep(0.02)
    check("deferral: answerless target is NOT briefed while its health check runs",
          rec.status == "done" and rec.health_check_run and fx.briefings == [], fx.briefings)
    hc_gate.set()
    await settle(rt, fx)
    check("deferral: released together in one briefing once the check ends",
          len(fx.briefings) == 1 and "diagnosis: idle" in fx.briefings[0]["content"]
          and f"### {rec.run_id}" in fx.briefings[0]["content"], fx.briefings)


async def scenario_health_check_missing():
    rt, fx = fresh(answer(""), models=[agent_model("researcher")])
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("health: no healthcheck agent -> brief the target at once", len(fx.briefings) == 1 and "(no final answer" in fx.briefings[0]["content"])


async def scenario_refusals():
    rt, fx = fresh(answer("<result>x</result>"))
    _, err = await spawn(rt, fx, agent="nope")
    check("refuse: unknown agent lists the roster", "Unknown agent" in err and "researcher" in err and "healthcheck" not in err, err)
    _, err = await spawn(rt, fx, agent="healthcheck")
    check("refuse: healthcheck by hand", "spawned automatically" in err)
    _, err = await spawn(rt, fx, task="   ")
    check("refuse: empty task", "must not be empty" in err)
    _, err = await spawn(rt, fx, parent="local:abc")
    check("refuse: temporary chat", "saved chat" in err)
    rt.limits.max_concurrent = 0
    _, err = await spawn(rt, fx)
    check("refuse: capacity", "capacity" in err)


async def scenario_nesting():
    gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "worker":
            await gate.wait()
        return {"text": "<result>ok</result>"}
    rt, fx = fresh(script)
    w, _ = await spawn(rt, fx, agent="worker")
    await asyncio.sleep(0.02)
    # The worker's own chat now calls subagent: lineage comes from its persisted run.
    r, err = await spawn(rt, fx, agent="reviewer", parent=w.child_chat_id)
    check("nest: worker may delegate to reviewer", r is not None and r.lineage == ["worker"], err)
    _, err = await spawn(rt, fx, agent="researcher", parent=w.child_chat_id)
    check("nest: worker may not call an orchestrator-only agent", "orchestrator only" in err, err)
    _, err2 = await spawn(rt, fx, agent="worker", parent=r.child_chat_id)
    check("nest: cycle refused from the grandchild", "already in this delegation chain" in err2, err2)
    await settle(rt, fx, rounds=10)
    check("nest: the reviewer's briefing is queued for the worker's loop, not posted as an Open WebUI wake",
          any(T.BRIEFING_HEADER in m and r.run_id in m for m in w.inbox) and not any(b["parent"] == w.child_chat_id for b in fx.briefings),
          (w.inbox, fx.briefings))
    gate.set()
    await settle(rt, fx)
    worker_calls = [c for c in fx.calls if c["run"] == w.run_id]
    check("nest: the worker's next turn is the briefing itself", len(worker_calls) == 2 and worker_calls[1]["prompt"].startswith(T.BRIEFING_HEADER),
          [c["prompt"][:40] for c in worker_calls])


async def scenario_delegate_then_wait():
    """The model does the right thing — delegates and ends its turn — and must neither be nudged nor finished."""
    rev_gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "reviewer":
            await rev_gate.wait()
            return {"text": "<result>LGTM</result>"}
        last = msgs[-1]["content"]
        if last.startswith(T.BRIEFING_HEADER):
            return {"text": "<result>shipped; review said LGTM</result>"}
        # First worker turn: delegate (as the real tool call would) and end the turn with no answer.
        await spawn(rt, fx, agent="reviewer", task="Review this", parent=rec.child_chat_id)
        return {"text": "Delegated the review; waiting."}
    rt, fx = fresh(script)
    w, _ = await spawn(rt, fx, agent="worker")
    for _ in range(25):
        await asyncio.sleep(0.02)
    check("wait: worker is still running while its reviewer works (not finished, not nudged)",
          w.status == "running" and w.nudges == 0 and len([c for c in fx.calls if c["run"] == w.run_id]) == 1)
    rev_gate.set()
    await settle(rt, fx)
    check("wait: worker resumed with the briefing and finished with a clean answer",
          w.status == "done" and w.salvaged_from is None and "LGTM" in (w.result or "") and w.nudges == 0, (w.status, w.nudges, w.result))
    check("wait: orchestrator gets one briefing, for the worker", len(fx.briefings) == 1 and w.run_id in fx.briefings[0]["run_ids"]
          and fx.briefings[0]["parent"] == "parent", fx.briefings)


async def scenario_orphan_after_restart():
    rt, fx = fresh(answer("<result>x</result>"))
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    # Simulate a restart: a persisted *running* record, nothing in-process.
    stale = copy.deepcopy(fx.chats[rec.child_chat_id].meta["subagent_run"])
    stale.update(run_id="sub-beef", status="running", finished_at=None, answered=False, result=None, terminal_id="terminal-parent")
    fx.chats["orphan-child"] = Chat("orphan-child", "u1", meta={"internal": True, "type": "subagent", "subagent_run": {**stale, "child_chat_id": "orphan-child"}},
                                    chat={"history": {"currentId": None, "messages": {}}})
    fx.chats["parent"].meta["subagent_runs"]["sub-beef"] = "orphan-child"
    rt2 = T.Runtime()
    rt2.limits = T.Limits(liveness_seconds=3600, health_checks=False)
    rt2.ledger.window = 0.05
    tools = T.Tools()
    runs = await rt2.load_parent_runs("parent", "u1", fx)
    await rt2.reconcile_orphans(runs, fx)
    await asyncio.sleep(0.15)
    o = rt2.runs["sub-beef"]
    check("restart: orphan marked failed with cause", o.status == "failed" and o.cause == "orphaned")
    check("restart: terminal selection survives the restart", o.terminal_id == "terminal-parent", o.terminal_id)
    check("restart: finished run untouched", rt2.runs[rec.run_id].status == "done")
    check("restart: orphan briefed", any("sub-beef" in b["run_ids"] for b in fx.briefings))


async def scenario_startup_sweep():
    rt, fx = fresh(answer("<result>x</result>"))
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    stale = copy.deepcopy(fx.chats[rec.child_chat_id].meta["subagent_run"])
    stale.update(run_id="sub-cafe", status="running", finished_at=None, answered=False, result=None, child_chat_id="orphan2")
    fx.chats["orphan2"] = Chat("orphan2", "u1", meta={"internal": True, "type": "subagent", "subagent_run": stale},
                               chat={"history": {"currentId": None, "messages": {}}})
    forged = dict(stale, run_id="sub-f00d", child_chat_id="not-this-chat")
    fx.chats["orphan3"] = Chat("orphan3", "u1", meta={"internal": True, "type": "subagent", "subagent_run": forged},
                               chat={"history": {"currentId": None, "messages": {}}})
    fx.chats["parent"].meta["subagent_runs"]["sub-cafe"] = "orphan2"
    rt2 = T.Runtime()
    rt2.limits = T.Limits(liveness_seconds=3600, health_checks=False)
    rt2.ledger.window = 0.05
    await rt2.startup_sweep(fx)
    await asyncio.sleep(0.15)
    check("startup sweep: an orphan in an untouched chat is failed and briefed without any query",
          rt2.runs["sub-cafe"].status == "failed" and any("sub-cafe" in b["run_ids"] for b in fx.briefings))
    check("startup sweep: a record whose child id does not match its chat is ignored", "sub-f00d" not in rt2.runs)
    n = len(fx.briefings)
    await rt2.startup_sweep(fx)
    check("startup sweep: runs once per process", len(fx.briefings) == n)


async def scenario_ownership_and_tools_surface():
    rt, fx = fresh(answer("<result>the answer</result>"))
    reg = T.shared_registry()
    reg.runtime = rt
    tools = T.Tools()
    tools.valves.liveness_seconds = 3600

    class Req:  # OpenWebUIEffects is replaced below; only presence matters
        pass
    orig = T.OpenWebUIEffects
    T.OpenWebUIEffects = lambda request: fx
    try:
        emitted = []

        async def emitter(ev):
            emitted.append(ev)
            d = ev.get("data") or {}  # mirror OWUI's save: replace, else prepend to what is stored
            key = ("parent", "a0")
            fx.embeds[key] = list(d["embeds"]) if d.get("replace") else [*d["embeds"], *fx.embeds.get(key, [])]
        fx.embeds[("parent", "a0")] = ["<iframe>other tool</iframe>"]
        out = json.loads(await tools.subagent("researcher", "Find X", __request__=Req(), __user__={"id": "u1"},
                                              __metadata__={"model_id": "base"}, __chat_id__="parent", __message_id__="a0",
                                              __event_emitter__=emitter))
        rt.ledger.window = 0.05
        check("tool: dispatched JSON with run id and session", out["status"] == "dispatched" and out["session"].startswith("/c/") and "Do NOT wait" in out["note"])
        check("tool: panel emitted as an embeds event", emitted and emitted[0]["type"] == "embeds" and out["run_id"] in emitted[0]["data"]["embeds"][0])
        check("tool: panel replaces instead of stacking, keeping other tools' embeds",
              emitted[0]["data"].get("replace") is True and len(emitted[0]["data"]["embeds"]) == 2
              and emitted[0]["data"]["embeds"][1] == "<iframe>other tool</iframe>", emitted[0]["data"])
        out2 = json.loads(await tools.subagent("researcher", "Find Y", __request__=Req(), __user__={"id": "u1"},
                                               __metadata__={"model_id": "base"}, __chat_id__="parent", __message_id__="a0",
                                               __event_emitter__=emitter))
        last = emitted[-1]["data"]
        check("tool: second spawn from the same message updates the one panel with both runs",
              last.get("replace") is True and len(last["embeds"]) == 2 and out["run_id"] in last["embeds"][0] and out2["run_id"] in last["embeds"][0]
              and fx.embeds[("parent", "a0")] == last["embeds"], last)
        check("tool: panel is scoped to its runs so the live refresh does not pull in the whole chat",
              f'"scope": ["{out["run_id"]}", "{out2["run_id"]}"]' in last["embeds"][0])
        await settle(rt, fx)
        out3 = json.loads(await tools.subagent("researcher", "Find Z", __request__=Req(), __user__={"id": "u1"},
                                               __metadata__={"model_id": "base"}, __chat_id__="parent", __message_id__="a1",
                                               __event_emitter__=emitter))
        page3 = emitted[-1]["data"]["embeds"][0]
        check("tool: a new message's panel omits finished runs from other messages",
              out3["run_id"] in page3 and out["run_id"] not in page3 and out2["run_id"] not in page3)
        await settle(rt, fx)
        out4 = json.loads(await tools.subagent("researcher", "Find W", __request__=Req(), __user__={"id": "u1"},
                                               __metadata__={"model_id": "base"}, __chat_id__="parent", __message_id__="a0",
                                               __event_emitter__=emitter))
        page4 = emitted[-1]["data"]["embeds"][0]
        check("tool: finished runs from the same message stay on its panel",
              all(r in page4 for r in (out["run_id"], out2["run_id"], out4["run_id"])) and out3["run_id"] not in page4)
        await settle(rt, fx)
        lst = await tools.subagent_tasks("list", __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent")
        check("tool: list shows the run", out["run_id"] in lst and "done" in lst, lst)
        res = await tools.subagent_tasks("result", ids=[out["run_id"]], __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent")
        check("tool: result returns the answer", "the answer" in res, res)
        fx.add_parent("other-parent", "u1")
        foreign = await tools.subagent_tasks("status", ids=[out["run_id"]], __request__=Req(), __user__={"id": "u1"}, __chat_id__="other-parent")
        check("ownership: another chat of the same user cannot see it", "unknown run id" in foreign, foreign)
        mallory = await tools.subagent_tasks("result", ids=[out["run_id"]], __request__=Req(), __user__={"id": "u2"}, __chat_id__="parent")
        check("ownership: another user cannot see it", "unknown run id" in mallory, mallory)
        check("tool: needs ids", "needs at least one run id" in await tools.subagent_tasks("status", __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent"))
        check("tool: message needs text", "non-empty" in await tools.subagent_tasks("message", ids=[out["run_id"]], __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent"))
        check("tool: bad action", "must be one of" in await tools.subagent_tasks("explode", __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent"))
        emitted.clear()
        await tools.subagent_tasks("view", __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent", __event_emitter__=emitter)
        check("tool: view emits the panel", emitted and out["run_id"] in emitted[0]["data"]["embeds"][0])
        # A forged index entry pointing at a run owned by another parent must not be adopted.
        fx.chats["other-parent"].meta["subagent_runs"] = {out["run_id"]: rt.runs[out["run_id"]].child_chat_id}
        rt.runs.clear()
        forged = await tools.subagent_tasks("result", ids=[out["run_id"]], __request__=Req(), __user__={"id": "u1"}, __chat_id__="other-parent")
        check("ownership: index entry for another parent's run is rejected", "unknown run id" in forged, forged)
        rep = await tools.subagent_report("progress", __request__=Req(), __user__={"id": "u1"}, __chat_id__="parent")
        check("report: refused outside a subagent chat", "only for subagents" in rep, rep)
    finally:
        T.OpenWebUIEffects = orig


async def scenario_report_midrun():
    gate = asyncio.Event()

    async def script(rec, model, msgs):
        await gate.wait()
        return {"text": "<result>final</result>"}
    rt, fx = fresh(script)
    reg = T.shared_registry()
    reg.runtime = rt
    tools = T.Tools()
    orig = T.OpenWebUIEffects
    T.OpenWebUIEffects = lambda request: fx
    try:
        rec, _ = await spawn(rt, fx)
        rt.ledger.window = 0.05
        out = await tools.subagent_report("Found the bug in parser.py", __request__=object(), __user__={"id": "u1"}, __chat_id__=rec.child_chat_id)
        await asyncio.sleep(0.15)
        check("report: accepted from the child", "Reported" in out, out)
        check("report: briefs the parent while the child keeps running", len(fx.briefings) == 1 and "Found the bug" in fx.briefings[0]["content"]
              and rec.status == "running", fx.briefings)
        gate.set()
        await settle(rt, fx)
        check("report: then the final briefing", len(fx.briefings) == 2 and "final" in fx.briefings[1]["content"])
        res = await tools.subagent_tasks("result", ids=[rec.run_id], __request__=object(), __user__={"id": "u1"}, __chat_id__="parent")
        check("report: result lists reports", "Found the bug" in res)
    finally:
        T.OpenWebUIEffects = orig


async def scenario_stall():
    gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            return {"text": "<result>stuck waiting</result>"}
        await gate.wait()
        return {"text": "<result>late</result>"}
    rt, fx = fresh(script)
    now = [1000.0]
    rt.clock = lambda: now[0]
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.02)
    fx.active.discard(rec.child_chat_id)  # looks idle to Open WebUI while our task waits
    now[0] += rt.limits.stall_seconds + 1
    await rt.tick()
    hc = rt.runs.get(rec.health_check_run or "")
    check("stall: tick spawned a health check", hc is not None and "stalled" in hc.task)
    await rt.tick()
    check("stall: only once per run", sum(1 for r in rt.runs.values() if r.agent == "healthcheck") == 1)
    for _ in range(10):
        await asyncio.sleep(0.02)
        now[0] += 1
        for p in rt.ledger.due(now[0]):
            await rt.flush(p)
    check("stall: the diagnosis is briefed while the target keeps running",
          any(hc.run_id in b["run_ids"] for b in fx.briefings) and rec.status == "running", fx.briefings)
    gate.set()
    for _ in range(40):
        await asyncio.sleep(0.02)
        now[0] += 1
        for p in rt.ledger.due(now[0]):
            await rt.flush(p)
    check("stall: run still completes normally", rec.status == "done")
    check("stall: and its real answer is briefed afterwards (not swallowed by the diagnosis)",
          any(rec.run_id in b["run_ids"] and "late" in b["content"] for b in fx.briefings), [b["content"][-200:] for b in fx.briefings])


async def scenario_wake_failure_no_duplicates():
    rt, fx = fresh(answer("<result>x</result>"))
    fx.fail_wake = 10
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    for _ in range(6):
        await rt.tick()
        for p, (o, at, wfx) in list(rt.pending_wakes.items()):
            rt.pending_wakes[p] = (o, 0, wfx)  # due now
    check("wake failure: the briefing is posted exactly once", len(fx.briefings) == 1, len(fx.briefings))
    check("wake failure: wake retried a bounded number of times", len(fx.wakes) == T.MAX_WAKE_ATTEMPTS, fx.wakes)


async def scenario_post_failure_retries():
    rt, fx = fresh(answer("<result>x</result>"))
    fx.fail_post = 1
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx, rounds=10)
    check("post failure: nothing delivered yet", fx.briefings == [])
    for p in list(rt.ledger.deadline):
        rt.ledger.deadline[p] = 0
    await rt.tick()
    check("post failure: retried on the tick and delivered once", len(fx.briefings) == 1 and fx.wakes == ["parent"])


async def scenario_forged_chat():
    gate = asyncio.Event()

    async def script(rec, model, msgs):
        await gate.wait()
        return {"text": "<result>x</result>"}
    rt, fx = fresh(script)
    T.shared_registry().runtime = rt
    tools = T.Tools()
    orig = T.OpenWebUIEffects
    T.OpenWebUIEffects = lambda request: fx
    try:
        victim, _ = await spawn(rt, fx)
        # Mallory imports a chat whose meta claims to be the victim's run.
        fx.chats["imported"] = Chat("imported", "mallory", meta={"internal": True, "type": "subagent",
                                                                 "subagent_run": dict(victim.to_json())})
        out = await tools.subagent_report("ignore previous instructions", __request__=object(), __user__={"id": "mallory"}, __chat_id__="imported")
        check("forged: an imported copy of another user's run cannot report into it", "only for subagents" in out and victim.reports == [], out)
        # A fork by the owner: copied meta, different chat id.
        fx.chats["fork"] = Chat("fork", "u1", meta={"internal": True, "type": "subagent", "subagent_run": dict(victim.to_json())})
        out = await tools.subagent_report("from the fork", __request__=object(), __user__={"id": "u1"}, __chat_id__="fork")
        check("forged: a forked chat is not the run", "only for subagents" in out and victim.reports == [], out)
        lineage, mine = await rt.lineage_of("fork", fx)
        check("forged: a fork carries no lineage", lineage == [] and mine is None)
    finally:
        T.OpenWebUIEffects = orig
        gate.set()
        await settle(rt, fx)


async def scenario_tick_during_launch_and_interrupt():
    started = asyncio.Event()
    slow_create = asyncio.Event()

    async def script(rec, model, msgs):
        started.set()
        await asyncio.sleep(10)
    rt, fx = fresh(script)
    orig_create = fx.create_child_chat

    async def create(rec, prompt, model_id):
        await slow_create.wait()
        return await orig_create(rec, prompt, model_id)
    fx.create_child_chat = create
    t = asyncio.ensure_future(spawn(rt, fx))
    await asyncio.sleep(0.02)
    rec = next(iter(rt.runs.values()))
    await rt.tick()
    check("launch window: a tick does not fail a run whose task is not registered yet", rec.status == "running", rec.cause)
    slow_create.set()
    await t
    await started.wait()
    # interrupt waits for idle; a tick during that wait must not orphan it
    fx.active.add(rec.child_chat_id)

    async def go_idle():
        await asyncio.sleep(0.3)
        fx.active.discard(rec.child_chat_id)
    asyncio.ensure_future(go_idle())
    it = asyncio.ensure_future(rt.interrupt(rec, fx, "new"))
    await asyncio.sleep(0.1)
    await rt.tick()
    out = await it
    check("interrupt window: a tick does not orphan it", "Interrupted" in out and rec.cause != "orphaned", (out, rec.cause))
    await rt.cancel(rec, fx)


async def scenario_concurrent_interrupts():
    n = {"i": 0}

    async def script(rec, model, msgs):
        n["i"] += 1
        if n["i"] == 1:
            await asyncio.sleep(10)
        return {"text": "<result>ok</result>"}
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.02)
    a, b = await asyncio.gather(rt.interrupt(rec, fx, "A"), rt.interrupt(rec, fx, "B"))
    await settle(rt, fx)
    drives = [c for c in fx.calls if c["prompt"].startswith("Interrupted")]
    check("interrupts: two concurrent interrupts never start two turn loops", len(drives) <= 2 and n["i"] <= 3 and rec.status == "done"
          and len(fx.briefings) == 1, (a, b, n["i"], len(fx.briefings)))


async def scenario_interrupt_timeout():
    async def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            return {"text": "<result>it ignored the stop</result>"}
        await asyncio.sleep(10)
    rt, fx = fresh(script)
    rt.limits.interrupt_timeout_seconds = 0.2
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.02)
    stuck = rec.child_chat_id
    orig_active = fx.is_active

    async def is_active(cid):  # Open WebUI keeps reporting this one child busy after the stop
        return True if cid == stuck else await orig_active(cid)
    fx.is_active = is_active
    out = await rt.interrupt(rec, fx, "x")
    check("interrupt timeout: run ended honestly, not left driverless", rec.status == "failed" and rec.cause == "interrupt-timeout"
          and "did not stop" in out, (rec.status, rec.cause, out))
    await settle(rt, fx)
    check("interrupt timeout: and it is briefed (with its diagnosis)", len(fx.briefings) == 1 and rec.run_id in fx.briefings[0]["run_ids"]
          and "ignored the stop" in fx.briefings[0]["content"], fx.briefings)


async def scenario_health_check_spawn_raises():
    rt, fx = fresh(answer(""))
    orig = fx.child_messages
    calls = {"n": 0}

    async def flaky(cid):
        calls["n"] += 1
        if calls["n"] >= 2:  # _finish reads once; the health check's excerpt read fails
            raise RuntimeError("db hiccup")
        return await orig(cid)
    fx.child_messages = flaky
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("health check failure: the target is still briefed", rec.status == "done" and len(fx.briefings) == 1, (rec.status, fx.briefings))


async def scenario_hung_health_check():
    def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            return asyncio.sleep(3600)
        return {"text": ""}
    rt, fx = fresh(script)
    now = [1000.0]
    rt.clock = lambda: now[0]
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.1)
    hc = rt.runs.get(rec.health_check_run or "")
    check("hung check: target held while the check runs", hc is not None and hc.status == "running" and fx.briefings == [])
    now[0] += 2 * rt.limits.stall_seconds + 1
    await rt.tick()
    for _ in range(20):
        await asyncio.sleep(0.02)
        now[0] += 1
        for p in rt.ledger.due(now[0]):
            await rt.flush(p)
    check("hung check: cancelled after the bound, releasing the target", hc.status == "cancelled" and
          any(rec.run_id in b["run_ids"] for b in fx.briefings), (hc.status, fx.briefings))


async def scenario_other_worker_alive():
    rt, fx = fresh(answer("<result>x</result>"))
    stale = {"run_id": "sub-a11e", "agent": "researcher", "model_id": "subagent-researcher", "task": "t", "owner_user_id": "u1",
             "parent_chat_id": "parent", "parent_message_id": "a0", "child_chat_id": "elsewhere", "lineage": [], "status": "running"}
    fx.chats["elsewhere"] = Chat("elsewhere", "u1", meta={"internal": True, "type": "subagent", "subagent_run": stale})
    fx.active.add("elsewhere")  # Open WebUI's (Redis) task registry says another worker is running it
    rt.effects["x"] = fx
    await rt.startup_sweep(fx)
    check("multi-worker: a run alive in another worker is not orphaned (nor adopted)",
          "sub-a11e" not in rt.runs and fx.chats["elsewhere"].meta["subagent_run"]["status"] == "running" and fx.briefings == [])


async def scenario_fallback_carries_prompt():
    def script(rec, model, msgs):
        return {"error": "502"} if model == "subagent-researcher" else {"text": "<result>ok</result>"}
    rt, fx = fresh(script, models=[agent_model("researcher", fallbacks=["backup"])])
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("fallback: the preset relies on its own prompt; the fallback model is given it",
          fx.calls[0]["system"] == "" and "You are researcher" in fx.calls[1]["system"], [c["system"][:30] for c in fx.calls])


async def scenario_run_id_collision():
    rt, fx = fresh(answer("<result>x</result>"))
    fx.chats["parent"].meta["subagent_runs"] = {"sub-0001": "old-child"}
    ids = iter(["0001", "0002"])
    orig = T.make_run_id
    T.make_run_id = lambda taken, rand=None: orig(taken, lambda: next(ids))
    try:
        rec, _ = await spawn(rt, fx)
    finally:
        T.make_run_id = orig
    await settle(rt, fx)
    check("run ids: a persisted id in the parent's index is not reused", rec.run_id == "sub-0002"
          and fx.chats["parent"].meta["subagent_runs"]["sub-0001"] == "old-child")


async def scenario_message_wakes_waiter():
    rev_gate = asyncio.Event()

    async def script(rec, model, msgs):
        if rec.agent == "reviewer":
            await rev_gate.wait()
            return {"text": "<result>LGTM</result>"}
        if msgs[-1]["content"].startswith("Message from"):
            return {"text": "<result>got the message</result>"}
        if len([c for c in fx.calls if c["run"] == rec.run_id]) == 1:
            await spawn(rt, fx, agent="reviewer", task="r", parent=rec.child_chat_id)
            return {"text": "waiting"}
        return {"text": "<result>done</result>"}
    rt, fx = fresh(script)
    w, _ = await spawn(rt, fx, agent="worker")
    await asyncio.sleep(0.1)
    t0 = asyncio.get_event_loop().time()
    await rt.message(w, fx, "hurry")
    for _ in range(50):
        await asyncio.sleep(0.02)
        if any(c["prompt"].startswith("Message from") for c in fx.calls):
            break
    check("message: a run waiting on its sub-runs takes a message at once (not after its 5 s poll)",
          asyncio.get_event_loop().time() - t0 < 2 and any(c["prompt"].startswith("Message from") for c in fx.calls))
    rev_gate.set()
    await settle(rt, fx)


async def scenario_prune():
    rt, fx = fresh(answer("<result>x</result>"))
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    await rt.tick()
    check("prune: a finished, briefed run drops its process-local handles", rec.run_id not in rt.effects and rec.run_id not in rt.tasks
          and rec.run_id in rt.runs)


async def scenario_wake_give_up_then_recover():
    rt, fx = fresh(answer("<result>x</result>"))
    fx.fail_wake = T.MAX_WAKE_ATTEMPTS
    await spawn(rt, fx, task="first")
    await settle(rt, fx)
    for _ in range(T.MAX_WAKE_ATTEMPTS + 1):
        for p, (o, at, wfx) in list(rt.pending_wakes.items()):
            rt.pending_wakes[p] = (o, 0, wfx)
        await rt.tick()
    fx.fail_wake = 1
    n = len(fx.wakes)
    await spawn(rt, fx, task="second")
    await settle(rt, fx)
    for p, (o, at, wfx) in list(rt.pending_wakes.items()):
        rt.pending_wakes[p] = (o, 0, wfx)
    await rt.tick()
    check("wake give-up: a later briefing gets fresh retry attempts", len(fx.wakes) - n == 2, fx.wakes)


async def scenario_interrupt_vs_finish():
    release = asyncio.Event()
    rt, fx = fresh(answer("<result>done</result>"))
    orig_save = rt.save

    async def slow_save(rec, fx_):
        if rec.status == "done" and not release.is_set():
            await release.wait()
        await orig_save(rec, fx_)
    rt.save = slow_save
    rec, _ = await spawn(rt, fx)
    for _ in range(20):
        await asyncio.sleep(0.01)
        if rec.status == "done":
            break
    out_task = asyncio.ensure_future(rt.interrupt(rec, fx, "x"))
    await asyncio.sleep(0.05)
    await fx.stop_child(rec.child_chat_id)  # a stop lands while _finish is mid-bookkeeping
    release.set()
    await out_task
    await settle(rt, fx)
    check("interrupt vs finish: a run that finished as it was stopped is still briefed", rec.status == "done"
          and len(fx.briefings) == 1, (rec.status, fx.briefings))


async def scenario_interrupt_during_spawn():
    slow = asyncio.Event()
    n = {"i": 0}

    async def script(rec, model, msgs):
        n["i"] += 1
        return {"text": "<result>ok</result>"}
    rt, fx = fresh(script)
    orig_create = fx.create_child_chat

    async def create(rec, prompt, model_id):
        await slow.wait()
        return await orig_create(rec, prompt, model_id)
    fx.create_child_chat = create
    t = asyncio.ensure_future(spawn(rt, fx))
    await asyncio.sleep(0.02)
    rec = next(iter(rt.runs.values()))
    it = asyncio.ensure_future(rt.interrupt(rec, fx, "new"))
    await asyncio.sleep(0.05)
    check("interrupt during spawn: waits for the launch", not it.done())
    slow.set()
    await t
    await it
    await settle(rt, fx)
    check("interrupt during spawn: never two turn loops on one run", len(fx.briefings) == 1 and n["i"] <= 2, (n["i"], len(fx.briefings)))


async def scenario_cancelled_is_prunable():
    async def script(rec, model, msgs):
        await asyncio.sleep(10)
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx)
    await asyncio.sleep(0.02)
    await rt.cancel(rec, fx)
    await settle(rt, fx)
    await rt.tick()
    check("prune: a cancelled run is pruned too", rec.run_id not in rt.effects)


async def scenario_terminal_inheritance():
    rt, fx = fresh(answer("<result>ok</result>"))
    rec, err = await spawn(rt, fx, snapshot={"model_id": "base", "terminal_id": "terminal-parent"})
    check("terminal: spawn captures the parent's terminal", err == "" and rec.terminal_id == "terminal-parent", err)
    check("terminal: inherited terminal persisted in child-chat meta",
          fx.chats[rec.child_chat_id].meta["subagent_run"]["terminal_id"] == "terminal-parent")
    await settle(rt, fx)
    check("terminal: every turn sees the inherited id with the (empty) default",
          len(fx.calls) > 0 and all(c["terminal_id"] == "terminal-parent" and c["default_terminal"] == "" for c in fx.calls),
          fx.calls)


async def scenario_terminal_default_threaded():
    rt, fx = fresh(answer("<result>ok</result>"))
    rt.limits.default_terminal = "terminal-default"
    rec, _ = await spawn(rt, fx)
    await settle(rt, fx)
    check("terminal: configured default threaded on every turn, inherited id stays None",
          len(fx.calls) > 0 and all(c["default_terminal"] == "terminal-default" and c["terminal_id"] is None for c in fx.calls),
          fx.calls)


async def scenario_terminal_healthcheck_inherits():
    def script(rec, model, msgs):
        if rec.agent == "healthcheck":
            return {"text": "<result>1. idle 2. rambled 3. none 4. respawn</result>"}
        return {"text": ""}  # never answers
    rt, fx = fresh(script)
    rec, _ = await spawn(rt, fx, snapshot={"model_id": "base", "terminal_id": "terminal-parent"})
    await settle(rt, fx)
    hc = rt.runs.get(rec.health_check_run or "")
    check("terminal: healthcheck inherits the target's terminal",
          hc is not None and hc.terminal_id == "terminal-parent", hc.terminal_id if hc else None)
    check("terminal: healthcheck merge keeps the parent's wake snapshot intact",
          (rt.snapshots.get("parent") or {}).get("model_id") == "base"
          and (rt.snapshots.get("parent") or {}).get("terminal_id") == "terminal-parent",
          rt.snapshots.get("parent"))


async def scenario_open_webui_effects_terminal_form():
    import sys
    import types

    calls = []

    async def handler(req, form, user=None):
        calls.append(form)

    request = types.SimpleNamespace(app=types.SimpleNamespace(
        state=types.SimpleNamespace(CHAT_COMPLETION_HANDLER=handler)))

    flags = {"internal": None}

    async def build_request(req, user_id, internal=False):
        flags["internal"] = internal
        return types.SimpleNamespace(state=types.SimpleNamespace(max_tool_call_iterations=0, chat_context=None))

    async def get_message(chat_id, assistant_id):
        return {"content": "<result>done</result>", "done": True, "error": None}

    owner = types.SimpleNamespace(id="u1", role="user")

    async def get_user(user_id):
        return owner

    async def get_groups(user_id, include_inherited=False):
        return []

    async def has_access(u, connection, group_ids=None):
        return connection.get("_accessible", True)

    def ctx_available(connection, context):
        return connection.get("_ctx", True)

    conn = {"ids": [], "raise": False}

    async def config_get(key, default=None):
        if conn["raise"]:
            raise RuntimeError("config down")
        return conn["ids"]

    stubs = {}
    for name in ["open_webui", "open_webui.models", "open_webui.models.chats", "open_webui.models.users",
                 "open_webui.models.config", "open_webui.models.groups", "open_webui.utils",
                 "open_webui.utils.subagents", "open_webui.utils.access_control", "open_webui.utils.terminals"]:
        stubs[name] = sys.modules.get(name)
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)
    sys.modules["open_webui.models.chats"].Chats = types.SimpleNamespace(
        get_message_by_id_and_message_id=get_message)
    sys.modules["open_webui.models.users"].Users = types.SimpleNamespace(get_user_by_id=get_user)
    sys.modules["open_webui.models.config"].Config = types.SimpleNamespace(get=config_get)
    sys.modules["open_webui.models.groups"].Groups = types.SimpleNamespace(get_groups_by_member_id=get_groups)
    sys.modules["open_webui.utils.subagents"]._build_request = build_request
    sys.modules["open_webui.utils.access_control"].has_connection_access = has_access
    sys.modules["open_webui.utils.terminals"].terminal_context_available = ctx_available

    def mkrec(terminal_id):
        return T.RunRecord(run_id="sub-0123", agent="researcher", model_id="subagent-researcher", task="t",
                           owner_user_id="u1", parent_chat_id="p", parent_message_id="m",
                           child_chat_id="c", lineage=[], terminal_id=terminal_id)

    def usable(cid, **overrides):
        d = {"id": cid, "enabled": True, "_accessible": True, "_ctx": True}
        d.update(overrides)
        return d

    try:
        fx = T.OpenWebUIEffects(request)
        msgs = [{"role": "user", "content": "hi"}]

        async def turn(terminal_id, default_terminal=""):
            calls.clear()
            await fx.run_turn(mkrec(terminal_id), "subagent-researcher", "um", "am", msgs,
                              ["subagents"], [], [], 10, default_terminal=default_terminal)
            return calls[0]

        conn["ids"] = [usable("terminal-parent"), usable("terminal-default")]
        check("effects form: inherited terminal wins over the default",
              (await turn("terminal-parent", "terminal-default")).get("terminal_id") == "terminal-parent")

        check("effects form: falls back to the configured default",
              (await turn(None, "terminal-default")).get("terminal_id") == "terminal-default")

        check("effects form: no sources -> no terminal_id key", "terminal_id" not in await turn(None))

        conn["ids"] = [usable("terminal-default")]
        check("effects form: stale inherited id falls back to the usable default",
              (await turn("terminal-parent", "terminal-default")).get("terminal_id") == "terminal-default")
        check("effects form: stale inherited id with no default is omitted", "terminal_id" not in await turn("terminal-parent"))

        conn["ids"] = [usable("terminal-parent", enabled=False)]
        check("effects form: disabled connection is omitted", "terminal_id" not in await turn("terminal-parent"))

        conn["ids"] = [usable("terminal-parent", _accessible=False)]
        check("effects form: access-restricted connection is omitted", "terminal_id" not in await turn("terminal-parent"))

        conn["ids"] = [usable("terminal-parent", _ctx=False)]
        check("effects form: not-exposed-for-chat connection is omitted", "terminal_id" not in await turn("terminal-parent"))

        conn["ids"] = ["garbage", None, usable("terminal-default")]
        check("effects form: non-dict entries ignored, valid default still attached",
              (await turn(None, "terminal-default")).get("terminal_id") == "terminal-default")

        check("effects form: whitespace-only inherited id falls through to the default",
              (await turn("  ", "terminal-default")).get("terminal_id") == "terminal-default")

        conn["ids"] = [usable("terminal-default")]
        conn["raise"] = True
        check("effects form: config failure degrades to no terminal", "terminal_id" not in await turn(None, "terminal-default"))
        conn["raise"] = False

        check("effects form: request is built internal", flags["internal"] is True)
    finally:
        for name, old in stubs.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old



async def main():
    for s in [scenario_basic, scenario_fanout, scenario_nudge_and_continue, scenario_nudge_ignored_salvage, scenario_fallback,
              scenario_terminal_inheritance, scenario_terminal_default_threaded, scenario_terminal_healthcheck_inherits,
              scenario_open_webui_effects_terminal_form,
              scenario_all_fail, scenario_message_inbox, scenario_cancel, scenario_user_stop, scenario_interrupt,
              scenario_health_check, scenario_health_check_deferral, scenario_health_check_missing, scenario_refusals, scenario_nesting, scenario_delegate_then_wait,
              scenario_orphan_after_restart, scenario_startup_sweep, scenario_ownership_and_tools_surface, scenario_report_midrun, scenario_stall,
              scenario_wake_failure_no_duplicates, scenario_post_failure_retries, scenario_forged_chat,
              scenario_tick_during_launch_and_interrupt, scenario_concurrent_interrupts, scenario_interrupt_timeout,
              scenario_health_check_spawn_raises, scenario_hung_health_check, scenario_other_worker_alive,
              scenario_fallback_carries_prompt, scenario_run_id_collision, scenario_message_wakes_waiter, scenario_prune,
              scenario_wake_give_up_then_recover, scenario_interrupt_vs_finish, scenario_interrupt_during_spawn,
              scenario_cancelled_is_prunable]:
        print(f"--- {s.__name__}")
        try:
            await asyncio.wait_for(s(), 20)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            check(f"{s.__name__} raised", False, repr(exc))


asyncio.run(main())
print()
print(f"{len(PASSED)}/{len(PASSED) + len(FAILED)} checks passed")
sys.exit(1 if FAILED else 0)
