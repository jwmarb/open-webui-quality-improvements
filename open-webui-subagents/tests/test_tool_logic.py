#!/usr/bin/env python
"""Pure-logic tests for tool.py (no Open WebUI needed).

  python tests/test_tool_logic.py
"""
from __future__ import annotations
import ast
import importlib.util
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("subagents_tool", ROOT / "tool.py")
T = importlib.util.module_from_spec(spec)
sys.modules["subagents_tool"] = T
spec.loader.exec_module(T)

PASSED, FAILED = [], []


def check(name, cond, detail=""):
    (PASSED if cond else FAILED).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))


def agent(name, callable_by=None, prompt="Do it. End with <result>…</result>.", fallbacks=None, **kw):
    model = {"id": f"subagent-{name}", "base_model_id": "base", "params": {"system": prompt},
             "meta": {"subagent": {"enabled": True, "callable_by": callable_by or [], "fallback_models": fallbacks or []},
                      "toolIds": kw.get("tool_ids", ["subagents"]), "skillIds": [], "filterIds": []}}
    return T.parse_agent_definition(model)


# --- agent marker ---------------------------------------------------------
check("marker: enabled agent parses", agent("reviewer") is not None and agent("reviewer").name == "reviewer")
for bad, label in [({"id": "x", "meta": {}}, "no marker"),
                   ({"id": "x", "meta": {"subagent": {"enabled": "true"}}}, "enabled is a string"),
                   ({"id": "x", "meta": {"subagent": True}}, "marker not a dict"),
                   ({"meta": {"subagent": {"enabled": True}}}, "no id"),
                   ("garbage", "not a dict"),
                   ({"id": "x", "meta": "oops"}, "meta not a dict")]:
    check(f"marker: rejects {label}", T.parse_agent_definition(bad) is None)
a = T.parse_agent_definition({"id": "plain-model", "meta": {"subagent": {"enabled": True, "callable_by": "Worker, any"}}})
check("marker: comma string callable_by is lower-cased list", a.callable_by == ["worker", "any"], a.callable_by)
check("marker: non-prefixed id keeps its name", a.name == "plain-model")
r = T.parse_agent_definition({"id": "subagent-researcher", "meta": {"subagent": {"enabled": True},
    "builtinTools": {"web_search": True, "knowledge": True, "image_generation": False, "memory": "yes"}}})
check("features: enabled web_search builtin requests the web_search feature", T.agent_features(r).get("web_search") is True, T.agent_features(r))
check("features: explicit false is honoured", "image_generation" not in T.agent_features(r))
check("features: a missing builtinTools key counts as enabled, as in Open WebUI",
      T.agent_features(a) == {"web_search": True, "image_generation": True, "memory": True}, T.agent_features(a))
check("features: code_interpreter only with the jupyter engine",
      "code_interpreter" not in T.agent_features(a, "pyodide") and T.agent_features(a, "jupyter").get("code_interpreter") is True)
leg = T.parse_agent_definition({"id": "legacy-agent", "params": {"function_calling": "legacy"}, "meta": {"subagent": {"enabled": True}}})
check("features: legacy function calling requests none (they would force per-turn handlers)", T.agent_features(leg, "jupyter") == {})
check("panel: viewer html is recognised as our embed", T.is_panel_embed(T.render_viewer_html([], "p", 0.0)) and not T.is_panel_embed("<html>x</html>"))

agents = [agent("researcher"), agent("worker"), agent("reviewer", ["worker"]), agent("healthcheck"), agent("pub", ["any"])]
check("find_agent: by short name", T.find_agent(agents, "reviewer").model_id == "subagent-reviewer")
check("find_agent: by model id", T.find_agent(agents, "subagent-worker").name == "worker")
check("find_agent: case-insensitive", T.find_agent(agents, "RESEARCHER").name == "researcher")
check("find_agent: unknown is None", T.find_agent(agents, "nope") is None)

# --- lineage ----------------------------------------------------------------
rev, wrk, res, pub = (T.find_agent(agents, n) for n in ("reviewer", "worker", "researcher", "pub"))
check("lineage: orchestrator may call anything", all(T.lineage_rejection([], x) is None for x in agents))
check("lineage: worker may call reviewer", T.lineage_rejection(["worker"], rev) is None)
check("lineage: researcher may not call reviewer", "may be called by worker" in (T.lineage_rejection(["researcher"], rev) or ""))
check("lineage: absent callable_by is orchestrator-only", "orchestrator only" in (T.lineage_rejection(["worker"], res) or ""))
check("lineage: any is public", T.lineage_rejection(["worker", "reviewer"], pub) is None)
r = T.lineage_rejection(["worker", "reviewer"], wrk) or ""
check("lineage: cycle refused, chain named", "already in this delegation chain" in r and "worker → reviewer → worker" in r, r)
check("lineage: cycle rule wins over callable_by=any", "already in" in (T.lineage_rejection(["pub"], pub) or ""))
check("lineage: system origin skips callable_by", T.lineage_rejection(["researcher"], rev, system=True) is None)
check("lineage: system origin keeps the cycle rule", T.lineage_rejection(["worker"], wrk, system=True) is not None)
check("spawnable: healthcheck never offered", "healthcheck" not in [a.name for a in T.spawnable_agents(agents, [])])
check("spawnable: worker sees reviewer + pub", sorted(a.name for a in T.spawnable_agents(agents, ["worker"])) == ["pub", "reviewer"])

# --- fallback chain -------------------------------------------------------
fa = agent("f", fallbacks=["m2", "M2", "subagent-f", "m3"])
check("fallback: preset first, deduped case-insensitively", T.fallback_chain(fa) == ["subagent-f", "m2", "m3"], T.fallback_chain(fa))
check("fallback: explicit model is a singleton", T.fallback_chain(fa, "  other ") == ["other"])

# --- answers ------------------------------------------------------------------
RP = "End with <result>."
check("answer: plain prompt accepts any visible text", T.qualifies_as_answer("hi", "no contract"))
check("answer: empty never qualifies", not T.qualifies_as_answer("   ", None))
check("answer: contract needs a complete element", not T.qualifies_as_answer("<result> half", RP))
check("answer: contract accepts complete element", T.qualifies_as_answer("x <result>ok</result>", RP))
check("answer: close before open does not count", not T.qualifies_as_answer("</result> <result>", RP))
check("unclosed result detected", T.has_unclosed_result("a <result> b") and not T.has_unclosed_result("<result>b</result>"))
check("extract_result_text strips the tags", T.extract_result_text("pre <result>\n body \n</result> post") == "body")

msg_reasoning_only = {"content": "", "output": [{"type": "reasoning", "content": [{"type": "output_text", "text": "secret"}]}]}
check("visible text: reasoning-only message is empty (measured shape)", T.visible_text_of(msg_reasoning_only) == "")
msg = {"content": "ignored", "output": [{"type": "reasoning", "content": [{"text": "think"}]},
                                       {"type": "message", "content": [{"type": "output_text", "text": "visible"}]}]}
check("visible text: output message parts win, reasoning excluded", T.visible_text_of(msg) == "visible")
check("visible text: content fallback strips reasoning details",
      T.visible_text_of({"content": '<details type="reasoning" done="true">x</details>\nAnswer'}) == "Answer")
check("visible text: non-dict is empty", T.visible_text_of(None) == "")

# --- salvage ladder -------------------------------------------------------------
big = "x" * T.SUBSTANTIAL_ANSWER_CHARS
cases = [
    ("clean answer", ["<result>a</result>"], [], RP, False, (True, None)),
    ("earlier strict answer behind filler", ["<result>real</result>", "ok done"], [], RP, False, (True, "earlier-message")),
    ("report args", ["filler"], ["<result>from report</result>"], RP, False, (True, "done-arguments")),
    ("substantial last text, truncated", [big + " <result> cut"], [], RP, True, (True, "truncated-answer")),
    ("substantial earlier text", [big, "short"], [], RP, False, (True, "earlier-message")),
    ("any text", ["short"], [], RP, False, (True, "non-conforming")),
    ("nothing", ["", "  "], [], RP, False, (False, None)),
    ("no contract: last text is clean", ["anything"], [], "plain", False, (True, None)),
]
for name, texts, reps, prompt, trunc, want in cases:
    got = T.extract_run_result(texts, reps, prompt, trunc)
    check(f"salvage: {name}", (got.answered, got.salvaged_from) == want, (got.answered, got.salvaged_from))
check("salvage: 399 chars is not substantial", T.extract_run_result(["y" * 399], [], RP).salvaged_from == "non-conforming")

# --- turn policy ---------------------------------------------------------------
base = dict(error=None, system_prompt=RP, inbox=[], continuations=0, nudges=0)
check("turn: error wins", T.next_turn(text="x", finish_reason=None, **{**base, "error": "boom"})[0] == "error")
check("turn: inbox before anything else", T.next_turn(text="", finish_reason="length", **{**base, "inbox": ["hey"]})[0] == "inbox")
check("turn: inbox text carries the message", "hey" in T.next_turn(text="", finish_reason=None, **{**base, "inbox": ["hey"]})[1])
check("turn: length + no answer -> continue", T.next_turn(text="<result> half", finish_reason="length", **base)[0] == "continue")
check("turn: unclosed result w/o finish_reason -> continue", T.next_turn(text="<result> half", finish_reason=None, **base)[0] == "continue")
check("turn: continuation bound is 3",
      T.next_turn(text="<result> half", finish_reason="length", **{**base, "continuations": 3})[0] == "nudge")
check("turn: answered length stop finishes", T.next_turn(text="<result>a</result>", finish_reason="length", **base)[0] == "finish")
check("turn: no answer -> one nudge", T.next_turn(text="", finish_reason="stop", **base)[0] == "nudge")
check("turn: nudge is spent once", T.next_turn(text="", finish_reason="stop", **{**base, "nudges": 1})[0] == "finish")
check("turn: nudge text names <result> under the contract", "<result>" in T.nudge_message(True) and "<result>" not in T.nudge_message(False))

# --- transitions -----------------------------------------------------------------
def rec(**kw):
    d = dict(run_id="sub-0001", agent="worker", model_id="subagent-worker", task="t", owner_user_id="u",
             parent_chat_id="p", parent_message_id="m", child_chat_id="c", lineage=[], started_at=100.0)
    d.update(kw)
    return T.RunRecord(**d)

r = rec()
check("transition: running -> done", T.RunRegistry.transition_status(r, "done", 200) and r.status == "done" and r.finished_at == 200)
check("transition: done is terminal", not T.RunRegistry.transition_status(r, "failed", 201) and r.status == "done")
r = rec(); T.RunRegistry.transition_status(r, "failed", 200)
check("transition: recent failed -> done is a late completion", T.RunRegistry.transition_status(r, "done", 300) and r.cause == "late-completion")
r = rec(); T.RunRegistry.transition_status(r, "failed", 200)
check("transition: stale failed is not revived", not T.RunRegistry.transition_status(r, "done", 200 + T.REVIVAL_WINDOW_SECONDS + 1))
r = rec(); T.RunRegistry.transition_status(r, "cancelled", 150)
check("transition: cancelled is terminal", not T.RunRegistry.transition_status(r, "done", 151))
check("transition: unknown target refused", not T.RunRegistry.transition_status(rec(), "exploded", 1))

# --- record round trip ----------------------------------------------------------
r = rec(reports=[{"at": 1, "message": "m"}], inbox=["x"])
r2 = T.RunRecord.from_json(json.loads(json.dumps(r.to_json())))
check("record: JSON round trip", r2 == r)
check("record: bad run id rejected", T.RunRecord.from_json({**r.to_json(), "run_id": "evil"}) is None)
check("record: bad status rejected", T.RunRecord.from_json({**r.to_json(), "status": "zombie"}) is None)
check("record: non-string health_check_of dropped", T.RunRecord.from_json({**r.to_json(), "health_check_of": 5}).health_check_of is None)
check("record: unknown keys ignored", T.RunRecord.from_json({**r.to_json(), "future_field": 1}) is not None)
check("record: not a dict", T.RunRecord.from_json("x") is None)
# terminal_id is part of the persistence path (child-chat meta["subagent_run"])
rec_t = rec(terminal_id="terminal-parent")
r3 = T.RunRecord.from_json(json.loads(json.dumps(rec_t.to_json())))
check("record: terminal_id round-trips", r3.terminal_id == "terminal-parent" and r3 == rec_t, r3.terminal_id)
legacy = rec_t.to_json(); legacy.pop("terminal_id")
check("record: legacy record without terminal_id loads as None", T.RunRecord.from_json(legacy).terminal_id is None)
check("record: non-string terminal_id normalized to None", T.RunRecord.from_json({**rec_t.to_json(), "terminal_id": 5}).terminal_id is None)

ids = iter(["0001", "0001", "0002"])
check("run id: collision retried", T.make_run_id({"sub-0001"}, lambda: next(ids)) == "sub-0002")
check("run id: format", re.match(r"^sub-[0-9a-f]{4}$", T.make_run_id(set())))

# --- rendering -----------------------------------------------------------------------
r = rec(status="done", finished_at=165, answered=True, result="pre <result>THE ANSWER</result>")
blk = T.render_run_block(r, 30000, 1000)
check("block: names id, agent, status, duration, session link",
      all(s in blk for s in ("sub-0001", "worker", "done", "1m05s", "/c/c")) and "THE ANSWER" in blk and "<result>" not in blk, blk)
r.salvaged_from = "non-conforming"
check("block: salvage is labelled", "[salvaged: non-conforming" in T.render_run_block(r, 30000, 1000))
check("block: max_output clips the copy only", "[output truncated" in T.render_run_block(rec(status="done", finished_at=1, answered=True, result="z" * 50), 10, 1) )
check("block: failed without answer says so", "(no final answer" in T.render_run_block(rec(status="failed", finished_at=1), 100, 1))
blk = T.render_run_block(rec(status="failed", finished_at=1, answered=True, result="half done", salvaged_from="non-conforming", error="boom"), 30000, 1000)
check("block: failed run shows partial output",
      "Partial output" in blk and "half done" in blk and "Error: boom" in blk and "[salvaged:" not in blk, blk)
check("block: failed run's salvage reason is named in the headline parentheses",
      "Partial output (the last text this failed run produced, salvaged from non-conforming):" in blk, blk)
check("block: failed run without a salvage reason keeps the plain headline",
      "Partial output (the last text this failed run produced):" in T.render_run_block(
          rec(status="failed", finished_at=1, answered=True, result="half done", error="boom"), 30000, 1000))
check("block: failed partial is clipped by max_output",
      "[output truncated" in T.render_run_block(rec(status="failed", finished_at=1, answered=True, result="z" * 50, salvaged_from="non-conforming"), 10, 1))

# --- ledger + briefing -------------------------------------------------------------
L = T.Ledger(window=1.2)
d1 = L.enqueue("p", T.Notice("sub-0001", "done"), 10.0)
d2 = L.enqueue("p", T.Notice("sub-0002", "done"), 10.5)
check("ledger: window slides", d1 == 11.2 and d2 == 11.7)
check("ledger: not due before the deadline", L.due(11.5) == [])
check("ledger: due after", L.due(11.7) == ["p"])
L.enqueue("p", T.Notice("sub-0001", "done"), 11.0)
taken = L.take("p")
check("ledger: one batch, deduped", [n.run_id for n in taken] == ["sub-0001", "sub-0002"])
L.enqueue("p", T.Notice("sub-0001", "done"), 20.0)
check("ledger: taking does not mark briefed (only delivery of a terminal outcome does)", [n.run_id for n in L.pending["p"]] == ["sub-0001"])
L.take("p"); L.mark_briefed(["sub-0001"]); L.enqueue("p", T.Notice("sub-0001", "done"), 21.0)
check("ledger: a delivered terminal outcome is not re-briefed", L.pending.get("p") in (None, []))

runs = {
    "sub-0001": rec(run_id="sub-0001", status="done", finished_at=150, answered=True, result="<result>A</result>"),
    "sub-0002": rec(run_id="sub-0002", agent="researcher", status="done", finished_at=160, answered=True, result="<result>B</result>", child_chat_id="c2"),
    "sub-0003": rec(run_id="sub-0003", status="running", child_chat_id="c3"),
}
text, mentioned, held = T.compose_briefing([T.Notice("sub-0001", "done"), T.Notice("sub-0002", "done")], runs, 30000, 200)
check("briefing: both runs in one message", text and "sub-0001" in text and "sub-0002" in text and "A" in text and "B" in text)
check("briefing: still-running tail", "Still running: sub-0003" in text and "do not poll" in text)
check("briefing: mentioned ids", mentioned == ["sub-0001", "sub-0002"] and held == [])

# Health-check deferral and release
runs = {
    "sub-00aa": rec(run_id="sub-00aa", status="done", finished_at=150, answered=False, health_check_run="sub-00bb"),
    "sub-00bb": rec(run_id="sub-00bb", agent="healthcheck", status="running", health_check_of="sub-00aa", child_chat_id="hc"),
}
text, mentioned, held = T.compose_briefing([T.Notice("sub-00aa", "done")], runs, 30000, 200)
check("health: target held while its check runs", text is None and [n.run_id for n in held] == ["sub-00aa"])
runs["sub-00bb"].status = "done"; runs["sub-00bb"].answered = True; runs["sub-00bb"].result = "<result>diagnosis</result>"
text, mentioned, held = T.compose_briefing([T.Notice("sub-00bb", "done"), T.Notice("sub-00aa", "done")], runs, 30000, 200)
check("health: check and target released together", text and "diagnosis" in text and "sub-00aa" in text and held == [], text)
check("health: target briefed once", text.count("### sub-00aa") == 1, text)
runs["sub-00bb"].status = "cancelled"
text, _, _ = T.compose_briefing([T.Notice("sub-00bb", "done")], runs, 30000, 200)
check("health: a cancelled check still releases the target", text and "### sub-00aa" in text)

r = rec(status="running", reports=[{"at": 1, "message": "Need the DB name"}])
text, mentioned, _ = T.compose_briefing([T.Notice("sub-0001", "report", 0)], {"sub-0001": r}, 30000, 2)
check("report: rendered with a message hint", "Need the DB name" in text and 'action="message"' in text)

task = T.build_healthcheck_task(rec(task="Find ```x```"), "ended without an answer", "[user] hi")
check("healthcheck task: four sections + <result>", all(f"{i}." in task for i in range(1, 5)) and "<result>" in task)
check("healthcheck task: original task quoted", "Find ```x```" in task and "[user] hi" in task)
ex = T.transcript_excerpt([{"role": "user", "content": "u" * 100}, {"role": "assistant", "content": "a" * 100}], limit=50)
check("excerpt: bounded from the end", ex.startswith("…") and len(ex) <= 51 and ex.endswith("a" * 10))

p = T.child_prompt("Do X", "ctx", agent("reviewer", ["worker"]), ["worker"], [])
check("child prompt: task, context, caller, result contract", all(s in p for s in ("Do X", "## Context", "`worker`", "<result>")))
p = T.child_prompt("Do X", "", agent("worker"), [], ["reviewer"])
check("child prompt: delegation targets listed", "delegate with `subagent` to: reviewer" in p and "## Context" not in p)

# --- viewer ----------------------------------------------------------------------
evil = rec(task="</script><script>alert(1)</script>", agent="<b>x</b>", status="done", finished_at=2,
           answered=True, result="<result><img src=x onerror=alert(1)></result>", child_chat_id="abc")
page = T.render_viewer_html([evil], "parent-1", 3)
data = re.search(r"<script type='application/json' id='sa-data'>(.*?)</script>", page, re.S).group(1)
check("viewer: JSON block cannot close its script tag", "</script>" not in data and "<" not in data)
check("viewer: JSON parses back to the raw text", json.loads(data)["runs"][0]["task"] == evil.task)
check("viewer: static rows escaped", "<b>x</b>" not in page.split("<script")[0] and "&lt;b&gt;x&lt;/b&gt;" in page)
check("viewer: open-session link opens a new tab (sandbox blocks _top)", 'href="/c/abc" target="_blank"' in page and 'openInApp' in page)
check("viewer: only same-origin API paths", all(u.startswith("/api/v1/") for u in re.findall(r"fetch\('([^']+)", page)))
check("viewer: posts its height", "iframe:height" in page)

# --- parent index entries (what the parent's JSON blob grows by per run) --------
r = rec(reports=[{"at": 1, "system": True, "message": "[health-check request] noise"},
                 {"at": 2, "message": "Found the leak in tool.py"}],
        result="<result>" + "x" * 5000 + "</result>")
entry = T.RunRegistry.entry(r)
check("index entry: carries chat, status, agent and times",
      entry["chat"] == "c" and entry["status"] == "running" and entry["agent"] == "worker"
      and entry["started_at"] == 100.0, entry)
check("index entry: the note is the last real report, never the answer",
      entry["note"] == "Found the leak in tool.py" and "xxxx" not in json.dumps(entry), entry)
check("index entry: bounded to one clipped line",
      len(T.RunRegistry.note(rec(error="boom " * 200))) <= T.RunRegistry.NOTE_CHARS)
check("index entry: a failed run's note is its error",
      T.RunRegistry.note(rec(status="failed", finished_at=2, error="model 429")) == "model 429")
check("index: the bound is small enough for one parent (200 x ~200 bytes, not 51 x answers)",
      T.RunRegistry.INDEX_MAX == 200 and T.RunRegistry.NOTE_CHARS == 160)

# --- panel polling contract ------------------------------------------------------
js = T._VIEWER_JS
check("viewer: the panel is ONE request per tick for the parent chat",
      js.count("/api/v1/") == 1 and "messages" not in js and "Chats/" not in js, js.count("/api/v1/"))
check("viewer: status is read from the parent's meta.subagent_runs, links from its chat ids",
      "subagent_runs" in js and "entryChat" in js and "'/c/'" in js)
check("viewer: at most one request in flight, nothing while the tab is hidden",
      "if(busy) return true" in js and "document.hidden" in js and "visibilitychange" in js)
check("viewer: the interval is clamped to 3 s and errors back off to 60 s",
      "Math.max(3, data.refresh" in js and "gap = Math.min(60000" in js)
check("viewer: the default panel interval costs a third of the polls it used to",
      T.Limits().panel_refresh_seconds == 8 and T.Tools.Valves().panel_refresh_seconds == 8)
check("meta reads: the batched chat_metas chunk is one IN list, not per-chat queries",
      T.META_CHUNK_SIZE == 500)

# --- wave-1 done-when (permanent gate; concept-level, AST) -------------------
# Ported from /tmp/wave1-done-when.sh (clauses 1-2). The first version of this
# gate grepped the literal 'subagent_runs' inside class Runtime and went silently
# green the moment the key moved to RunRegistry.INDEX_KEY — a gate a rename can
# satisfy measures spelling, not the rule. So every read below goes through the
# AST over the real ClassDef, and every extraction is guarded: an implausibly
# small span FAILS, it never reports a count.
# Clause 1: Runtime reads the PARENT INDEX (subagent_runs) by no spelling.
#   Inside the Runtime span: an ast.Attribute read of INDEX_KEY is a violation,
#   and any ast.Constant string containing 'subagent_run' is a violation (that
#   catches both key spellings, in code and in docstrings). An ast.Attribute read
#   of RECORD_KEY is reported as informational detail, not a failure: Runtime's
#   record readers (lineage_of, startup_sweep) are required to read the child
#   record through the constant — that is the plan's intended end state.
#   DISCLOSED BLIND SPOTS: an alias assigned OUTSIDE Runtime (`_K =
#   RunRegistry.INDEX_KEY`) and read from inside is not caught — spelling can
#   never be fully closed (aliases assigned inside Runtime are caught, because
#   the assignment's value is itself an attribute read); and a `#` comment
#   naming the key is likewise invisible — comments are not AST nodes. The
#   check's detail (span size, violations, the informational RECORD_KEY reads)
#   is printed only when a check fails, per this file's check() convention.
# Clause 2: the enumerated adoption manifest is gone: zero '_ADOPTED_STATE'
#   occurrences and zero 'hasattr(old' adoption sites (the guarded loop is what
#   silently skipped a 17th table).
# Clause 3 (a finished-then-pruned run still projects as done) is a PROXY here —
#   its real bar is the behavioural canary in test_tool_runtime.py
#   (scenario_index_status_and_pruning, 'index: a briefed, pruned run keeps its
#   terminal entry') plus the node-gated fold agreement, so it is not measured
#   in this file.
tool_src = (ROOT / "tool.py").read_text()
tool_tree = ast.parse(tool_src)
rt_cls = next((n for n in tool_tree.body if isinstance(n, ast.ClassDef) and n.name == "Runtime"), None)
rt_span = rt_cls.end_lineno - rt_cls.lineno if rt_cls else 0
check("done-when 1: Runtime span extracted from the real ClassDef (>= 100 lines, else the count is meaningless)",
      rt_cls is not None and rt_span >= 100,
      f"span={rt_span} lines" if rt_cls else "no class Runtime found")
if rt_cls is not None and rt_span >= 100:
    bad, info = [], []
    for n in ast.walk(rt_cls):
        if isinstance(n, ast.Attribute) and n.attr == "INDEX_KEY":
            bad.append((n.lineno, "reads the parent index: " + n.attr))
        elif isinstance(n, ast.Attribute) and n.attr == "RECORD_KEY":
            info.append((n.lineno, "reads the record key through the constant (plan-intended)"))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and "subagent_run" in n.value:
            bad.append((n.lineno, "names a persisted key in a string literal: " + n.value))
    detail = f"{len(bad)} violation(s)" + ("; " + "; ".join(f":{ln} {what}" for ln, what in bad[:5]) if bad else "")
    if info:
        detail += "; " + str(len(info)) + " RECORD_KEY read(s) informational: " + ", ".join(f":{ln}" for ln, _ in info)
    check("done-when 1: Runtime reads the parent index by no spelling (zero INDEX_KEY reads, zero 'subagent_run' strings)",
          not bad, detail)
check("done-when 2: _ADOPTED_STATE removed", tool_src.count("_ADOPTED_STATE") == 0,
      f"{tool_src.count('_ADOPTED_STATE')} occurrence(s)")
check("done-when 2: no hasattr-guarded adoption site", tool_src.count("hasattr(old") == 0,
      f"{tool_src.count('hasattr(old')} site(s) — a 17th table would still be silently skipped")

# Clause 4 (wave 2): the turn ids (um/am) are held by ChildSession, not threaded
# through Runtime. The walk counts every ast.arg and ast.Name spelled um/am inside
# the Runtime ClassDef, so a reintroduction shows in the count, not just pass/fail.
# DISCLOSED BLIND SPOT: a rename of the ids (um -> other name) satisfies this gate — it is spelling-level.
um_am_sites = ([n.lineno for n in ast.walk(rt_cls)
                if isinstance(n, (ast.arg, ast.Name))
                and ((n.arg if isinstance(n, ast.arg) else n.id) in ("um", "am"))] if rt_cls else [])
check("wave-2 done-when: Runtime threads no message ids",
      not um_am_sites, f"{len(um_am_sites)} site(s): " + ", ".join(f":{ln}" for ln in um_am_sites[:10]))

# Clause 5 (wave 2): Runtime no longer hand-edits the registry's launching set —
# begin_launch / end_launch / is_launching / forget are the verbs. A self.launching
# read or write inside Runtime is a violation; the read-only property body
# (self.registry.launching) is excluded: its .value is an Attribute, not self.
# DISCLOSED BLIND SPOT: self.launching -> self.registry.launching.<verb> satisfies this gate — only hand-edits of self.launching are caught.
launch_sites = [n.lineno for n in ast.walk(rt_cls)
                if isinstance(n, ast.Attribute) and n.attr == "launching"
                and isinstance(n.value, ast.Name) and n.value.id == "self"]
check("wave-2 done-when: Runtime hand-edits no launching",
      not launch_sites, f"{len(launch_sites)} site(s): " + ", ".join(f":{ln}" for ln in launch_sites[:10]))

# Clause 6 (wave 2): the six briefing/wake tables are Delivery's, not Runtime's.
# A self.<table> read or write inside Runtime is a violation; the read-only
# property bodies (self.delivery.<table>) are excluded: their .value is an
# Attribute, not self. DISCLOSED BLIND SPOT: carrying a table on Runtime under
# an alias (self._ledger) satisfies this gate — it is spelling-level.
delivery_table_sites = [n.lineno for n in ast.walk(rt_cls)
                        if isinstance(n, ast.Attribute) and n.attr in
                        ("ledger", "flush_tasks", "wake_tasks", "wake_again", "wake_failures", "pending_wakes")
                        and isinstance(n.value, ast.Name) and n.value.id == "self"]
check("wave-2 done-when: Runtime touches no delivery table",
      not delivery_table_sites, f"{len(delivery_table_sites)} site(s): " + ", ".join(f":{ln}" for ln in delivery_table_sites[:10]))

# Clause 7 (wave 2, call-site companion to clause 4): Runtime makes no
# turn-verb calls at all — the fx calls create_child_chat / append_turn /
# run_turn / retarget_turn are ChildSession's, not Runtime's. Clause 4 is
# spelling-level (renaming the ids satisfies it); this gate counts call sites,
# so re-threading a turn call through Runtime under any id name shows here —
# for a call written literally inside the class.
# DISCLOSED BLIND SPOTS: a verb rename satisfies this gate exactly as an id
# rename satisfies clause 4; passing a bound verb as a value (fx.run_turn
# without invoking it, or getattr(fx, "run_turn")) satisfies it; and a
# module-level helper that calls the verb is outside the Runtime span.
TURN_VERBS = ("create_child_chat", "append_turn", "run_turn", "retarget_turn")
turn_verb_calls = ([n.lineno for n in ast.walk(rt_cls)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr in TURN_VERBS] if rt_cls else [])
check("wave-2 done-when: Runtime makes no turn-verb calls (the fx turn verbs are ChildSession's)",
      not turn_verb_calls, f"{len(turn_verb_calls)} site(s): " + ", ".join(f":{ln}" for ln in turn_verb_calls[:10]))

# --- delivery: the post_parent_briefing rules as pure classmethods ------------
if hasattr(T, "Delivery") and hasattr(T.Delivery, "briefing_meta"):
    check("delivery: briefing_meta single run + idle parent is the exact meta dict",
          T.Delivery.briefing_meta(["sub-0001"], ["child-1"], False) ==
          {"internal": True, "type": "subagent", "source": T.TOOL_ID,
           "delegation_id": "sub-0001", "subagent_chat_id": "child-1"},
          T.Delivery.briefing_meta(["sub-0001"], ["child-1"], False))
    check("delivery: briefing_meta several runs + busy parent adds 'status': 'pending'",
          T.Delivery.briefing_meta(["sub-0005", "sub-0006"], ["child-5", "child-6"], True) ==
          {"internal": True, "type": "subagent", "source": T.TOOL_ID,
           "delegation_ids": ["sub-0005", "sub-0006"], "subagent_chat_ids": ["child-5", "child-6"],
           "status": "pending"},
          T.Delivery.briefing_meta(["sub-0005", "sub-0006"], ["child-5", "child-6"], True))
    check("delivery: briefing_meta has no 'status' key when the parent is not busy",
          "status" not in T.Delivery.briefing_meta(["sub-0001"], ["child-1"], False)
          and "status" not in T.Delivery.briefing_meta(["sub-0005", "sub-0006"], ["child-5", "child-6"], False))

    if hasattr(T.Delivery, "attach_point"):
        _q0 = {"id": "q0", "role": "user", "content": "hi"}
        _a0 = {"id": "a0", "role": "assistant", "content": "ok", "done": True, "model": "base"}
        _q1 = {"id": "q1", "role": "user", "content": "more"}
        _a1 = {"id": "a1", "role": "assistant", "content": "", "done": False, "model": "base"}
        _branch = [_q0, _a0, _q1, _a1]
        check("delivery: attach_point parents on the latest done assistant on the branch",
              T.Delivery.attach_point({}, "a1", _branch, "explicit-model", ["default-model"]) == ("a0", "explicit-model"),
              T.Delivery.attach_point({}, "a1", _branch, "explicit-model", ["default-model"]))
        check("delivery: attach_point with no explicit model uses the done assistant's model",
              T.Delivery.attach_point({}, "a1", _branch, "", ["default-model"]) == ("a0", "base"),
              T.Delivery.attach_point({}, "a1", _branch, "", ["default-model"]))
        check("delivery: attach_point with no done assistant on the branch uses the leaf and the chat's first model",
              T.Delivery.attach_point({}, "a1", [_q0, _a1], "", ["default-model"]) == ("a1", "default-model"),
              T.Delivery.attach_point({}, "a1", [_q0, _a1], "", ["default-model"]))
        check("delivery: attach_point with no done assistant and no models falls back to the empty string",
              T.Delivery.attach_point({}, "a1", [_q0], "", None) == ("a1", ""),
              T.Delivery.attach_point({}, "a1", [_q0], "", None))
    else:
        check("delivery: T.Delivery.attach_point exists", False, "no attach_point classmethod")
else:
    check("delivery: T.Delivery.briefing_meta exists", False, "no Delivery.briefing_meta in tool.py")
print()
print(f"{len(PASSED)}/{len(PASSED) + len(FAILED)} checks passed")
sys.exit(1 if FAILED else 0)
