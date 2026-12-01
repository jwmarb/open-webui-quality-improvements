"""
title: Subagents
author: open-webui-subagents
version: 1.0.0
required_open_webui_version: 0.12.3
description: Herdr-style subagents for Open WebUI. `subagent` delegates a self-contained task to a specialised agent (a workspace model marked as a subagent) that runs in the background in its own chat; the caller gets a run id at once and is woken with a briefing when the run reports or finishes. `subagent_tasks` inspects and steers runs (status, result, list, message, interrupt, cancel, view). Replaces the built-in delegate_task.
"""

# Layout of this file (Open WebUI tools are one file):
#   1. constants + pure logic (no open_webui import; unit-tested in tests/test_tool_logic.py)
#   2. viewer HTML
#   3. Effects: the only code that touches Open WebUI internals (fakes in tests/test_tool_runtime.py)
#   4. Runtime: lifecycle, ledger, health checks, liveness tick (module-level, one per server process)
#   5. Tools: the surface the model calls
#
# Every Open WebUI internal used here was measured on 0.12.3 — see docs/PROGRESS.md before upgrading.

from __future__ import annotations

import asyncio
import copy
import html
import json
import re
import secrets
import sys
import time
import types
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, Optional

import logging

from pydantic import BaseModel, Field

log = logging.getLogger("open_webui_subagents")

# ---------------------------------------------------------------------------
# 1. Constants and pure logic
# ---------------------------------------------------------------------------

TOOL_ID = "subagents"
AGENT_PREFIX = "subagent-"
HEALTHCHECK_AGENT = "healthcheck"
RUN_ID_RE = re.compile(r"^sub-[0-9a-f]{4}$")
SHARED_MODULE = "owui_subagents_shared"

NOTICE_COALESCE_SECONDS = 1.2
BRIEFING_HEADER = "[SUBAGENT BRIEFING]"
SUBSTANTIAL_ANSWER_CHARS = 400
MAX_CONTINUATIONS = 3
MAX_ANSWER_NUDGES = 1
MAX_WAKE_ATTEMPTS = 3
WAKE_HANDOFF_SECONDS = 5
HEALTHCHECK_EXCERPT_CHARS = 12_000
REVIVAL_WINDOW_SECONDS = 6 * 60

# --- read/write budgets (see README "Performance notes") ---------------------
# Chats.get_chat_by_id loads the whole `chat` JSON and Pydantic-validates it: 429 ms
# of synchronous CPU on the single event loop for a 7 MB child chat, versus 13.9 ms
# for the same 51 runs read as meta only. Every read below therefore names its columns.
AGENT_CACHE_TTL_SECONDS = 30.0   # agent definitions are re-read at most this often
META_CHUNK_SIZE = 500            # Chat.id.in_(chunk) per statement
HEALTHCHECK_TRANSCRIPT_LIMIT = 40    # side-table messages for a health-check brief
WAKE_ROUNDS = 3                  # follow-up wakes after one that was busy (see Delivery.wake)


TERMINAL = ("done", "failed", "cancelled")
LEGAL_TRANSITIONS = {
    "running": {"done", "failed", "cancelled"},
    "failed": {"done"},  # bounded late completion only — see RunRegistry.transition
    "done": set(),
    "cancelled": set(),
}


def short_name(model_id: str) -> str:
    return model_id[len(AGENT_PREFIX):] if model_id.startswith(AGENT_PREFIX) else model_id


def make_run_id(taken: set[str], rand: Callable[[], str] = lambda: secrets.token_hex(2)) -> str:
    for _ in range(4096):
        rid = f"sub-{rand()}"
        if rid not in taken:
            return rid
    raise RuntimeError("run id space exhausted")


@dataclass
class AgentDefinition:
    model_id: str
    name: str
    description: str = ""
    system_prompt: str = ""
    callable_by: list[str] = field(default_factory=list)
    fallback_models: list[str] = field(default_factory=list)
    tool_ids: list[str] = field(default_factory=list)
    skill_ids: list[str] = field(default_factory=list)
    filter_ids: list[str] = field(default_factory=list)
    base_model_id: str = ""
    builtin_tools: dict = field(default_factory=dict)
    function_calling: str = ""


# Builtin categories Open WebUI only exposes when the request also turns the matching feature on
# (utils/tools.py checks `features.get(...)`). code_interpreter is added only for the jupyter engine:
# like the built-in delegate (utils/subagents.py), a background run cannot drive the browser pyodide engine.
FEATURE_GATED_BUILTINS = ("web_search", "image_generation", "memory")


def agent_features(agent: "AgentDefinition", code_interpreter_engine: str = "") -> dict:
    """Features to request for a child turn so the agent's enabled builtin tools are actually offered.

    A category missing from meta.builtinTools counts as enabled, as in Open WebUI. In legacy function
    calling these features would instead run per-turn handlers (a forced search / image every turn), so none
    are requested there.
    """
    if agent.function_calling == "legacy":
        return {}
    bt = agent.builtin_tools or {}
    on = lambda k: bt.get(k, True) is not False
    feats = {k: True for k in FEATURE_GATED_BUILTINS if on(k)}
    if code_interpreter_engine == "jupyter" and on("code_interpreter"):
        feats["code_interpreter"] = True
    return feats


def _bool_map(value) -> dict:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}


def _str_list(value) -> list[str]:
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v).strip() for v in value if isinstance(v, (str, int)) and str(v).strip()]


def parse_agent_definition(model: dict) -> Optional[AgentDefinition]:
    """A workspace model is an agent iff meta.subagent.enabled is True. Malformed -> None, never raises."""
    try:
        if not isinstance(model, dict):
            return None
        meta = model.get("meta") or {}
        marker = meta.get("subagent") if isinstance(meta, dict) else None
        if not isinstance(marker, dict) or marker.get("enabled") is not True:
            return None
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            return None
        params = model.get("params") or {}
        return AgentDefinition(
            model_id=model_id,
            name=short_name(model_id),
            description=str(meta.get("description") or ""),
            system_prompt=str(params.get("system") or "") if isinstance(params, dict) else "",
            callable_by=[c.lower() for c in _str_list(marker.get("callable_by"))],
            fallback_models=_str_list(marker.get("fallback_models")),
            tool_ids=_str_list(meta.get("toolIds")),
            skill_ids=_str_list(meta.get("skillIds")),
            filter_ids=_str_list(meta.get("filterIds")),
            base_model_id=str(model.get("base_model_id") or ""),
            builtin_tools=_bool_map(meta.get("builtinTools")),
            function_calling=str(params.get("function_calling") or "") if isinstance(params, dict) else "",
        )
    except Exception:
        return None


def find_agent(agents: list[AgentDefinition], requested: str) -> Optional[AgentDefinition]:
    req = (requested or "").strip()
    for a in agents:
        if req in (a.model_id, a.name):
            return a
    low = req.lower()
    return next((a for a in agents if low in (a.model_id.lower(), a.name.lower())), None)


def lineage_rejection(lineage: list[str], callee: AgentDefinition, *, system: bool = False) -> Optional[str]:
    """pi's two rules, cycle first. Empty lineage = the human's orchestrator; it may spawn anything."""
    if callee.name in lineage:
        chain = " → ".join([*lineage, callee.name])
        return f'"{callee.name}" is already in this delegation chain ({chain}); an agent may not delegate to itself or an ancestor.'
    if system or not lineage:
        return None
    caller = lineage[-1]
    allowed = callee.callable_by
    if "any" in allowed or caller.lower() in allowed:
        return None
    who = ", ".join(allowed) if allowed else "the orchestrator only"
    return f'"{callee.name}" may be called by {who}, not by "{caller}".'


def spawnable_agents(agents: list[AgentDefinition], lineage: list[str]) -> list[AgentDefinition]:
    return [a for a in agents if a.name != HEALTHCHECK_AGENT and lineage_rejection(lineage, a) is None]


def fallback_chain(agent: AgentDefinition, requested_model: str = "") -> list[str]:
    """Explicit model -> singleton. Otherwise the preset itself, then its fallbacks (deduped, first wins)."""
    requested = (requested_model or "").strip()
    if requested:
        return [requested]
    chain: list[str] = []
    for ref in [agent.model_id, *agent.fallback_models]:
        if ref and ref.lower() not in {c.lower() for c in chain}:
            chain.append(ref)
    return chain


# --- answers ---------------------------------------------------------------

_RESULT_OPEN = "<result>"
_RESULT_CLOSE = "</result>"


def requires_result_block(system_prompt: str | None) -> bool:
    return bool(system_prompt) and _RESULT_OPEN in system_prompt


def has_result_block(text: str) -> bool:
    i = text.find(_RESULT_OPEN)
    return i >= 0 and text.find(_RESULT_CLOSE, i + len(_RESULT_OPEN)) >= 0


def has_unclosed_result(text: str) -> bool:
    i = text.rfind(_RESULT_OPEN)
    return i >= 0 and text.find(_RESULT_CLOSE, i) < 0


def visible_text_of(message: dict | None) -> str:
    """Visible assistant text only. Reasoning never counts: it does not reach the caller."""
    if not isinstance(message, dict):
        return ""
    output = message.get("output")
    if isinstance(output, list) and output:
        parts = []
        for item in output:
            if isinstance(item, dict) and item.get("type") == "message":
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text") and part.get("text"):
                        parts.append(str(part["text"]))
        if parts:
            return "\n".join(parts)
    content = message.get("content")
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
    text = str(content or "")
    # Open WebUI renders reasoning into content as <details type="reasoning"> blocks.
    return re.sub(r'<details type="reasoning".*?</details>', "", text, flags=re.S).strip()


def qualifies_as_answer(text: str, system_prompt: str | None) -> bool:
    if not text.strip():
        return False
    return has_result_block(text) if requires_result_block(system_prompt) else True


def qualifies_as_salvage(text: str, system_prompt: str | None) -> bool:
    return qualifies_as_answer(text, system_prompt) or len(text.strip()) >= SUBSTANTIAL_ANSWER_CHARS


def extract_result_text(text: str) -> str:
    i = text.find(_RESULT_OPEN)
    j = text.find(_RESULT_CLOSE, i + len(_RESULT_OPEN)) if i >= 0 else -1
    return text[i + len(_RESULT_OPEN):j].strip() if i >= 0 and j >= 0 else text.strip()


@dataclass
class RunResult:
    answered: bool
    text: str
    salvaged_from: Optional[str] = None  # None | truncated-answer | earlier-message | done-arguments | non-conforming


def extract_run_result(assistant_texts: list[str], report_texts: list[str], system_prompt: str | None,
                       last_was_truncated: bool = False) -> RunResult:
    """pi's four-step ladder, newest first: strict answer -> report args -> substantial text -> any text.

    `assistant_texts` are the visible texts of the child's assistant messages, oldest first.
    `report_texts` are subagent_report payloads (pi's done-call arguments analogue).
    """
    texts = [t for t in assistant_texts if t and t.strip()]
    if texts and qualifies_as_answer(texts[-1], system_prompt):
        return RunResult(True, texts[-1])
    # Strict answer in an earlier message (the last one is filler).
    for t in reversed(texts[:-1]):
        if qualifies_as_answer(t, system_prompt):
            return RunResult(True, t, "earlier-message")
    for r in reversed([r for r in report_texts if r and r.strip()]):
        if qualifies_as_salvage(r, system_prompt):
            return RunResult(True, r, "done-arguments")
    for i, t in enumerate(reversed(texts)):
        if len(t.strip()) >= SUBSTANTIAL_ANSWER_CHARS:
            label = "truncated-answer" if (i == 0 and (last_was_truncated or has_unclosed_result(t))) else "earlier-message"
            return RunResult(True, t, label)
    if texts:
        return RunResult(True, texts[-1], "non-conforming")
    return RunResult(False, "")


# --- turn policy -----------------------------------------------------------

def nudge_message(requires_result: bool) -> str:
    return "\n".join([
        "You stopped without leaving an answer the orchestrator can read.",
        "",
        "Write your complete write-up now as a normal assistant message, inside a single `<result>…</result>` element."
        if requires_result else "Write your complete answer now as a normal assistant message.",
        "Reasoning is not visible to the orchestrator, so an answer composed there does not count.",
    ])


def continuation_message(requires_result: bool) -> str:
    return "\n".join([
        "Your previous response was truncated before completion: the model reached its output token limit mid-message.",
        "",
        "Continue and finish the report. Your visible answer must contain one complete `<result>…</result>` element "
        "in a single message — if the previous one was cut off, re-emit the whole report inside it."
        if requires_result else
        "Continue from exactly where you stopped, without repeating what you have already written.",
    ])


def next_turn(*, text: str, finish_reason: Optional[str], error: Optional[str], system_prompt: str,
              inbox: list[str], continuations: int, nudges: int) -> tuple[str, Optional[str]]:
    """Decide what follows a completed child turn. Returns (kind, prompt).

    kind: "inbox" | "continue" | "nudge" | "finish" | "error"
    """
    if error:
        return "error", None
    if inbox:
        return "inbox", "\n\n".join(m if m.startswith(BRIEFING_HEADER) else f"Message from the agent that delegated to you:\n{m}"
                                     for m in inbox)
    req = requires_result_block(system_prompt)
    answered = qualifies_as_answer(text, system_prompt)
    truncated = finish_reason == "length" or (req and has_unclosed_result(text))
    if truncated and not answered and continuations < MAX_CONTINUATIONS:
        return "continue", continuation_message(req)
    if not answered and nudges < MAX_ANSWER_NUDGES:
        return "nudge", nudge_message(req)
    return "finish", None


# --- run record --------------------------------------------------------------

@dataclass
class RunRecord:
    run_id: str
    agent: str  # short name
    model_id: str
    task: str
    owner_user_id: str
    parent_chat_id: str
    parent_message_id: Optional[str]
    child_chat_id: str
    lineage: list[str]
    status: str = "running"
    started_at: float = 0.0
    finished_at: Optional[float] = None
    last_activity_at: float = 0.0
    fallback_chain: list[str] = field(default_factory=list)
    model_index: int = 0
    turns: int = 0
    continuations: int = 0
    nudges: int = 0
    inbox: list[str] = field(default_factory=list)
    reports: list[dict] = field(default_factory=list)
    result: Optional[str] = None
    salvaged_from: Optional[str] = None
    answered: bool = False
    error: Optional[str] = None
    cause: Optional[str] = None
    health_check_of: Optional[str] = None
    health_check_run: Optional[str] = None
    stall_checked: bool = False
    context: str = ""
    terminal_id: Optional[str] = None  # inherited parent terminal; validated per-turn (see OpenWebUIEffects._terminal_usable)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> Optional["RunRecord"]:
        if not isinstance(data, dict):
            return None
        known = {f for f in cls.__dataclass_fields__}
        try:
            rec = cls(**{k: v for k, v in data.items() if k in known})
        except TypeError:
            return None
        if not RUN_ID_RE.match(str(rec.run_id)) or rec.status not in LEGAL_TRANSITIONS:
            return None
        if not isinstance(rec.health_check_of, (str, type(None))):
            rec.health_check_of = None
        if not isinstance(rec.terminal_id, (str, type(None))):
            rec.terminal_id = None
        return rec



@dataclass(frozen=True)
class DelegationRequest:
    """What a caller asks for: one self-contained task for one named agent.
    Frozen fields, so a half-built request cannot be swapped out between the
    refusal checks and the spawn (the snapshot dict it points at is shared,
    not copied)."""
    agent_name: str
    task: str
    context: str
    model: str
    parent_chat_id: str
    parent_message_id: Optional[str]
    snapshot: dict
    system_origin: Optional[str] = None


@dataclass(frozen=True)
class DelegationRefused:
    """Why Runtime did not start a delegation: a code plus its datum, not the
    sentence. Tools.refusal_text is the one place that turns the code into the
    sentence the model reads, so Runtime holds no refusal prose of its own.
    ``detail`` is the code's datum (the agent name, the running count, the
    launch exception — and for the lineage code, the rule sentence); ``names``
    is the roster the caller may use, where the sentence lists one."""
    reason: str   # empty-task | no-chat | temporary-chat | unknown-agent | healthcheck | lineage | capacity | launch-failed
    detail: str = ""
    names: tuple = ()


class RunRegistry:
    """What the system remembers about a run: its record table, its live task/lock
    tables, and the parent-side index in chat meta. The entry shape — the small status
    snapshot stored in meta.subagent_runs — is private to this class (see
    docs/CONTRACT.md:17).

    meta.subagent_runs on the parent chat used to be `run_id -> child_chat_id`. It is
    now `run_id -> small status snapshot` so the panel can read terminal states from the
    ONE parent chat it already fetches. Production chats still hold the string form, so
    every reader must accept both — hence these helpers rather than dict access.
    """

    INDEX_MAX = 200      # parent meta.subagent_runs entries kept
    NOTE_CHARS = 160     # one clipped status line per index entry (never the answer)
    RECORD_KEY = "subagent_run"   # child-chat meta: the persisted record's key
    INDEX_KEY = "subagent_runs"   # parent-chat meta: the status-snapshot index's key

    def __init__(self, rt: "Runtime") -> None:
        self._rt = rt
        self.runs: dict[str, RunRecord] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.effects: dict[str, Any] = {}       # run_id -> effects bound to a live request
        self.locks: dict[str, asyncio.Lock] = {}
        self.launching: set[str] = set()   # spawned, task not yet registered: never an orphan

    # --- entry shape (private) --------------------------------------------
    @classmethod
    def entry_chat_id(cls, entry) -> str:
        """Child chat id of a meta.subagent_runs entry, old string form or new dict form."""
        if isinstance(entry, str):
            return entry
        if isinstance(entry, dict):
            return str(entry.get("chat") or "")
        return ""

    @classmethod
    def entry_status(cls, entry) -> str:
        """Status recorded in an index entry; "" when unknown (the old string form)."""
        return str(entry.get("status") or "") if isinstance(entry, dict) else ""

    @classmethod
    def entry_note(cls, entry) -> str:
        return str(entry.get("note") or "") if isinstance(entry, dict) else ""

    @classmethod
    def entry_agent(cls, entry) -> str:
        return str(entry.get("agent") or "") if isinstance(entry, dict) else ""

    @classmethod
    def note(cls, rec: RunRecord) -> str:
        """One clipped line for the panel: the last non-system report, else the error.

        Deliberately NOT the run's result: the answer reaches the parent through the
        briefing, and copying it into the parent's JSON blob is what made a 51-run parent
        grow into another multi-MB document.
        """
        text = ""
        for report in reversed(rec.reports or []):
            candidate = "" if report.get("system") else str(report.get("message") or "").strip()
            if candidate:
                text = candidate
                break
        return " ".join((text or str(rec.error or "")).split())[:cls.NOTE_CHARS]

    @classmethod
    def entry(cls, rec: RunRecord) -> dict:
        return {"chat": rec.child_chat_id, "status": rec.status, "agent": rec.agent,
                "started_at": rec.started_at, "finished_at": rec.finished_at, "note": cls.note(rec)}

    @classmethod
    def prune(cls, index: dict, keep: Optional[int] = None) -> dict:
        """Bound the parent index to the newest `keep` entries. Insertion order is spawn
        order (updating an existing key keeps its position), so the tail is the newest."""
        if keep is None:
            keep = cls.INDEX_MAX
        if not isinstance(index, dict) or len(index) <= keep:
            return index
        return dict(list(index.items())[len(index) - keep:])

    @classmethod
    def child_meta(cls, rec: RunRecord) -> dict:
        """The child chat's meta — the record's only producer. A chat is a subagent's
        child when it is created with this (a *copy* of the meta is not the run — the
        lineage and the sweep re-check chat-id/owner); every reader looks the record
        up under RECORD_KEY.
        """
        return {"internal": True, "type": "subagent", "parent_chat_id": rec.parent_chat_id,
                "parent_message_id": rec.parent_message_id, "delegation_id": rec.run_id,
                "mode": "background", cls.RECORD_KEY: rec.to_json()}

    # --- the reader interface ---------------------------------------------
    def get(self, run_id: str) -> Optional[RunRecord]:
        return self.runs.get(run_id)

    async def for_parent(self, parent_chat_id: str, user_id: str, fx) -> list[RunRecord]:
        """Runs indexed by this parent chat. Rehydrates from child chats (after a restart).

        Reads the parent's meta and ONE batched meta read for all of its children:
        the per-child Chats.get_chat_by_id this replaces cost a full 7 MB blob read
        each, and a chat with 51 indexed runs paid 51 of them per panel, list or wake.
        """
        parent = await fx.chat_meta(parent_chat_id)
        if parent is None or parent[0] != user_id:
            return []
        idx = parent[1].get(self.INDEX_KEY) or {}
        idx = idx if isinstance(idx, dict) else {}
        missing = {run_id: self.entry_chat_id(entry) for run_id, entry in idx.items()
                   if run_id not in self.runs}
        child_metas = await fx.chat_metas([c for c in missing.values() if c])
        out = []
        for run_id, entry in idx.items():
            rec = self.runs.get(run_id)
            if rec is None:
                child_id = self.entry_chat_id(entry)
                owner, meta = child_metas.get(child_id, (None, {}))
                if not owner or owner != user_id:
                    continue
                rec = RunRecord.from_json(meta.get(self.RECORD_KEY) or {})
                if rec is None or rec.parent_chat_id != parent_chat_id:
                    continue
                self.runs[rec.run_id] = rec
            if rec.owner_user_id == user_id and rec.parent_chat_id == parent_chat_id:
                out.append(rec)
        return sorted(out, key=lambda r: r.started_at)

    @classmethod
    def projection(cls, runs: list[RunRecord], now: float, preview_chars: int = 600) -> list[dict]:
        """The row payload the panel consumes: one row per run, from the record table.
        Pure — it takes the runs and a clock and touches no instance state, so
        render_viewer_html (and the pure-logic suite) can call it with no host.
        """
        rows = []
        for rec in runs:
            last_report = rec.reports[-1]["message"] if rec.reports else ""
            rows.append({
                "run_id": rec.run_id, "agent": rec.agent, "status": rec.status, "child": rec.child_chat_id,
                "started_at": rec.started_at, "finished_at": rec.finished_at,
                "elapsed": fmt_duration((rec.finished_at or now) - rec.started_at),
                "report": clip(str(last_report), preview_chars),
                "preview": clip(extract_result_text(rec.result or ""), preview_chars) if rec.result else "",
                "salvaged": rec.salvaged_from or "", "task": clip(rec.task, 200),
            })
        return rows

    # --- the write path -----------------------------------------------------
    async def _save(self, rec: RunRecord, fx) -> None:
        """Persist the child record. Always swallows: the in-memory record still
        drives the run, so a persistence hiccup is logged, not fatal."""
        rec_json = rec.to_json()

        def mutate(meta: dict) -> None:
            meta[self.RECORD_KEY] = rec_json
        try:
            await fx.update_chat_meta(rec.child_chat_id, mutate)
        except Exception:
            log.exception("subagents: saving run %s failed (in-memory record still drives it)", rec.run_id)

    async def _index_write(self, rec: RunRecord, fx) -> None:
        """Refresh this run's entry in its parent's meta.subagent_runs.

        The entry is a small status snapshot, not just the child chat id, because the
        panel reads the parent chat and nothing else. It is re-written ONLY when the
        entry is absent or its recorded status differs from the record's status — never
        on a note change — so a mid-run report never adds a parent-blob write. It never
        carries the run's answer (that arrives in the briefing). Propagates: the caller
        decides whether a parent-meta failure is fatal (launch) or logged (terminal).
        """
        def mutate(meta: dict) -> None:
            idx = meta.get(self.INDEX_KEY) if isinstance(meta.get(self.INDEX_KEY), dict) else {}
            if self.entry_status(idx.get(rec.run_id)) != rec.status:
                idx[rec.run_id] = self.entry(rec)
            # The parent index entry is deliberately kept: the panel reads a run's terminal
            # status from it, and a poll that lands after the entry is gone keeps showing
            # "running" forever. Entries are small and prune() caps them on every write.
            meta[self.INDEX_KEY] = self.prune(idx)
        await fx.update_chat_meta(rec.parent_chat_id, mutate)

    async def register(self, rec: RunRecord, fx, *, propagate_parent: bool = False,
                       log_label: Optional[str] = None) -> None:
        """Remember this run: persist its child record, then refresh its parent entry.

        When ``rec.run_id`` is empty this call is the launch's RESERVATION and persists
        nothing: it reads the parent's stored index (an entry that cannot be rehydrated
        — a bare legacy string — still blocks its id, which is why this is not
        ``for_parent``), calls ``make_run_id`` over that and the live table, and enters
        the record into ``runs`` and ``launching`` with no await between allocation and
        entry. Nothing is written because the child chat does not exist yet; the launch
        calls ``register`` again once it does, which is when the parent entry appears —
        so a child-creation failure leaves no entry behind.

        The child write always swallows (the in-memory record still drives the run).
        The parent entry write is swallowed by default — a mid-run report must not
        fail on a parent-meta hiccup — and propagates only when ``propagate_parent``
        is set (the launch: the index write is the one that fails it). ``log_label``
        names the failure in the log (the terminal and cancellation paths); without it
        the failure is logged as a parent-index write that follows an attempted child
        write.
        """
        if not rec.run_id:
            try:
                found = await fx.chat_meta(rec.parent_chat_id)
                index = (found[1].get(self.INDEX_KEY) or {}) if found else {}
                indexed = set(index) if isinstance(index, dict) else set()
            except Exception:
                indexed = set()
            rec.run_id = make_run_id(set(self.runs) | indexed)
            self.runs[rec.run_id] = rec
            self.begin_launch(rec.run_id)
            return
        await self._save(rec, fx)
        try:
            await self._index_write(rec, fx)
        except Exception:
            if propagate_parent:
                raise
            if log_label is not None:
                log.exception("subagents: could not record %s of %s in its parent", log_label, rec.run_id)
            else:
                log.exception("subagents: could not record run %s in its parent index "
                              "(the child record write was attempted, not confirmed)", rec.run_id)

    @classmethod
    def transition_status(cls, rec: RunRecord, to: str, now: float, *, cause: Optional[str] = None) -> bool:
        """Pure status move: the only writer of status/finished_at. Returns False (and
        changes nothing) for illegal moves. A recent failed -> done is a bounded late
        completion; a stale one is refused (see REVIVAL_WINDOW_SECONDS)."""
        if to not in LEGAL_TRANSITIONS.get(rec.status, set()):
            return False
        if rec.status == "failed" and to == "done":
            if (rec.finished_at or rec.started_at) + REVIVAL_WINDOW_SECONDS < now:
                return False
            cause = cause or "late-completion"
        rec.status = to
        rec.finished_at = now
        if cause:
            rec.cause = cause
        return True

    async def transition(self, run_id: str, status: str, *, cause: Optional[str] = None,
                         fx=None, write_parent: bool = True,
                         log_label: str = "the terminal state") -> bool:
        """'This run is now status': one call that writes the status and both persistence
        halves. Returns False (and changes nothing) for illegal moves. On a legal move it
        persists the child record (always swallowed) and, when ``write_parent`` is set,
        the parent entry (caught and logged with ``log_label``). ``write_parent=False``
        skips the parent entry (the launch-failed path: a launch that failed before
        ``register`` never wrote one, and writing one there would announce a run that
        never started).
        It does NOT repair an entry a later failure left behind — spawn writes the entry
        before ``start_task``, so a launch that dies after that keeps a stale entry."""
        rec = self.runs.get(run_id)
        if rec is None:
            return False
        if not self.transition_status(rec, status, self._rt.clock(), cause=cause):
            return False
        fxe = fx if fx is not None else (self.effects.get(run_id) or next(iter(self.effects.values()), None))
        if fxe is None:
            return True
        if write_parent:
            await self.register(rec, fxe, log_label=log_label)
        else:
            await self._save(rec, fxe)
        return True

    def begin_launch(self, run_id: str) -> None:
        """Mark a run as in the launch window: spawned, task not yet registered —
        the tick and the orphan sweep must not fail it before its task exists."""
        self.launching.add(run_id)

    def end_launch(self, run_id: str) -> None:
        """Clear the launch mark (a no-op when the run is no longer marked)."""
        self.launching.discard(run_id)

    def is_launching(self, run_id: str) -> bool:
        """Whether the run is in the launch window (spawned, task not yet registered)."""
        return run_id in self.launching

    def forget(self, run_id: str) -> None:
        """Drop the process-local tables for a run: its task, its effects binding,
        and its lock entries (both the plain key and the run: key). The record
        stays in ``runs`` — the child chat's meta is authoritative, and the parent
        index entry is kept (see Runtime.prune's comment)."""
        self.tasks.pop(run_id, None)
        self.effects.pop(run_id, None)
        self.locks.pop(run_id, None)
        self.locks.pop(f"run:{run_id}", None)

    def adopt_tables(self, runs: dict, tasks: dict, effects: dict, locks: dict,
                     launching: set) -> None:
        """Bridge the five tables from a pre-registry runtime by reference, so a reload
        that installs this code onto an old Runtime keeps the in-flight runs: the old
        ``_drive`` coroutines keep writing into the same containers the new registry
        now reads through."""
        self.runs = runs
        self.tasks = tasks
        self.effects = effects
        self.locks = locks
        self.launching = launching

class ChildSession:
    """The turn pair of one child session: the user/assistant message ids the
    current turn is written into, and the effects calls a turn makes.
    Runtime no longer threads um/am through its methods — the session holds
    them, and it is the only caller (from Runtime) of fx.create_child_chat,
    fx.append_turn, fx.run_turn and fx.retarget_turn."""

    def __init__(self, rec: RunRecord, fx) -> None:
        self.rec = rec
        self.fx = fx
        self.user_message_id: Optional[str] = None
        self.assistant_id: Optional[str] = None

    async def open(self, prompt: str, model_id: str) -> list[dict]:
        """Create the child chat; seed the session's ids from the messages it holds."""
        self.user_message_id, self.assistant_id = await self.fx.create_child_chat(self.rec, prompt, model_id)
        return [{"role": "user", "content": prompt}]

    async def append(self, prompt: str, model_id: str) -> list[dict]:
        """Append a user + empty assistant turn after the current leaf; move the ids."""
        self.user_message_id, self.assistant_id, messages = await self.fx.append_turn(
            self.rec.child_chat_id, prompt, model_id)
        return messages

    async def run(self, model_id: str, messages: list[dict], tool_ids: list[str],
                  agent: AgentDefinition, limits: Limits, system: str) -> dict:
        """One model turn into the session's own pair — the exact arguments the
        turn loop used to build around its threaded um/am."""
        return await self.fx.run_turn(self.rec, model_id, self.user_message_id, self.assistant_id,
                                      messages, tool_ids, agent.skill_ids, agent.filter_ids,
                                      limits.max_iterations, system,
                                      features=agent_features(agent, await self.fx.code_interpreter_engine()),
                                      default_terminal=limits.default_terminal)

    async def retarget(self, model_id: str) -> None:
        """Reset the session's errored assistant message so the same turn can be retried."""
        await self.fx.retarget_turn(self.rec.child_chat_id, self.assistant_id, model_id)

    async def run_with_fallback(self, agent: AgentDefinition, messages: list[dict], tool_ids: list[str],
                                limits: Limits, clock: Callable[[], float]) -> dict:
        """One turn with the fallback dance: on a model error, retarget the SAME
        turn (the session's assistant message) to the next model in the record's
        chain, until one answers, the chain is exhausted, or the run stopped.
        Mutates rec.model_index and appends the fallback report, as the turn
        loop did."""
        rec = self.rec
        while True:
            model_id = rec.fallback_chain[rec.model_index]
            # The preset applies its own prompt; any other model (an override or a fallback) must be given it.
            system = agent.system_prompt if model_id != agent.model_id else ""
            outcome = await self.run(model_id, messages, tool_ids, agent, limits, system)
            if not outcome["error"] or rec.model_index + 1 >= len(rec.fallback_chain) or rec.status != "running":
                return outcome
            rec.model_index += 1
            rec.reports.append({"at": clock(), "message": f"[fallback] {model_id} failed ({outcome['error']}); retrying on {rec.fallback_chain[rec.model_index]}", "system": True})
            await self.retarget(rec.fallback_chain[rec.model_index])

    async def assistant_texts(self, limit: int) -> list[str]:
        """Visible assistant texts of the child, OLDEST first (see extract_run_result).

        The `chat_message` side table holds them without touching the chat blob; the
        full read stays as the fallback for chats the side table does not know.
        """
        try:
            texts = await self.fx.recent_assistant_texts(self.rec.child_chat_id, limit)
        except Exception:
            log.exception("subagents: side-table read for %s failed; reading the chat", self.rec.run_id)
            texts = []
        if texts:
            return texts
        return [visible_text_of(m) for m in await self.fx.child_messages(self.rec.child_chat_id)
                if m.get("role") == "assistant"]

    async def transcript_tail(self) -> list[dict]:
        """The end of the child transcript for a health-check brief, side table first."""
        try:
            rows = await self.fx.recent_transcript(self.rec.child_chat_id, HEALTHCHECK_TRANSCRIPT_LIMIT)
        except Exception:
            log.exception("subagents: side-table transcript read for %s failed; reading the chat",
                          self.rec.run_id)
            rows = []
        if rows:
            return rows
        return await self.fx.child_messages(self.rec.child_chat_id)

    @staticmethod
    def terminal_candidates(inherited: Optional[str], default: str) -> list[str]:
        """The terminal ids a turn may attach, in preference order (inherited first,
        then the configured default): values stripped, empties dropped, order kept.
        OpenWebUIEffects.run_turn iterates it and attaches the first usable id."""
        out = []
        for value in (inherited, default):
            candidate = (value or "").strip()
            if candidate:
                out.append(candidate)
        return out

# --- rendering --------------------------------------------------------------

def clip(text: str, limit: int) -> str:
    text = text or ""
    if limit > 0 and len(text) > limit:
        return text[:limit] + f"\n\n[output truncated: {len(text) - limit} more characters — read the full session]"
    return text


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def session_link(rec: RunRecord) -> str:
    return f"/c/{rec.child_chat_id}"


def render_run_block(rec: RunRecord, max_output: int, now: float) -> str:
    end = rec.finished_at or now
    head = f"### {rec.run_id} — {rec.agent} — {rec.status}"
    lines = [head, f"Duration: {fmt_duration(end - rec.started_at)} · Session: {session_link(rec)}"]
    if rec.cause:
        lines.append(f"Cause: {rec.cause}")
    if rec.status == "cancelled":
        lines.append("Cancelled; its session keeps whatever it produced.")
    if rec.error:
        lines.append(f"Error: {rec.error}")
    if rec.answered and rec.result:
        if rec.status == "failed":
            if rec.salvaged_from:
                lines.append(f"Partial output (the last text this failed run produced, salvaged from {rec.salvaged_from}):")
            else:
                lines.append("Partial output (the last text this failed run produced):")
        elif rec.salvaged_from:
            lines.append(f"[salvaged: {rec.salvaged_from} — not a clean answer; check the session if it matters]")
        lines.append("")
        lines.append(clip(extract_result_text(rec.result), max_output))
    elif rec.status in TERMINAL and rec.status != "cancelled":
        lines.append("(no final answer in the session)")
    return "\n".join(lines)


def render_report_block(rec: RunRecord, report: dict, max_output: int) -> str:
    return "\n".join([
        f"### {rec.run_id} — {rec.agent} — report (still running)",
        f"Session: {session_link(rec)}",
        "",
        clip(str(report.get("message") or ""), max_output),
        "",
        f'Reply with subagent_tasks(action="message", ids=["{rec.run_id}"], text=...) if it needs an answer.',
    ])


def render_briefing(blocks: list[str], still_running: list[RunRecord]) -> str:
    out = [BRIEFING_HEADER,
           "Subagents you delegated to have reported or finished. Their answers follow; act on them.", ""]
    out.append("\n\n".join(blocks))
    if still_running:
        out += ["", "Still running: " + ", ".join(f"{r.run_id} ({r.agent})" for r in still_running)
                + " — they will wake you the same way; do not poll."]
    return "\n".join(out)


def build_healthcheck_task(target: RunRecord, trigger: str, transcript_excerpt: str) -> str:
    trigger_text = (f"The run is stalled: {trigger}" if trigger.startswith("no activity") else
                    "The run ended, but its session carries no answer the orchestrator can read.")
    return "\n".join([
        f"You are diagnosing a delegated subagent run. The target run is {target.run_id} (agent: {target.agent}, status: {target.status}).",
        "",
        "The target's original task, verbatim:",
        "",
        "```",
        target.task,
        "```",
        "",
        f"Trigger: {trigger_text}",
        "",
        "The end of its session transcript (bounded excerpt; roles in brackets; reasoning omitted):",
        "",
        "```",
        transcript_excerpt,
        "```",
        "",
        "Report exactly these four sections, in a single <result> element:",
        "1. Target status — still working, stuck, idle, done, failed, or indeterminate.",
        "2. What happened — the sequence that led to this check, including the trigger and any relevant errors.",
        "3. Findings/work so far — conclusions and partial output recoverable from the session; \"none recovered\" if there are none.",
        "4. Recommendation — wait, interrupt with a corrective prompt, cancel, or spawn a fresh subagent carrying the recovered work.",
    ])


def transcript_excerpt(messages: list[dict], limit: int = HEALTHCHECK_EXCERPT_CHARS) -> str:
    chunks = []
    for m in messages:
        role = m.get("role", "?")
        text = visible_text_of(m) if role == "assistant" else str(m.get("content") or "")
        calls = [o.get("name") for o in (m.get("output") or []) if isinstance(o, dict) and o.get("type") == "function_call"]
        if calls:
            text += f"\n(tool calls: {', '.join(str(c) for c in calls)})"
        if m.get("error"):
            text += f"\n(error: {m['error']})"
        chunks.append(f"[{role}] {text.strip()}")
    joined = "\n\n".join(chunks)
    return joined if len(joined) <= limit else "…" + joined[-limit:]


def child_prompt(task: str, context: str, agent: AgentDefinition, lineage: list[str], can_delegate: list[str]) -> str:
    parts = [task.strip()]
    if context and context.strip():
        parts += ["", "## Context", context.strip()]
    parts += ["", "---",
              f"You are the `{agent.name}` subagent, delegated to by {'the orchestrator' if not lineage else '`' + lineage[-1] + '`'}. "
              "The task above is self-contained: you cannot see the conversation it came from.",
              "Your final assistant message is your answer — it is forwarded automatically when you stop. "
              "Use `subagent_report` only for an interim finding or a question that cannot wait; you keep running after it."]
    if requires_result_block(agent.system_prompt):
        parts.append("Put the final answer inside one `<result>…</result>` element; only that reaches the caller.")
    if can_delegate:
        parts.append(f"You may delegate with `subagent` to: {', '.join(can_delegate)}. After delegating, end your turn; you will be woken with the answer.")
    return "\n".join(parts)


# --- notice ledger (pure; time is passed in) --------------------------------

@dataclass
class Notice:
    run_id: str
    kind: str  # done | report
    report_index: int = -1


class Ledger:
    """Per-parent sliding-window coalescing. No timers, no I/O: the runtime asks it what to flush."""

    def __init__(self, window: float = NOTICE_COALESCE_SECONDS):
        self.window = window
        self.pending: dict[str, list[Notice]] = {}
        self.deadline: dict[str, float] = {}
        self.briefed_done: set[str] = set()

    def enqueue(self, parent_chat_id: str, notice: Notice, now: float) -> float:
        if notice.kind == "done" and notice.run_id in self.briefed_done:
            return self.deadline.get(parent_chat_id, now + self.window)
        queue = self.pending.setdefault(parent_chat_id, [])
        if not any(n.run_id == notice.run_id and n.kind == notice.kind and n.report_index == notice.report_index for n in queue):
            queue.append(notice)
        self.deadline[parent_chat_id] = now + self.window
        return self.deadline[parent_chat_id]

    def due(self, now: float) -> list[str]:
        return [p for p, d in self.deadline.items() if d <= now and self.pending.get(p)]

    def take(self, parent_chat_id: str) -> list[Notice]:
        self.deadline.pop(parent_chat_id, None)
        notices = self.pending.pop(parent_chat_id, [])
        return notices

    def mark_briefed(self, run_ids) -> None:
        """Called by the runtime with the ids whose *terminal* outcome was delivered."""
        self.briefed_done.update(run_ids)


def compose_briefing(notices: list[Notice], runs: dict[str, RunRecord], max_output: int, now: float) -> tuple[Optional[str], list[str], list[Notice]]:
    """Returns (briefing or None, run ids mentioned, notices to hold back).

    A target whose health check is still running is held back; a finished health check releases its
    target in the same briefing (pi's release invariant).
    """
    blocks, mentioned, held = [], [], []
    seen_done: set[str] = set()
    for n in notices:
        rec = runs.get(n.run_id)
        if rec is None:
            continue
        if n.kind == "report":
            if 0 <= n.report_index < len(rec.reports):
                blocks.append(render_report_block(rec, rec.reports[n.report_index], max_output))
                mentioned.append(rec.run_id)
            continue
        if rec.run_id in seen_done:
            continue
        hc = runs.get(rec.health_check_run) if rec.health_check_run else None
        if hc is not None and hc.status == "running":
            held.append(n)
            continue
        seen_done.add(rec.run_id)
        if rec.health_check_of:
            target = runs.get(rec.health_check_of)
            blocks.append(f"Health check {rec.run_id} on {rec.health_check_of}:\n" + render_run_block(rec, max_output, now))
            if target is not None and target.run_id not in seen_done and target.status in TERMINAL:
                seen_done.add(target.run_id)
                blocks.append(render_run_block(target, max_output, now))
                mentioned.append(target.run_id)
            elif target is not None and target.status == "running":
                blocks.append(f"(target {target.run_id} is still running; you will be briefed when it finishes)")
        else:
            blocks.append(render_run_block(rec, max_output, now))
        mentioned.append(rec.run_id)
    if not blocks:
        return None, [], held
    parent = next((runs[m].parent_chat_id for m in mentioned if m in runs), None)
    still = [r for r in runs.values() if r.status == "running" and r.parent_chat_id == parent and r.run_id not in mentioned]
    return render_briefing(blocks, still), mentioned, held


class Delivery:
    """Owns the six briefing/wake tables — the coalescing ledger, the flush
    tasks, and the wake bookkeeping — and the behaviour on top of them: the
    enqueue/flush pipeline and the wake. The Runtime exposes the tables as
    read views and touches none of them (see the read-only views section);
    a reload rebuilds the Delivery as this generation's class with the old
    tables carried in (see _runtime).

    Wake the parent once the briefing is durable. A failed wake retries the *wake* only — never a
    re-post (that duplicated briefings every tick) — and gives up after MAX_WAKE_ATTEMPTS; the pending
    message stays in the chat and Open WebUI drains it after the user's next turn.

    Exactly ONE wake task per parent chat. fx.wake_parent() contains Open WebUI's
    unbounded idle poll (utils/subagents.py:83 `while await has_active_tasks(...):
    await asyncio.sleep(0.25)`) followed by a whole parent turn, so neither the flush
    lock nor the tick may block on it — and the `wait_for(shield(...))` this replaces
    abandoned one such poller per briefing, forever. A briefing that lands while a
    wake is still in flight sets wake_again and is followed by one more round (bounded
    by WAKE_ROUNDS); the message itself is already durable, and the host re-checks for
    pending messages under its own lock, so a skipped round only delays it.
    """

    def __init__(self, rt: "Runtime") -> None:
        self._rt = rt
        self.ledger = Ledger()
        self.flush_tasks: dict[str, asyncio.Task] = {}
        self.wake_failures: dict[str, int] = {}
        self.pending_wakes: dict[str, tuple[str, float, Any]] = {}  # parent -> (owner, due, effects)
        self.wake_tasks: dict[str, asyncio.Task] = {}   # parent -> the ONE in-flight wake (see wake)
        self.wake_again: set[str] = set()               # parent -> a briefing landed during that wake

    def adopt_tables(self, ledger, flush_tasks, wake_tasks, wake_again, wake_failures, pending_wakes) -> None:
        """Bridge for a runtime built before the tables moved here: take the old
        containers by reference, exactly as the registry's adopt_tables does."""
        self.ledger = ledger
        self.flush_tasks = flush_tasks
        self.wake_tasks = wake_tasks
        self.wake_again = wake_again
        self.wake_failures = wake_failures
        self.pending_wakes = pending_wakes

    # --- notices and wake --------------------------------------------------

    def enqueue(self, rec: RunRecord, kind: str, report_index: int = -1) -> None:
        if kind == "done" and rec.health_check_of:
            # A finished health check releases its target — but only a *finished* target. A stalled target
            # still running is just mentioned; its own completion briefs it later.
            target = self._rt.runs.get(rec.health_check_of)
            if target is not None and target.status in TERMINAL:
                self.ledger.enqueue(target.parent_chat_id, Notice(target.run_id, "done"), self._rt.clock())
        self.ledger.enqueue(rec.parent_chat_id, Notice(rec.run_id, kind, report_index), self._rt.clock())
        self._arm_flush(rec.parent_chat_id)

    def _arm_flush(self, parent_chat_id: str) -> None:
        task = self.flush_tasks.get(parent_chat_id)
        if task is not None and not task.done():
            return  # the running flusher re-reads the sliding deadline
        self.flush_tasks[parent_chat_id] = asyncio.ensure_future(self._flush_when_due(parent_chat_id))

    async def _flush_when_due(self, parent_chat_id: str) -> None:
        while True:
            deadline = self.ledger.deadline.get(parent_chat_id)
            if deadline is None:
                return
            wait = deadline - self._rt.clock()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            await self.flush(parent_chat_id)
            return

    async def flush(self, parent_chat_id: str) -> Optional[str]:
        async with self._rt.lock(f"flush:{parent_chat_id}"):
            notices = self.ledger.take(parent_chat_id)
            if not notices:
                return None
            briefing, mentioned, held = compose_briefing(notices, self._rt.runs, self._rt.limits.max_output, self._rt.clock())
            for n in held:
                # Not briefed: keep it pending without a deadline; the health check's completion re-arms it.
                self.ledger.pending.setdefault(parent_chat_id, []).append(n)
            if not briefing:
                return None
            terminal = [m for m in mentioned if m in self._rt.runs and self._rt.runs[m].status in TERMINAL]
            rec = next(self._rt.runs[m] for m in mentioned if m in self._rt.runs)
            fx = self._rt.effects.get(rec.run_id) or next(iter(self._rt.effects.values()), None)
            if fx is None:
                return briefing
            child_ids = [self._rt.runs[m].child_chat_id for m in mentioned if m in self._rt.runs]
            # Is the recipient itself a subagent session? Then its turn loop owns it: deliver the briefing as
            # its next turn. Synchronously, before any await, so a waiter woken by its timeout can never see
            # "no pending notices, no inbox" in between (that lost a nested review once).
            waiter = next((r for r in self._rt.runs.values() if r.child_chat_id == parent_chat_id), None)
            if waiter is not None and waiter.status == "running":
                waiter.inbox.append(briefing)
                self.ledger.mark_briefed(terminal)
                ev = self._rt.wakeups.get(waiter.run_id)
                if ev is not None:
                    ev.set()
                for m in terminal:
                    await self._rt.registry.register(self._rt.runs[m], fx)
                await self._rt.registry.register(waiter, fx)
                return briefing
            try:
                await fx.post_parent_briefing(rec.owner_user_id, parent_chat_id, briefing, mentioned, child_ids,
                                              (self._rt.snapshots.get(parent_chat_id) or {}).get("model_id") or "")
            except Exception:
                # The durable write failed: nothing reached the parent. Re-queue everything for the next tick.
                log.exception("subagents: posting a briefing to chat %s failed; will retry", parent_chat_id)
                for n in notices:
                    if n not in held:
                        self.ledger.pending.setdefault(parent_chat_id, []).append(n)
                self.ledger.deadline[parent_chat_id] = self._rt.clock() + self._rt.limits.liveness_seconds
                self._rt.ensure_liveness()
                return None
            self.ledger.mark_briefed(terminal)
            for m in terminal:
                await self._rt.registry.register(self._rt.runs[m], fx)
            if waiter is not None:
                return briefing  # a finished subagent session: the record is in its chat; nobody to wake
            await self.wake(rec.owner_user_id, parent_chat_id, fx)
            return briefing

    async def wake(self, owner: str, parent_chat_id: str, fx) -> None:
        """Wake this parent; the one-wake rule (exactly ONE wake task per parent
        chat, with the bounded wake_again follow-up rounds) lives in the class
        docstring — this method, _start_wake and _wake_finished are what enforce it."""
        if parent_chat_id in self.wake_tasks:
            self.wake_again.add(parent_chat_id)
            return
        task = self._start_wake(owner, parent_chat_id, fx, round_=1)
        try:
            # Hand off, don't join: asyncio.wait() — unlike wait_for() — never cancels, so a
            # busy parent leaves one running wake registered for this chat and no more.
            await asyncio.wait({task}, timeout=WAKE_HANDOFF_SECONDS)
        except Exception:
            log.exception("subagents: wake handoff for chat %s failed", parent_chat_id)

    def _start_wake(self, owner: str, parent_chat_id: str, fx, round_: int) -> asyncio.Task:
        """Register the single in-flight wake for this parent before anything can await."""
        snapshot = self._rt.snapshots.get(parent_chat_id) or {"model_id": ""}
        task = asyncio.ensure_future(fx.wake_parent(owner, parent_chat_id, snapshot))
        self.wake_tasks[parent_chat_id] = task
        task.add_done_callback(
            lambda done, parent=parent_chat_id: self._wake_finished(owner, parent, fx, done, round_))
        return task

    def _wake_finished(self, owner: str, parent_chat_id: str, fx, task: asyncio.Task, round_: int) -> None:
        """Runs for every wake task: drop the handle, consume the exception, retry or follow up."""
        if self.wake_tasks.get(parent_chat_id) is task:
            self.wake_tasks.pop(parent_chat_id, None)
        error: Optional[BaseException] = asyncio.CancelledError() if task.cancelled() else task.exception()
        again = parent_chat_id in self.wake_again
        self.wake_again.discard(parent_chat_id)
        if error is None:
            self.wake_failures.pop(parent_chat_id, None)
        else:
            n = self.wake_failures.get(parent_chat_id, 0) + 1
            self.wake_failures[parent_chat_id] = n
            log.warning("subagents: waking chat %s failed (attempt %d/%d)", parent_chat_id, n,
                        MAX_WAKE_ATTEMPTS, exc_info=error)
            if n >= MAX_WAKE_ATTEMPTS:
                self.pending_wakes.pop(parent_chat_id, None)
                self.wake_failures.pop(parent_chat_id, None)  # the next briefing gets its own attempts
                return
            self._rt.ensure_liveness()
            # The retry is driven by the tick, so the briefing is never re-posted here.
            self.pending_wakes[parent_chat_id] = (owner, self._rt.clock() + self._rt.limits.liveness_seconds, fx)
            return
        if again and round_ < WAKE_ROUNDS:
            self._start_wake(owner, parent_chat_id, fx, round_ + 1)

    # --- verbs over the tables (the Runtime no longer touches them) ---------

    def awaiting(self, chat_id: str) -> bool:
        """A briefing for this chat is still being coalesced."""
        return bool(self.ledger.pending.get(chat_id))

    def idle(self) -> bool:
        """No coalesced briefing and no pending wake: the liveness loop can stop."""
        return not self.ledger.pending and not self.pending_wakes

    def mark_briefed(self, run_ids) -> None:
        self.ledger.mark_briefed(run_ids)

    async def tick(self) -> None:
        for parent in self.ledger.due(self._rt.clock()):
            await self.flush(parent)
        for parent, (owner, at, wfx) in list(self.pending_wakes.items()):
            if at <= self._rt.clock():
                self.pending_wakes.pop(parent, None)
                await self.wake(owner, parent, wfx)

    def settled(self, run_id: str) -> bool:
        """Briefed as done, and nothing of its pending remains: prunable."""
        return (run_id in self.ledger.briefed_done
                and not any(n.run_id == run_id for q in self.ledger.pending.values() for n in q))

    # --- pure briefing rules (the post_parent_briefing meta + attach point) --

    @classmethod
    def briefing_meta(cls, run_ids: list[str], child_ids: list[str], busy: bool) -> dict:
        """The parent message's meta: the built-in's keys, singular/plural by the
        run/child count, and 'status': 'pending' only when the parent is busy."""
        meta = {"internal": True, "type": "subagent", "source": TOOL_ID}
        if len(run_ids) == 1:
            meta["delegation_id"] = run_ids[0]
        else:
            meta["delegation_ids"] = run_ids
        if len(child_ids) == 1:
            meta["subagent_chat_id"] = child_ids[0]
        else:
            meta["subagent_chat_ids"] = child_ids
        if busy:
            meta["status"] = "pending"
        return meta

    @classmethod
    def attach_point(cls, msgs: dict, leaf, branch: list[dict], model_id: str, models) -> tuple[str, str]:
        """(parent message id, model id) for the posted briefing: the latest done
        assistant on the current branch (the built-in's rule), the leaf when none
        on the branch is done; an explicit model_id wins over the done assistant's
        model, which wins over the chat's first model."""
        done = [m for m in branch if m.get("role") == "assistant" and m.get("done") is not False]
        pid = done[-1]["id"] if done else leaf
        if not model_id:
            model_id = (done[-1].get("model") if done else None) or (models or [""])[0]
        return pid, model_id


# ---------------------------------------------------------------------------
# 2. Viewer
# ---------------------------------------------------------------------------

_VIEWER_CSS = """
:root{--bg:#fff;--fg:#1f2328;--mut:#656d76;--bd:#d0d7de;--card:#f6f8fa;--run:#0969da;--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#9198a1;--bd:#30363d;--card:#161b22;--run:#4493f8;--ok:#3fb950;--bad:#f85149;--warn:#d29922}}
html[data-theme=dark]{--bg:#0d1117;--fg:#e6edf3;--mut:#9198a1;--bd:#30363d;--card:#161b22;--run:#4493f8;--ok:#3fb950;--bad:#f85149;--warn:#d29922}
html[data-theme=light]{--bg:#fff;--fg:#1f2328;--mut:#656d76;--bd:#d0d7de;--card:#f6f8fa;--run:#0969da;--ok:#1a7f37;--bad:#cf222e;--warn:#9a6700}
*{box-sizing:border-box}body{margin:0;font:13px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--fg);background:transparent}
.sa{border:1px solid var(--bd);border-radius:10px;overflow:hidden;background:var(--bg)}
.sa h1{font-size:12px;font-weight:600;margin:0;padding:8px 12px;border-bottom:1px solid var(--bd);background:var(--card);display:flex;justify-content:space-between;gap:8px}
.sa h1 span{color:var(--mut);font-weight:400}
.row{padding:8px 12px;border-bottom:1px solid var(--bd)}.row:last-child{border-bottom:0}
.top{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--mut);font-size:12px}
.agent{font-weight:600}
.pill{font-size:11px;padding:1px 8px;border-radius:999px;border:1px solid currentColor}
.running{color:var(--run)}.done{color:var(--ok)}.failed{color:var(--bad)}.cancelled{color:var(--warn)}
.el{color:var(--mut);font-size:12px}
.open{margin-left:auto;color:var(--run);text-decoration:none;font-size:12px;border:1px solid var(--bd);border-radius:6px;padding:2px 8px}
.open:hover{background:var(--card)}
.task,.rep,.pre{margin-top:4px;color:var(--mut);white-space:pre-wrap;word-break:break-word;max-height:7.5em;overflow:auto}
.rep::before{content:"report: ";font-weight:600}.pre{color:var(--fg)}
.salv{font-size:11px;color:var(--warn)}
.hint{padding:6px 12px;font-size:11px;color:var(--mut);border-top:1px solid var(--bd);background:var(--card)}
"""

_VIEWER_JS = r"""
(function(){
  var data = JSON.parse(document.getElementById('sa-data').textContent);
  var root = document.getElementById('sa-rows');
  var live = false, busy = false, poll = null, clock = null;
  // ONE request per tick, and it is always the PARENT chat. Child chats are multi-MB
  // JSON documents (measured: a 7.6 MB child costs 429 ms to serve, and a 4-panel tab
  // refreshed every 3 s took the whole server: /api/version p95 305 ms -> 553 ms), so
  // status comes from chat.meta.subagent_runs and a child chat is never fetched here.
  var base = Math.max(3, data.refresh || 3) * 1000;   // clamped: never poll faster than every 3 s
  var gap = base;
  function el(tag, cls, text){var e=document.createElement(tag); if(cls) e.className=cls; if(text!=null) e.textContent=text; return e;}
  function fmt(s){s=Math.max(0,Math.floor(s)); if(s<60) return s+'s'; var m=Math.floor(s/60); s=s%60; if(m<60) return m+'m'+(s<10?'0':'')+s+'s'; var h=Math.floor(m/60); m=m%60; return h+'h'+(m<10?'0':'')+m+'m';}
  function entryChat(e){ return typeof e === 'string' ? e : String((e && e.chat) || ''); }   // old entries are plain strings
  function hasStatus(e){ return !!(e && typeof e === 'object' && e.status); }
  function runningRows(){ return data.runs.filter(function(r){return r.status==='running';}); }
  function render(){
    root.textContent='';
    data.runs.forEach(function(r){
      var row=el('div','row'); var top=el('div','top');
      top.appendChild(el('span','id',r.run_id)); top.appendChild(el('span','agent',r.agent));
      top.appendChild(el('span','pill '+r.status,r.status));
      var end = r.finished_at || (Date.now()/1000);
      r._clock = el('span','el',fmt(end - r.started_at));
      top.appendChild(r._clock);
      if(r.salvaged) top.appendChild(el('span','salv','salvaged: '+r.salvaged));
      var a=el('a','open','Open session ↗'); a.href='/c/'+encodeURIComponent(r.child); a.target='_blank'; a.rel='noopener';
      a.addEventListener('click',function(ev){ if(openInApp(a.getAttribute('href'))) ev.preventDefault(); });
      top.appendChild(a); row.appendChild(top);
      if(r.task) row.appendChild(el('div','task',r.task));
      if(r.report) row.appendChild(el('div','rep',r.report));
      if(r.preview) row.appendChild(el('div','pre',r.preview));
      root.appendChild(row);
    });
    var running = runningRows().length;
    var note = live ? '' : (running ? ' · as of '+new Date(data.at*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})+' (not live)' : '');
    document.getElementById('sa-count').textContent = data.runs.length+' run'+(data.runs.length===1?'':'s')+(running? ' · '+running+' running':'')+note;
    var hint = document.getElementById('sa-hint');
    hint.style.display = (!live && running) ? '' : 'none';
    height();
  }
  // Open WebUI's embed sandbox has allow-popups but not allow-top-navigation, so target=_top is blocked.
  // With same-origin enabled, navigate the app itself (an anchor clicked in the top document is a
  // top-initiated navigation, so SvelteKit routes it in place); otherwise the link opens a new tab.
  function openInApp(href){
    try{
      var d = window.top.document; var x = d.createElement('a'); x.href = href; x.style.display='none';
      d.body.appendChild(x); x.click(); x.remove(); return true;
    }catch(e){ return false; }
  }
  function height(){ try{ parent.postMessage({type:'iframe:height', height: Math.ceil(document.body.getBoundingClientRect().height)+4}, '*'); }catch(e){} }
  function token(){ try{ return window.parent.localStorage.getItem('token'); }catch(e){ return null; } }
  function theme(){ try{ var t=window.parent.localStorage.getItem('theme'); if(t==='dark'||t==='oled-dark'||t==='her') document.documentElement.dataset.theme='dark'; else if(t==='light') document.documentElement.dataset.theme='light'; }catch(e){} }
  // Fold the parent's index entries into the rows. Rows that are already terminal are kept
  // exactly as shown (their text came from the server). Every run is indexed from spawn until it
  // is capped out, so a row still "running" whose entry is gone has ended out of view (capped,
  // or removed by an older version of this tool): show it as unknown rather than polling forever.
  function merge(chat){
    var idx = ((chat.meta||{}).subagent_runs)||{};
    var known = {}; data.runs.forEach(function(r){known[r.run_id]=r;});
    var ids = Object.keys(known);
    if (!data.scope) Object.keys(idx).forEach(function(id){ if(ids.indexOf(id)<0) ids.push(id); });
    var next = [];
    ids.forEach(function(id){
      var e = idx[id]; var old = known[id];
      if(!e){
        if(old && old.status==='running'){ old.status='unknown'; old.report=old.report||'No live status: open the session to see how it ended.'; }
        next.push(old); return;
      }
      if(!old && !hasStatus(e)) return;   // legacy entry for a run this panel never showed: nothing to draw
      var status = (e && e.status) || (old ? old.status : '?');
      if(old && old.status!=='running' && status===old.status){ next.push(old); return; }   // terminal: cached
      next.push({run_id:id, agent:(e&&e.agent)||(old&&old.agent)||'?', status:status,
        child: entryChat(e) || ((old&&old.child)||''),
        started_at:(e&&e.started_at)||(old&&old.started_at)||0,
        finished_at:(e&&e.finished_at!=null)?e.finished_at:((old&&old.finished_at)||null),
        report:(e&&e.note)||(old&&old.report)||'',
        preview:(old&&old.preview)||'', salvaged:(old&&old.salvaged)||'', task:(old&&old.task)||''});
    });
    if(next.length) data.runs = next;
  }
  function backoff(){ gap = Math.min(60000, (gap||base)*2); }   // HTTP trouble: halve the polling rate, capped at 60 s
  function startClock(){
    if(clock || !runningRows().length) return;
    clock = setInterval(function(){   // the elapsed timer is local: it never costs a request
      if(document.hidden) return;
      data.runs.forEach(function(r){ if(r._clock && r.status==='running') r._clock.textContent = fmt((Date.now()/1000) - r.started_at); });
    }, 1000);
  }
  function stopClock(){ if(clock){ clearInterval(clock); clock = null; } }
  function schedule(){ if(poll===null && runningRows().length) poll = setTimeout(tick, gap); }
  async function refresh(){
    var tok = token(); if(!tok) return 'stop';   // opaque frame: snapshot only
    if(busy) return true;                        // at most ONE in-flight request: drop this tick
    busy = true; live = true;
    var res;
    try{
      res = await fetch('/api/v1/chats/'+encodeURIComponent(data.parent), {headers:{Authorization:'Bearer '+tok}});
    }catch(e){ backoff(); return true; }
    finally{ busy = false; }
    if(res.status===401||res.status===403||res.status===404) return 'stop';
    if(!res.ok){ backoff(); return true; }
    var chat;
    try{ chat = await res.json(); }catch(e){ backoff(); return true; }
    gap = base;
    merge(chat);
    return runningRows().length > 0;
  }
  async function tick(){
    poll = null;
    if(document.hidden){ schedule(); return; }   // a background tab asks the server nothing
    var again = true; try{ again = await refresh(); }catch(e){}
    if(again==='stop'){ stopClock(); return; }
    render();
    if(!runningRows().length){ stopClock(); return; }   // nothing left to watch: stop polling
    startClock(); schedule();
  }
  live = !!token(); theme(); render(); startClock();
  document.addEventListener('visibilitychange', function(){
    if(document.hidden) return;
    gap = base;                                  // back to the normal pace the moment the tab is seen
    if(poll!==null){ clearTimeout(poll); poll = null; }
    tick();
  });
  window.addEventListener('resize', height);
  schedule();
})();
"""


PANEL_DATA_ID = "sa-data"  # also read by _VIEWER_JS; marks an embed as our panel


def render_viewer_html(runs: list[RunRecord], parent_chat_id: str, now: float, *, refresh_seconds: int = 3,
                       scope: Optional[list[str]] = None, title: str = "Subagents") -> str:
    rows = RunRegistry.projection(runs, now)
    payload = {"parent": parent_chat_id, "refresh": refresh_seconds, "scope": scope, "at": now,
               "runs": rows}
    # JSON inside <script type=application/json>: escape "<" so no stored text can close the tag.
    data = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    noscript_rows = "".join(
        f'<div class="row"><div class="top"><span class="id">{html.escape(row["run_id"])}</span>'
        f'<span class="agent">{html.escape(row["agent"])}</span><span class="pill {html.escape(row["status"])}">{html.escape(row["status"])}</span>'
        f'<a class="open" href="/c/{html.escape(row["child"])}" target="_blank" rel="noopener">Open session ↗</a></div></div>'
        for row in rows)
    return (
        "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<style>{_VIEWER_CSS}</style></head><body>"
        f"<div class=sa><h1>{html.escape(title)} <span id=sa-count></span></h1><div id=sa-rows>{noscript_rows}</div>"
        "<div id=sa-hint class=hint style='display:none'>Snapshot from when it was shown — you are woken with a briefing when runs finish. "
        "For a live panel enable Settings → Interface → <em>iframe Sandbox Allow Same Origin</em>, or ask for <code>subagent_tasks view</code>.</div></div>"
        f"<script type='application/json' id='{PANEL_DATA_ID}'>{data}</script>"
        f"<script>{_VIEWER_JS}</script></body></html>"
    )


# ---------------------------------------------------------------------------
# 3. Effects — the only Open WebUI-touching code
# ---------------------------------------------------------------------------

class OpenWebUIEffects:
    """Thin adapters over Open WebUI 0.12.3 internals. Each was measured; see docs/PROGRESS.md."""

    def __init__(self, request):
        self.request = request  # a live request, used for app/redis and to build internal requests

    @property
    def redis(self):
        return self.request.app.state.redis

    async def load_agents(self, *, force: bool = False) -> list[AgentDefinition]:
        """Agent definitions, cached process-wide for AGENT_CACHE_TTL_SECONDS.

        Models.get_all_models() costs ~179 ms for 289 rows and this ran on every
        spawn, every _finish and every interrupt. `force=True` is for the caller that
        looked an agent up and missed: one re-read before declaring it unknown, so a
        freshly installed or renamed agent still works immediately.
        """
        return await cached_agents(self._fetch_agents, force=force)

    async def _fetch_agents(self) -> list[AgentDefinition]:
        from open_webui.models.models import Models
        out = []
        for m in await Models.get_all_models():
            if not getattr(m, "is_active", True):
                continue
            data = {"id": m.id, "base_model_id": m.base_model_id,
                    "meta": m.meta.model_dump() if hasattr(m.meta, "model_dump") else dict(m.meta or {}),
                    "params": m.params.model_dump() if hasattr(m.params, "model_dump") else dict(m.params or {})}
            a = parse_agent_definition(data)
            if a:
                out.append(a)
        return out

    async def running_child_chats(self) -> list:
        """Every internal subagent chat whose persisted run says `running` (one query; used after a restart).

        id/user_id/meta only, and no ChatModel: selecting the ORM entity loaded every
        blob in the result set and Pydantic-validated each one, and this runs while a
        user is waiting on their first tool call.
        """
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from sqlalchemy import select
        async with get_async_db_context(None) as session:
            rows = (await session.execute(select(Chat.id, Chat.user_id, Chat.meta).where(
                Chat.meta["internal"].as_boolean().is_(True),
                Chat.meta["type"].as_string() == "subagent",
                Chat.meta[RunRegistry.RECORD_KEY]["status"].as_string() == "running"))).all()
        # Lightweight rows: startup_sweep reads .id / .user_id / .meta and nothing else.
        return [types.SimpleNamespace(id=r[0], user_id=r[1], meta=r[2] if isinstance(r[2], dict) else {})
                for r in rows]
    async def get_chat(self, chat_id: str):
        """FULL chat (blob included). Only for chat history — see chat_meta() for everything else."""
        from open_webui.models.chats import Chats
        return await Chats.get_chat_by_id(chat_id)

    # --- meta-only reads -----------------------------------------------------
    # Host precedent for reading chat.meta without its blob: models/chats.py
    # update_chat_tags_by_id (:1022), get_chat_metas_by_chat_ids (:1835),
    # get_owner_ids_by_chat_ids (:1849). Chats.get_chat_metas_by_chat_ids is *not*
    # usable here: it drops archived chats and returns no owner id, and every caller
    # below compares owners.

    async def chat_meta(self, chat_id: str) -> Optional[tuple[str, dict]]:
        """(owner_user_id, meta) for one chat, or None when it does not exist."""
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from sqlalchemy import select
        async with get_async_db_context(None) as session:
            row = (await session.execute(
                select(Chat.id, Chat.user_id, Chat.meta).where(Chat.id == chat_id))).first()
        if row is None:
            return None
        return row[1], row[2] if isinstance(row[2], dict) else {}

    async def chat_metas(self, chat_ids: list[str]) -> dict[str, tuple[str, dict]]:
        """(owner_user_id, meta) per chat: one column-restricted SELECT per chunk of 500.

        51 runs of one parent cost 13.9 ms this way, against 51 x full-chat reads.
        """
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from sqlalchemy import select
        ids = [i for i in dict.fromkeys(chat_ids) if i]
        out: dict[str, tuple[str, dict]] = {}
        for start in range(0, len(ids), META_CHUNK_SIZE):
            chunk = ids[start:start + META_CHUNK_SIZE]
            async with get_async_db_context(None) as session:
                rows = (await session.execute(select(Chat.id, Chat.user_id, Chat.meta)
                                              .where(Chat.id.in_(chunk)))).all()
            for chat_id, owner, meta in rows:
                out[chat_id] = (owner, meta if isinstance(meta, dict) else {})
        return out

    async def update_chat_meta(self, chat_id: str, mutate: Callable[[dict], None]) -> bool:
        """Read-modify-write of the `meta` column only, under a row lock. Returns False if absent,
        and True both when it wrote and when `mutate` left the meta unchanged (the read
        found nothing to change, so no UPDATE and no commit were issued).

        Deliberately NOT Chats._chat_transaction: that SELECTs the whole row, and on a
        7 MB chat the FOR UPDATE read alone measured 243.6 ms against 7.7 ms for a
        meta-only one. The meta column is plain `json`, so a concurrent writer that
        loses the lock would silently drop a key without `FOR UPDATE` here; the chat
        blob is never read or written, which is the whole point.
        """
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chats import Chat
        from sqlalchemy import select, update
        async with get_async_db_context(None) as session:
            current = (await session.execute(
                select(Chat.meta).where(Chat.id == chat_id).with_for_update())).one_or_none()
            if current is None:
                return False
            current_meta = current[0] if isinstance(current[0], dict) else {}
            try:
                before = copy.deepcopy(current_meta)  # mutate may edit nested dicts in place
            except Exception:
                before = None                        # cannot compare: write unconditionally
            new_meta = dict(current_meta)
            mutate(new_meta)
            if before is not None and new_meta == before:
                return True  # unchanged: the keep-policy wrote nothing, no row rewrite
            await session.execute(update(Chat).where(Chat.id == chat_id).values(meta=new_meta))
            await session.commit()
        return True


    async def create_child_chat(self, rec: RunRecord, prompt: str, model_id: str) -> tuple[str, str]:
        from open_webui.models.chats import ChatForm, Chats
        um, am = _uuid(), _uuid()
        now = int(time.time())
        user_msg = {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": prompt,
                    "timestamp": now, "models": [model_id]}
        asst_msg = {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "", "done": False,
                    "model": model_id, "timestamp": now}
        chat = await Chats.insert_new_chat(rec.child_chat_id, rec.owner_user_id, ChatForm(chat={
            "id": rec.child_chat_id, "title": f"Subagent {rec.agent} ({rec.run_id}): {rec.task[:60]}",
            "models": [model_id], "history": {"currentId": am, "messages": {um: user_msg, am: asst_msg}},
            "messages": [{"role": "user", "content": prompt}]}),
            internal_meta=RunRegistry.child_meta(rec))
        if not chat:
            raise RuntimeError("Open WebUI refused to create the subagent chat")
        return um, am

    async def append_turn(self, child_chat_id: str, prompt: str, model_id: str) -> tuple[str, str, list[dict]]:
        """Append a user + empty assistant message after the current leaf; return ids and the message list."""
        from open_webui.models.chats import Chats
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.utils.misc import get_message_list
        from sqlalchemy.orm.attributes import flag_modified  # in-place blob mutation needs the flag (models/chats.py:704)

        um, am = _uuid(), _uuid()
        now = int(time.time())
        async with Chats._chat_transaction(child_chat_id) as (_, chat):
            if chat is None:
                raise RuntimeError("subagent chat no longer exists")
            # This append genuinely needs the history, so the blob is loaded anyway — but it is
            # mutated in place and flagged instead of deep-copied (a 7 MB copy per turn).
            data = chat.chat or {}
            hist = data.setdefault("history", {})
            msgs = hist.setdefault("messages", {})
            leaf = hist.get("currentId")
            user_msg = {"id": um, "parentId": leaf, "childrenIds": [am], "role": "user", "content": prompt,
                        "timestamp": now, "models": [model_id]}
            asst_msg = {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "",
                        "done": False, "model": model_id, "timestamp": now}
            if leaf in msgs:
                msgs[leaf].setdefault("childrenIds", []).append(um)
            msgs[um], msgs[am] = user_msg, asst_msg
            hist["currentId"] = am
            chat.chat = data
            flag_modified(chat, "chat")  # in-place mutation of a JSON column: as in models/chats.py (:704)
            chat.updated_at = now
            history_list = get_message_list(msgs, um)
        user_id = chat.user_id
        await ChatMessages.upsert_message(um, child_chat_id, user_id, user_msg)
        await ChatMessages.upsert_message(am, child_chat_id, user_id, asst_msg)
        return um, am, history_list

    async def code_interpreter_engine(self) -> str:
        try:
            from open_webui.models.config import Config
            if not await Config.get("code_interpreter.enable"):
                return ""
            return str(await Config.get("code_interpreter.engine", "pyodide") or "")
        except Exception:
            return ""

    async def message_embeds(self, chat_id: str, message_id: str) -> list:
        from open_webui.models.chats import Chats
        existing = await Chats.get_message_metadata(chat_id, message_id, "embeds")
        return existing if isinstance(existing, list) else []

    async def retarget_turn(self, child_chat_id: str, assistant_id: str, model_id: str) -> None:
        """Reset an errored assistant message so the same turn can be retried on a fallback model."""
        from open_webui.models.chats import Chats
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            child_chat_id, assistant_id, {"content": "", "output": [], "error": None, "done": False, "model": model_id})

    async def _terminal_usable(self, user, terminal_id: str) -> bool:
        """Whether terminal_id can be attached to a child turn: configured, enabled, exposed for
        chat, and accessible to the run's owner. Mirrors get_terminal_tools' pre-conditions
        (utils/tools.py) so the middleware never 503s on a stale connection. Any error degrades
        to "no terminal" (with a log line) rather than failing the turn."""
        try:
            from open_webui.models.config import Config
            from open_webui.models.groups import Groups
            from open_webui.utils.access_control import has_connection_access
            from open_webui.utils.terminals import terminal_context_available

            connections = await Config.get("terminal_server.connections", []) or []
            connection = next((c for c in connections if isinstance(c, dict) and c.get("id") == terminal_id), None)
            if connection is None or not connection.get("enabled", True):
                return False
            if not terminal_context_available(connection, "chat"):
                return False
            user_group_ids = {g.id for g in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
            return await has_connection_access(user, connection, user_group_ids)
        except Exception:
            log.warning("subagents: terminal %r not usable for user %s; continuing without terminal",
                        terminal_id, getattr(user, "id", "?"), exc_info=True)
            return False

    async def run_turn(self, rec: RunRecord, model_id: str, user_id_msg: str, assistant_id: str,
                       messages: list[dict], tool_ids: list[str], skill_ids: list[str], filter_ids: list[str],
                       max_iterations: int, system_prompt: str = "", features: Optional[dict] = None,
                       default_terminal: str = "") -> dict:
        """One child completion through Open WebUI's own pipeline; awaits the turn (measured)."""
        from open_webui.models.chats import Chats
        from open_webui.models.users import Users
        from open_webui.utils.subagents import _build_request
        user = await Users.get_user_by_id(rec.owner_user_id)
        if user is None:
            raise RuntimeError("subagent owner no longer exists")
        req = await _build_request(self.request, rec.owner_user_id, internal=True)
        req.state.max_tool_call_iterations = max_iterations
        req.state.chat_context = {}
        last_user = next((m for m in reversed(messages) if m.get("role") == "user"), {"content": ""})
        form = {
            "model": model_id, "params": {}, "stream": True, "chat_id": rec.child_chat_id, "id": assistant_id,
            "parent_id": user_id_msg, "user_message": {"id": user_id_msg, "role": "user", "content": last_user.get("content", "")},
            # Assistant turns are replayed as their visible text: reasoning is not resent to the model.
            "messages": ([{"role": "system", "content": system_prompt}] if system_prompt else []) + [
                {"role": m["role"], "content": visible_text_of(m) if m["role"] == "assistant" else (m.get("content") or "")}
                for m in messages if m.get("role") in ("user", "assistant")],
            "session_id": f"subagent:{rec.child_chat_id}", "background_tasks": {},
            "tool_ids": tool_ids, "skill_ids": skill_ids, "filter_ids": filter_ids,
            "features": dict(features or {}), "files": [], "variables": {},
        }
        # Open WebUI attaches terminal tools only when the form carries a terminal_id the middleware
        # can resolve (utils/middleware.py -> get_terminal_tools), and re-raises any resolution error
        # as an HTTP 503. Inherit the parent's terminal, fall back to the configured default, and
        # attach only a terminal the run's owner can actually use, so a stale, disabled, or
        # access-restricted id degrades to "no terminal" instead of failing the turn.
        for candidate in ChildSession.terminal_candidates(rec.terminal_id, default_terminal):
            if await self._terminal_usable(user, candidate):
                form["terminal_id"] = candidate
                break
        await self.request.app.state.CHAT_COMPLETION_HANDLER(req, form, user=user)
        msg = await Chats.get_message_by_id_and_message_id(rec.child_chat_id, assistant_id) or {}
        err = msg.get("error")
        if isinstance(err, dict):
            err = err.get("content") or json.dumps(err)
        return {"text": visible_text_of(msg), "error": err or None,
                "finish_reason": msg.get("finish_reason") or take_finish_reason(rec.child_chat_id, assistant_id)}

    async def child_messages(self, child_chat_id: str) -> list[dict]:
        from open_webui.utils.misc import get_message_list
        chat = await self.get_chat(child_chat_id)
        if not chat:
            return []
        hist = (chat.chat or {}).get("history") or {}
        return get_message_list(hist.get("messages") or {}, hist.get("currentId")) or []

    # --- cheap transcript reads ------------------------------------------------
    # Open WebUI 0.12.5 dual-writes every message to the `chat_message` side table
    # (models/chat_messages.py:ChatMessage; index chat_message_chat_role_done_idx on
    # (chat_id, role, done), models/chat_messages.py:~4R4l). Reading the last few
    # assistant messages there is milliseconds; reading them out of the chat blob is a
    # full-blob load (371 ms via Chats.get_messages_map_by_chat_id on a 7 MB chat).

    async def recent_messages(self, chat_id: str, limit: int, roles: tuple[str, ...]) -> list[dict]:
        """The last `limit` messages of one role set, from the side table, oldest first.

        Rows are shaped like the entries of a chat history `messages` dict, so
        visible_text_of() and transcript_excerpt() work on them unchanged. [] when the
        side table knows nothing about this chat (forks, imported or pre-side-table
        chats) — callers then fall back to child_messages().
        """
        from open_webui.internal.db import get_async_db_context
        from open_webui.models.chat_messages import ChatMessage
        from sqlalchemy import select
        async with get_async_db_context(None) as session:
            rows = (await session.execute(
                select(ChatMessage.content, ChatMessage.output, ChatMessage.error, ChatMessage.role,
                       ChatMessage.created_at)
                .where(ChatMessage.chat_id == chat_id, ChatMessage.role.in_(roles))
                .order_by(ChatMessage.created_at.desc()).limit(max(1, int(limit))))).all()
        return [{"role": role, "content": content, "output": output, "error": error}
                for content, output, error, role, _created_at in reversed(rows)]

    async def recent_assistant_texts(self, chat_id: str, limit: int) -> list[str]:
        """Visible text of the last `limit` assistant messages, OLDEST first — the order
        extract_run_result() expects (it reads the last element as the final answer)."""
        return [visible_text_of(m) for m in await self.recent_messages(chat_id, limit, ("assistant",))]

    async def recent_transcript(self, chat_id: str, limit: int) -> list[dict]:
        """The tail of a transcript as message dicts, for transcript_excerpt()."""
        return await self.recent_messages(chat_id, limit, ("user", "assistant"))


    async def start_task(self, child_chat_id: str, coro: Awaitable) -> asyncio.Task:
        from open_webui.tasks import create_task
        _, task = await create_task(self.redis, coro, id=child_chat_id)
        return task

    async def stop_child(self, child_chat_id: str) -> None:
        from open_webui.tasks import stop_item_tasks
        await stop_item_tasks(self.redis, child_chat_id)

    async def is_active(self, chat_id: str) -> bool:
        from open_webui.tasks import has_active_tasks
        return await has_active_tasks(self.redis, chat_id)

    async def post_parent_briefing(self, rec_owner: str, parent_chat_id: str, content: str, run_ids: list[str],
                                   child_ids: list[str], model_id: str) -> bool:
        """Mirror the built-in's pending-message transaction; returns True when the parent is busy (pending)."""
        from open_webui.models.chats import Chats
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.utils.misc import get_message_list
        from sqlalchemy.orm.attributes import flag_modified

        mid = _uuid()
        busy = await self.is_active(parent_chat_id)
        meta = Delivery.briefing_meta(run_ids, child_ids, busy)
        async with Chats._chat_transaction(parent_chat_id) as (_, parent):
            if parent is None or parent.user_id != rec_owner:
                return False
            data = parent.chat or {}  # mutated in place + flagged below: never copy a multi-MB blob to edit one key
            hist = data.setdefault("history", {})
            msgs = hist.setdefault("messages", {})
            leaf = hist.get("currentId")
            # Attach after the latest finished assistant on the current branch (the built-in's rule).
            branch = get_message_list(msgs, leaf) if leaf in msgs else []
            pid, model_id = Delivery.attach_point(msgs, leaf, branch, model_id, data.get("models"))
            msg = {"id": mid, "parentId": pid, "childrenIds": [], "role": "user", "content": content,
                   "model": model_id, "meta": meta, "timestamp": int(time.time())}
            msgs[mid] = msg
            if pid in msgs:
                msgs[pid].setdefault("childrenIds", []).append(mid)
            parent.chat = data
            flag_modified(parent, "chat")  # as in models/chats.py (:704)
            parent.updated_at = int(time.time())
        await ChatMessages.upsert_message(message_id=mid, chat_id=parent_chat_id, user_id=rec_owner, data=msg)
        if busy:
            try:
                from open_webui.socket.main import sio
                await sio.emit("events", {"chat_id": parent_chat_id, "message_id": mid, "data": {"type": "chat:reload"}},
                               room=f"user:{rec_owner}")
            except Exception:
                pass
        return busy

    async def wake_parent(self, owner: str, parent_chat_id: str, snapshot: dict) -> None:
        from open_webui.utils.subagents import process_pending_internal_messages
        if await self.is_active(parent_chat_id):
            return  # Open WebUI's post-completion hook drains pending messages when the turn ends
        await process_pending_internal_messages(self.request, parent_chat_id, owner, snapshot)


def _uuid() -> str:
    import uuid
    return str(uuid.uuid4())


def shared_registry() -> types.ModuleType:
    mod = sys.modules.get(SHARED_MODULE)
    if mod is None:
        mod = types.ModuleType(SHARED_MODULE)
        sys.modules[SHARED_MODULE] = mod
    if not hasattr(mod, "finish_reasons"):
        mod.finish_reasons = {}
    return mod


def take_finish_reason(chat_id: str, message_id: str) -> Optional[str]:
    entry = shared_registry().finish_reasons.pop((chat_id, message_id), None)
    return entry[0] if entry else None


# --- agent-definition cache ------------------------------------------------───
# Agent definitions come from Models.get_all_models(), which measured 179 ms for 289
# rows. They are read on every spawn, every _finish (for the answer contract) and every
# interrupt, so they live in the shared registry (tool.py + filter.py, one server
# process, see shared_registry()) and outside this module's identity: Open WebUI re-execs
# this file whenever the tool is saved, and a per-module cache would be thrown away.

def agent_cache_state() -> dict:
    reg = shared_registry()
    if not hasattr(reg, "agent_cache"):
        # The lock is created inside cached_agents(), on a running loop.
        reg.agent_cache = {"at": 0.0, "agents": None, "lock": None}
    return reg.agent_cache


async def cached_agents(fetch: Callable[[], Awaitable[list[AgentDefinition]]], *, force: bool = False) -> list[AgentDefinition]:
    """Cached agent definitions. `force` re-reads once (after a lookup miss) so a
    freshly installed or renamed agent still resolves inside the TTL window."""
    cache = agent_cache_state()
    fresh = (not force and cache["agents"] is not None
             and time.monotonic() - cache["at"] < AGENT_CACHE_TTL_SECONDS)
    if fresh:
        return cache["agents"]
    if cache["lock"] is None:
        cache["lock"] = asyncio.Lock()
    async with cache["lock"]:  # single-flight: concurrent spawns do not stampede the model table
        now = time.monotonic()
        if not force and cache["agents"] is not None and now - cache["at"] < AGENT_CACHE_TTL_SECONDS:
            return cache["agents"]  # another waiter already refreshed it
        agents = await fetch()
        cache["agents"] = agents
        cache["at"] = now
        return agents


# ---------------------------------------------------------------------------
# 4. Runtime
# ---------------------------------------------------------------------------

@dataclass
class Limits:
    max_concurrent: int = 6
    max_iterations: int = 30
    max_turns: int = 12
    max_output: int = 30_000
    liveness_seconds: int = 60
    stall_seconds: int = 600
    interrupt_timeout_seconds: int = 30
    panel_refresh_seconds: int = 8
    health_checks: bool = True
    default_terminal: str = ""  # configured terminal_server connection id, used when the parent's terminal is absent or unusable


class Runtime:
    """One per server process (see _runtime()). The child chat meta is authoritative;
    these maps are a cache plus process-local control state (tasks, timers, the ledger)."""

    VERSION = ""  # set below from the class body; see _runtime()

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.registry = RunRegistry(self)   # owns runs/tasks/effects/locks/launching
        self.delivery = Delivery(self)      # owns the six briefing/wake tables
        self.snapshots: dict[str, dict] = {}    # parent_chat_id -> wake context
        self.liveness_task: Optional[asyncio.Task] = None
        self.ticking = False
        self.limits = Limits()
        self.hc_in_flight: set[str] = set()
        self.swept = False
        self.wakeups: dict[str, asyncio.Event] = {}
        self.sweep_task: Optional[asyncio.Task] = None  # retained so the GC cannot take the sweep mid-flight


    # --- read-only views over the registry's and delivery's tables ----------
    # The tables live on the registry and the delivery; these expose them by
    # reference as read views. No hand-edit of a table itself remains in Runtime
    # (launching is the registry's verbs; the run table is written only inside
    # the registry); the element writes that remain (self.effects[x] = ...,
    # self.tasks[x] = ...) go through these views, and a reload carries both
    # objects' tables into the new objects (see _runtime).

    @property
    def runs(self) -> dict[str, RunRecord]:
        return self.registry.runs

    @property
    def tasks(self) -> dict[str, asyncio.Task]:
        return self.registry.tasks

    @property
    def effects(self) -> dict[str, Any]:
        return self.registry.effects

    @property
    def locks(self) -> dict[str, asyncio.Lock]:
        return self.registry.locks

    @property
    def launching(self) -> set[str]:
        return self.registry.launching

    @property
    def ledger(self) -> Ledger:
        return self.delivery.ledger

    @property
    def flush_tasks(self) -> dict[str, asyncio.Task]:
        return self.delivery.flush_tasks

    @property
    def wake_tasks(self) -> dict[str, asyncio.Task]:
        return self.delivery.wake_tasks

    @property
    def wake_again(self) -> set[str]:
        return self.delivery.wake_again

    @property
    def wake_failures(self) -> dict[str, int]:
        return self.delivery.wake_failures

    @property
    def pending_wakes(self) -> dict[str, tuple[str, float, Any]]:
        return self.delivery.pending_wakes


    def lock(self, key: str) -> asyncio.Lock:
        return self.locks.setdefault(key, asyncio.Lock())

    # --- persistence ----------------------------------------------------

    async def load_parent_runs(self, parent_chat_id: str, user_id: str, fx) -> list[RunRecord]:
        """Runs indexed by this parent chat. Delegates to the registry's tolerant reader
        (registry.for_parent), which rehydrates from child chats after a restart."""
        return await self.registry.for_parent(parent_chat_id, user_id, fx)

    async def lineage_of(self, chat_id: str, fx) -> tuple[list[str], Optional[RunRecord]]:
        """The calling chat's ancestry, read from its own persisted run — never from model arguments."""
        if not chat_id:
            return [], None
        mine = next((r for r in self.runs.values() if r.child_chat_id == chat_id), None)
        if mine is None:
            found = await fx.chat_meta(chat_id)  # meta only: this runs on every tool call
            meta = found[1] if found else {}
            if meta.get("internal") is True and meta.get("type") == "subagent":
                mine = RunRecord.from_json(meta.get(RunRegistry.RECORD_KEY) or {})
                # A fork or an import copies meta verbatim. Only the chat a run was created in, owned by the
                # run's owner, *is* that run.
                if mine is not None and (mine.child_chat_id != chat_id or mine.owner_user_id != found[0]):
                    mine = None
        if mine is None:
            return [], None
        return [*mine.lineage, mine.agent], mine

    # --- spawn ----------------------------------------------------------

    async def spawn(self, fx, request: DelegationRequest, caller: dict) -> "RunRecord | DelegationRefused":
        """Start one delegation: the started record, or a DelegationRefused code.

        Every check runs here, once (Tools.subagent and request_health_check both come
        through it), but no sentence is built here: a refusal is a code plus its raw
        data, and Tools.refusal_text owns the prose the model reads."""
        task, parent_chat_id = request.task, request.parent_chat_id
        if not task or not task.strip():
            return DelegationRefused("empty-task")
        if not parent_chat_id or not caller.get("id"):
            return DelegationRefused("no-chat")
        if parent_chat_id.startswith("local:") or parent_chat_id.startswith("channel:"):
            return DelegationRefused("temporary-chat")
        agents = await fx.load_agents()
        lineage, caller_run = await self.lineage_of(parent_chat_id, fx)
        agent = find_agent(agents, request.agent_name)
        if agent is None:
            # The roster above may be up to AGENT_CACHE_TTL_SECONDS old: re-read once before
            # telling the model the agent does not exist, so a just-installed agent works now.
            agents = await fx.load_agents(force=True)
            agent = find_agent(agents, request.agent_name)
        if agent is None:
            return DelegationRefused("unknown-agent", request.agent_name,
                                     tuple(a.name for a in spawnable_agents(agents, lineage)))
        if agent.name == HEALTHCHECK_AGENT and request.system_origin is None:
            return DelegationRefused("healthcheck")
        refusal = lineage_rejection(lineage, agent, system=request.system_origin is not None)
        if refusal:
            return DelegationRefused("lineage", refusal,
                                     tuple(a.name for a in spawnable_agents(agents, lineage)))
        chain = fallback_chain(agent, request.model)
        running = sum(1 for r in self.runs.values() if r.status == "running" and r.run_id in self.tasks)
        if self.limits.max_concurrent != -1 and running >= self.limits.max_concurrent:
            return DelegationRefused("capacity", str(running))
        now = self.clock()
        rec = RunRecord(
            run_id="", agent=agent.name, model_id=agent.model_id, task=task.strip(),
            owner_user_id=caller["id"], parent_chat_id=parent_chat_id, parent_message_id=request.parent_message_id,
            child_chat_id=_uuid(), lineage=lineage, started_at=now, last_activity_at=now,
            fallback_chain=chain, health_check_of=request.system_origin, context=request.context or "",
            terminal_id=request.snapshot.get("terminal_id"))
        can_delegate = [a.name for a in spawnable_agents(agents, [*lineage, agent.name])]
        prompt = child_prompt(rec.task, rec.context, agent, lineage, can_delegate)
        # Reserve: register allocates the run id against the live table and the parent's
        # stored index, and enters the record into the table and `launching` with no await
        # in between — so neither the tick nor the orphan sweep can see it unprotected.
        # Nothing may raise between here and the try below, whose finally clears `launching`.
        await self.registry.register(rec, fx)
        try:
            # Registered before anything can fail half-way, so a cancel during launch finds it; `launching`
            # keeps the tick and the orphan sweep from failing it before its task exists, and the run lock makes
            # message/interrupt/cancel wait until the launch has a task to act on.
            await self.lock(f"run:{rec.run_id}").acquire()
            self.effects[rec.run_id] = fx
            if parent_chat_id not in self.snapshots or request.snapshot:
                self.snapshots[parent_chat_id] = request.snapshot
            session = ChildSession(rec, fx)
            messages = await session.open(prompt, chain[0])
            await self.registry.register(rec, fx, propagate_parent=True)
            self.tasks[rec.run_id] = await fx.start_task(
                rec.child_chat_id, self._drive(rec, agent, fx, session, messages))
        except Exception as exc:
            rec.error = str(exc)
            await self.registry.transition(rec.run_id, "failed", cause="launch-failed", fx=fx, write_parent=False)
            return DelegationRefused("launch-failed", str(exc))
        finally:
            self.registry.end_launch(rec.run_id)
            self.lock(f"run:{rec.run_id}").release()
        if rec.status != "running":  # cancelled during the launch window
            await fx.stop_child(rec.child_chat_id)
        self.ensure_liveness()
        return rec

    # --- the turn loop ----------------------------------------------------

    async def _drive(self, rec: RunRecord, agent: AgentDefinition, fx, session: ChildSession,
                     messages: list[dict]) -> None:
        """The turn loop: run a turn, then decide (inbox / continue / nudge / finish / error). One per run task."""
        tool_ids = list(dict.fromkeys([*agent.tool_ids, TOOL_ID]))
        try:
            while rec.status == "running":
                rec.turns += 1
                outcome = await session.run_with_fallback(agent, messages, tool_ids, self.limits, self.clock)
                rec.last_activity_at = self.clock()
                if rec.status != "running":
                    return  # cancelled while the turn ran
                kind, follow = next_turn(text=outcome["text"], finish_reason=outcome["finish_reason"],
                                         error=outcome["error"], system_prompt=agent.system_prompt,
                                         inbox=rec.inbox, continuations=rec.continuations, nudges=rec.nudges)
                if kind in ("nudge", "finish") and self.awaiting_children(rec):
                    # It delegated and ended its turn, which is the correct way to wait. Do not nudge or
                    # finish it: wait for its own sub-runs, then hand it their briefing as its next turn.
                    if await self._wait_for_children(rec, fx):
                        kind, follow = next_turn(text="", finish_reason=None, error=None, system_prompt=agent.system_prompt,
                                                 inbox=rec.inbox, continuations=rec.continuations, nudges=rec.nudges)
                    if rec.status != "running":
                        return
                if kind == "error":
                    rec.error = outcome["error"]
                    await self._finish(rec, fx, "failed", cause="model-error", last_truncated=False)
                    return
                if kind == "finish" and rec.inbox:
                    # A message or briefing arrived while deciding: deliver it instead of finishing.
                    kind, follow = next_turn(text="", finish_reason=None, error=None, system_prompt=agent.system_prompt,
                                             inbox=rec.inbox, continuations=rec.continuations, nudges=rec.nudges)
                if kind == "finish" or rec.turns >= self.limits.max_turns:
                    if rec.inbox:
                        rec.reports.append({"at": self.clock(), "system": True,
                                            "message": f"[max_turns] {len(rec.inbox)} queued message(s) were not delivered"})
                    await self._finish(rec, fx, "done", last_truncated=outcome["finish_reason"] == "length")
                    return
                if kind == "inbox":
                    rec.inbox = []
                elif kind == "continue":
                    rec.continuations += 1
                elif kind == "nudge":
                    rec.nudges += 1
                await self.registry.register(rec, fx)
                messages = await session.append(follow, rec.fallback_chain[rec.model_index])
        except asyncio.CancelledError:
            if rec.status == "running" and rec.cause != "interrupted":
                # stop_item_tasks without our cancel(): e.g. the user pressed stop in the child chat.
                await self.registry.transition(rec.run_id, "cancelled", cause="stopped", fx=fx, log_label="the cancellation")
                self.delivery.enqueue(rec, "done")
            raise
        except Exception as exc:
            if rec.status == "running":
                rec.error = f"{type(exc).__name__}: {exc}"
                await self._finish(rec, fx, "failed", cause="runtime-error", last_truncated=False)

    def awaiting_children(self, rec: RunRecord) -> bool:
        """Sub-runs this run delegated that are still running, or whose briefing is still being coalesced."""
        return self.delivery.awaiting(rec.child_chat_id) or any(
            r.status == "running" and r.parent_chat_id == rec.child_chat_id for r in self.runs.values())

    async def _wait_for_children(self, rec: RunRecord, fx) -> bool:
        """Block this run's own task (never the caller's) until a briefing for it arrives. True if one did."""
        ev = self.wakeups.setdefault(rec.run_id, asyncio.Event())
        while rec.status == "running" and not rec.inbox and self.awaiting_children(rec):
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            rec.last_activity_at = self.clock()  # waiting on delegated work is not a stall
        return bool(rec.inbox)


    async def _finish(self, rec: RunRecord, fx, status: str, *, cause: Optional[str] = None, last_truncated: bool) -> None:
        texts = await ChildSession(rec, fx).assistant_texts(self.limits.max_turns + 4)
        agent_prompt = await self._agent_prompt(rec, fx)   # cached agent definitions, resolved by model_id

        reports = [r["message"] for r in rec.reports if not r.get("system")]
        result = extract_run_result(texts, reports, agent_prompt, last_truncated)
        rec.answered, rec.result, rec.salvaged_from = result.answered, result.text or None, result.salvaged_from
        if not self.registry.transition_status(rec, status, self.clock(), cause=cause):
            return
        # From here the run is terminal; a cancel (interrupt/stop racing the end of a turn) must not skip its
        # briefing. Finish the bookkeeping in a shielded task.
        await asyncio.shield(asyncio.ensure_future(self._after_terminal(rec, fx, status)))

    async def _after_terminal(self, rec: RunRecord, fx, status: str) -> None:
        # The persistence lives here, inside the shield: a cancel racing the end of a
        # turn must not drop the briefing, so the parent write is not a separate await
        # in _finish. register's parent write is caught+logged (terminal-state label).
        await self.registry.register(rec, fx, log_label="the terminal state")
        if (not rec.answered and status in ("done", "failed") and self.limits.health_checks
                and rec.agent != HEALTHCHECK_AGENT and not rec.health_check_of):
            try:
                await self.request_health_check(rec, fx, "ended without an answer")
            except Exception:
                log.exception("subagents: health check for %s could not start", rec.run_id)
        # Always enqueue: the ledger holds it while a health check runs, and releases it after.
        self.delivery.enqueue(rec, "done")

    async def _agent_prompt(self, rec: RunRecord, fx) -> str:
        try:
            agent = find_agent(await fx.load_agents(), rec.model_id)
            return agent.system_prompt if agent else ""
        except Exception:
            return ""

    # --- health checks ----------------------------------------------------

    async def request_health_check(self, target: RunRecord, fx, trigger: str) -> bool:
        if target.agent == HEALTHCHECK_AGENT or target.health_check_of:
            return False
        existing = self.runs.get(target.health_check_run or "")
        if existing is not None and existing.status == "running":
            return True
        if target.run_id in self.hc_in_flight:
            return True
        self.hc_in_flight.add(target.run_id)
        try:
            excerpt = transcript_excerpt(await ChildSession(target, fx).transcript_tail())
            user = {"id": target.owner_user_id}
            hc = await self.spawn(fx, DelegationRequest(
                agent_name=HEALTHCHECK_AGENT,
                task=build_healthcheck_task(target, trigger, excerpt),
                context="", model="",
                parent_chat_id=target.parent_chat_id,
                parent_message_id=target.parent_message_id,
                # Merge, don't replace: a truthy snapshot overwrites the parent's wake
                # context in Runtime.snapshots, which the next briefing wake would use.
                snapshot={**(self.snapshots.get(target.parent_chat_id) or {}), "terminal_id": target.terminal_id},
                system_origin=target.run_id,
            ), user)
            if isinstance(hc, DelegationRefused):
                return False
            target.health_check_run = hc.run_id
            await self.registry.register(target, fx)
            return True
        finally:
            self.hc_in_flight.discard(target.run_id)

    # --- control actions ---------------------------------------------------

    async def report(self, rec: RunRecord, fx, message: str) -> None:
        rec.reports.append({"at": self.clock(), "message": message})
        rec.last_activity_at = self.clock()
        await self.registry.register(rec, fx)
        self.delivery.enqueue(rec, "report", len(rec.reports) - 1)

    async def message(self, rec: RunRecord, fx, text: str) -> str:
        async with self.lock(f"run:{rec.run_id}"):
            if rec.status != "running":
                return f"{rec.run_id} is {rec.status}; nothing to deliver to."
            rec.inbox.append(text)
            ev = self.wakeups.get(rec.run_id)
            if ev is not None:
                ev.set()  # a run waiting on its own sub-runs takes the message now
            await self.registry.register(rec, fx)
            return f"Queued for {rec.run_id}; it is delivered as its next turn when the current one ends."

    async def cancel(self, rec: RunRecord, fx) -> str:
        async with self.lock(f"run:{rec.run_id}"):
            if not await self.registry.transition(rec.run_id, "cancelled", cause="cancelled by caller", fx=fx, log_label="the cancellation"):
                return f"{rec.run_id} is already {rec.status}."

            await fx.stop_child(rec.child_chat_id)
            task = self.tasks.get(rec.run_id)
            if task is not None and not task.done():
                task.cancel()
            if rec.health_check_of:
                self.delivery.enqueue(rec, "done")  # releases its target
            else:
                self.delivery.mark_briefed([rec.run_id])  # the caller cancelled it: nothing to tell; prunable
            return f"Cancelled {rec.run_id}. Its session keeps what it produced: {session_link(rec)}"

    async def interrupt(self, rec: RunRecord, fx, text: str) -> str:
        async with self.lock(f"run:{rec.run_id}"):
            if rec.status != "running":
                return f"{rec.run_id} is already {rec.status}; nothing to interrupt."
            agent = find_agent(await fx.load_agents(), rec.model_id)
            if agent is None:
                # The cached roster may predate an install or a rename: re-read once.
                agent = find_agent(await fx.load_agents(force=True), rec.model_id)
            if agent is None:
                return f"agent {rec.model_id} no longer exists."
            if rec.status != "running":  # it finished while we loaded the agent list
                return f"{rec.run_id} is already {rec.status}; nothing to interrupt."
            rec.cause = "interrupted"
            self.registry.begin_launch(rec.run_id)  # between tasks: not an orphan
            try:
                await fx.stop_child(rec.child_chat_id)
                task = self.tasks.get(rec.run_id)
                if task is not None and not task.done():
                    task.cancel()
                deadline = self.clock() + self.limits.interrupt_timeout_seconds
                while await fx.is_active(rec.child_chat_id):
                    if self.clock() >= deadline:
                        rec.error = f"interrupt: the subagent did not stop within {self.limits.interrupt_timeout_seconds}s"
                        await self._finish(rec, fx, "failed", cause="interrupt-timeout", last_truncated=False)
                        return (f"{rec.run_id} did not stop within {self.limits.interrupt_timeout_seconds}s, so its work was "
                                f"ended (failed, interrupt-timeout) and the new instructions were not sent. Spawn a fresh "
                                f"subagent with them; its session is {session_link(rec)}.")
                    await asyncio.sleep(0.25)
                if rec.status != "running":
                    return f"{rec.run_id} finished ({rec.status}) before the interrupt landed."
                rec.cause = None
                rec.nudges = rec.continuations = 0
                session = ChildSession(rec, fx)
                messages = await session.append(f"Interrupted by the agent that delegated to you. New instructions:\n{text}",
                                                rec.fallback_chain[rec.model_index])
                self.tasks[rec.run_id] = await fx.start_task(rec.child_chat_id, self._drive(rec, agent, fx, session, messages))
            finally:
                self.registry.end_launch(rec.run_id)
            await self.registry.register(rec, fx)
            return f"Interrupted {rec.run_id} and sent the new instructions; it keeps its session and will brief you when done."


    # --- liveness ----------------------------------------------------------

    def ensure_liveness(self) -> None:
        if self.liveness_task is None or self.liveness_task.done():
            try:
                self.liveness_task = asyncio.ensure_future(self._liveness_loop())
            except RuntimeError:
                self.liveness_task = None

    async def _liveness_loop(self) -> None:
        while True:
            await asyncio.sleep(self.limits.liveness_seconds)
            await self.tick()
            if not any(r.status == "running" for r in self.runs.values()) and self.delivery.idle():
                return  # restarted lazily by the next spawn/query

    async def tick(self) -> None:
        if self.ticking:
            return
        self.ticking = True
        try:
            now = self.clock()
            for rec in list(self.runs.values()):
                fx = self.effects.get(rec.run_id) or next(iter(self.effects.values()), None)
                if fx is None or rec.status != "running" or self.registry.is_launching(rec.run_id):
                    continue
                task = self.tasks.get(rec.run_id)
                if task is None or task.done():
                    if await self._alive_elsewhere(rec, fx):
                        continue
                    # Persisted as running, but nothing drives it (server restart, or its task ended).
                    rec.error = rec.error or "the server restarted (or the run's task ended) while it was running"
                    await self._finish(rec, fx, "failed", cause="orphaned", last_truncated=False)
                    continue
                idle = now - rec.last_activity_at
                # A health check is one short diagnosis. Bound its whole runtime (not its idleness: a hung model
                # call looks busy), so a hung check cannot hold its target's briefing forever.
                if rec.health_check_of and now - rec.started_at >= 2 * self.limits.stall_seconds:
                    # A hung health check would hold its target's briefing forever; cancelling releases it.
                    await self.cancel(rec, fx)
                    continue
                if (not rec.stall_checked and self.limits.health_checks and not self.awaiting_children(rec)
                        and idle >= self.limits.stall_seconds and not await fx.is_active(rec.child_chat_id)):
                    rec.stall_checked = True
                    await self.request_health_check(rec, fx, f"no activity for {fmt_duration(idle)}")
            await self.delivery.tick()
            self.prune()
        finally:
            self.ticking = False

    def prune(self) -> None:
        """Drop process-local state for runs that are finished and briefed (the record stays on disk)."""
        for run_id, rec in list(self.runs.items()):
            if rec.status in TERMINAL and self.delivery.settled(run_id) and \
                    not any(r.status == "running" and r.health_check_of == run_id for r in self.runs.values()):
                self.registry.forget(run_id)
                self.wakeups.pop(run_id, None)
        # The parent index entry is deliberately kept: the panel reads a run's terminal status
        # from it, and a poll that lands after the entry is gone keeps showing "running" forever.
        # Entries are small and RunRegistry.prune() caps them on every write.

    async def _alive_elsewhere(self, rec: RunRecord, fx) -> bool:
        """Under Redis, Open WebUI's task registry spans server workers: a run another worker drives is not
        an orphan of this one."""
        try:
            return await fx.is_active(rec.child_chat_id)
        except Exception:
            return False

    async def startup_sweep(self, fx) -> None:
        """Once per process: runs persisted as running that this process never started are orphans of a
        restart. Reconciling them here (rather than on the next query) is what wakes their parents."""
        if self.swept:
            return
        self.swept = True
        try:
            chats = await fx.running_child_chats()
        except Exception:
            log.exception("subagents: startup sweep could not list running runs")
            return

        orphans = []
        for chat in chats:
            rec = RunRecord.from_json((chat.meta or {}).get(RunRegistry.RECORD_KEY) or {})
            if rec is None or rec.run_id in self.tasks or rec.child_chat_id != chat.id or rec.owner_user_id != chat.user_id:
                continue
            if await self._alive_elsewhere(rec, fx):
                continue
            self.runs.setdefault(rec.run_id, rec)
            orphans.append(self.runs[rec.run_id])
        await self.reconcile_orphans(orphans, fx)

    def schedule_startup_sweep(self, fx) -> None:
        """Start startup_sweep() in the background, once per process.

        A user's first `subagent` call on a freshly started server is not the place to await a
        scan of every internal chat: that query used to sit inside their tool round-trip. The
        task is retained on the Runtime so nothing may garbage-collect it mid-flight.
        """
        if self.swept or (self.sweep_task is not None and not self.sweep_task.done()):
            return
        try:
            self.sweep_task = asyncio.ensure_future(self.startup_sweep(fx))
        except RuntimeError:  # no running loop (unit tests call startup_sweep directly)
            self.sweep_task = None
            return

        def _done(task: asyncio.Task) -> None:
            self.sweep_task = None
            if task.cancelled():
                return
            error = task.exception()  # consumed: no "Task exception was never retrieved"
            if error is not None:
                log.warning("subagents: startup sweep failed", exc_info=error)
        self.sweep_task.add_done_callback(_done)


    async def reconcile_orphans(self, records: list[RunRecord], fx) -> None:
        """Called when a query rehydrates runs from disk: running records with no task here are orphans."""
        for rec in records:
            if rec.status == "running" and rec.run_id not in self.tasks and not self.registry.is_launching(rec.run_id) \
                    and not await self._alive_elsewhere(rec, fx):
                self.effects.setdefault(rec.run_id, fx)
                rec.error = rec.error or "the server restarted while this run was in progress"
                await self._finish(rec, fx, "failed", cause="orphaned", last_truncated=False)


def _source_version() -> str:
    """Identity of this file's code. Open WebUI execs the tool from a temp file and sets __file__ to it."""
    import hashlib
    try:
        with open(__file__, "rb") as fh:
            return "rt-" + hashlib.sha256(fh.read()).hexdigest()[:16]
    except Exception:
        return "rt-" + str(id(Runtime))


Runtime.VERSION = _source_version()
# The per-generation state: the four names a reload must NOT adopt because
# they are process-local (the clock, the limits, the tick flag, the liveness
# loop). Everything else on the old runtime is adopted by reference — except
# `registry` and `delivery`, which are deliberately NOT adopted as objects
# (stale class: their methods belong to the old generation) while their tables
# are, carried into this generation's rebuild (see _runtime). The carried Ledger
# instance is still an old-generation object, so a Ledger.__init__ shape change
# needs a process restart; callbacks registered by the old generation stay
# bound to the old object and write into the same carried dicts — the
# bounded-hazard note in _runtime() is the record of what that can do.
# A deny-list, not an enumerated allow-list, because a 17th table added in a
# future commit is adopted automatically, with nothing to update. The trade-off
# is the other direction: a NEW per-generation name must be added here, or the
# adoption silently carries a stale one instead of failing. (The measured
# "'Runtime' object has no attribute 'swept'" crash was the opposite failure:
# a reload kept the OLD object and new code hit a name the old instance lacks —
# which is why the VERSION check at the top of _runtime() yields a fresh
# runtime, not the old one.)
_PER_GENERATION_STATE = frozenset({"clock", "limits", "ticking", "liveness_task"})
# The read-only @property names that delegate to the registry's tables: not settable,
# so the adoption loop skips them; the registry's tables are carried separately (below).
_REGISTRY_DELEGATIONS = frozenset({"runs", "tasks", "effects", "locks", "launching"})
# The read-only @property names that delegate to the delivery's tables: not
# settable, so the adoption loop skips them; the delivery's tables are carried
# separately (below).
_DELIVERY_DELEGATIONS = frozenset({"ledger", "flush_tasks", "wake_tasks", "wake_again", "wake_failures", "pending_wakes"})


def _runtime() -> Runtime:
    """One runtime per server process, kept in sys.modules so live runs survive a tool reload.

    Open WebUI re-execs this file whenever the tool is saved. A reload with different code must not
    keep the old object (its methods are stale — measured: "'Runtime' object has no attribute
    'swept'"), but it must not drop it either: the old runtime's runs are still executing, and a fresh
    runtime that did not know them would fail them as orphans. So the new runtime adopts the old one's
    state containers by reference — in-flight turns finish in the old code and write into the same
    records, ledger and locks — and the old liveness loop is stopped (an old wake
    callback can still restart a second one on the stale runtime — see the hazard
    note below)."""
    reg = shared_registry()
    old = getattr(reg, "runtime", None)
    if old is not None and getattr(old, "VERSION", None) == Runtime.VERSION:
        return old
    rt = Runtime()
    if old is not None:
        # Structural adoption: every attribute on the old runtime except the
        # per-generation state is adopted by reference. A 17th table added in a
        # future commit is adopted automatically — no enumeration to update.
        for name, value in vars(old).items():
            if name not in _PER_GENERATION_STATE and name not in _REGISTRY_DELEGATIONS \
                    and name not in _DELIVERY_DELEGATIONS and name != "registry" \
                    and name != "delivery":
                setattr(rt, name, value)
        old_registry = getattr(old, "registry", None)
        if old_registry is None:
            # A runtime built before the registry landed keeps the five tables as plain
            # attributes; bridge them into the new registry by reference so in-flight turns
            # finish in the old code and write into the containers the new code reads.
            rt.registry.adopt_tables(old.runs, old.tasks, old.effects, old.locks, old.launching)
        else:
            # The registry object itself is NOT adopted: it is an instance of the OLD
            # generation's class, so its methods are stale (an old register() that does not
            # allocate run ids would break this generation's spawn). The new runtime keeps
            # its own new-class registry and takes the old one's tables by reference —
            # structurally, so a table added to the registry later is carried too.
            # The ledger, the Effects instances in the tables, and the RunRecords are
            # carried the same way: old-generation objects in this generation's code.
            # In-flight coroutines calling their own old methods is the designed half,
            # mostly safe: any old-generation callback (a wake done-callback, a
            # flush-failure path) can restart a second liveness loop on the stale
            # runtime, and the two loops
            # then tick the shared tables at once — the shared locks, hc_in_flight
            # and stall_checked flags bound the duplication (an extra wake round is
            # possible), and a process restart is the clean fix. The other hazard
            # is a shape change: a field added to RunRecord or Ledger.__init__ is
            # absent on a carried instance, so new code hits AttributeError on live
            # state. ADR-0002 covers why adoption exists; this comment is the
            # record of its hazards.
            for name, value in vars(old_registry).items():
                if name != "_rt":
                    setattr(rt.registry, name, value)
        old_delivery = getattr(old, "delivery", None)
        if old_delivery is None:
            # A runtime built before the delivery landed keeps the six tables as plain
            # attributes; bridge them into the new delivery by reference so in-flight
            # briefings and wakes finish in the old code and write into the containers
            # the new code reads.
            # Only wake_tasks and wake_again have ever been absent: the
            # wake-retry work (8d10c2e) added those two, while ledger, flush_tasks,
            # wake_failures and pending_wakes date to the first commit — so those
            # four are read unconditionally (a renamed or dropped table must fail
            # loudly, not be silently replaced by an empty one), and the two get
            # the same empty defaults a fresh Delivery.__init__ gives them, so a
            # direct live reload from a pre-wake-retry generation cannot raise
            # AttributeError here and fail every tool call until a restart.
            rt.delivery.adopt_tables(old.ledger, old.flush_tasks,
                                     getattr(old, "wake_tasks", {}),
                                     getattr(old, "wake_again", set()),
                                     old.wake_failures, old.pending_wakes)
        else:
            # The delivery object itself is NOT adopted: it is an instance of the OLD
            # generation's class, so its methods are stale — the new runtime keeps its
            # own new-class delivery and takes the old one's tables by reference,
            # structurally, so a table added to the delivery later is carried too.
            for name, value in vars(old_delivery).items():
                if name != "_rt":
                    setattr(rt.delivery, name, value)
        task = getattr(old, "liveness_task", None)
        if task is not None and not task.done():
            task.cancel()
    reg.runtime = rt
    return rt


# ---------------------------------------------------------------------------
# 5. Tool surface
# ---------------------------------------------------------------------------

PANEL_MARKER = f"id='{PANEL_DATA_ID}'"


def is_panel_embed(embed) -> bool:
    return isinstance(embed, str) and PANEL_MARKER in embed


async def _existing_foreign_embeds(fx, chat_id: Optional[str], message_id: Optional[str]) -> list:
    """Embeds already on the message that are not a subagent panel (best effort)."""
    if not chat_id or not message_id:
        return []
    try:
        existing = await fx.message_embeds(chat_id, message_id)
    except Exception:
        return []
    return [e for e in existing if not is_panel_embed(e)] if isinstance(existing, list) else []


class Tools:
    class Valves(BaseModel):
        max_concurrent: int = Field(
            default=6,
            description="Running subagents allowed per server process (-1 = unlimited). Budget it against the "
                        "database pool, not against CPU: Open WebUI runs ONE worker with an async pool of "
                        "DATABASE_POOL_SIZE (5) + DATABASE_POOL_MAX_OVERFLOW (10) connections and a 30 s "
                        "checkout timeout, and every run does bursty DB work (spawn writes, per-turn saves, "
                        "briefing posts, panel polls) that shares it. 6 runs leave the pool's baseline for "
                        "interactive requests; raise this only with the pool. Measured: 4 background runs cost "
                        "8-10% CPU and 7 ms local latency, so the freeze is connection and event-loop queuing, "
                        "not the agents themselves.")
        max_iterations: int = Field(default=30, description="Tool-call iterations allowed within one subagent turn.")
        max_turns: int = Field(default=12, description="Turns per run (inbox messages, nudge, continuations, interrupts all count).")
        max_output: int = Field(default=30_000, description="Characters of a result copied into briefings and tool returns (the session keeps everything).")
        liveness_seconds: int = Field(default=60, description="Seconds between liveness checks (stall + orphan detection, retrying failed notices).")
        stall_seconds: int = Field(default=600, description="A run idle this long without finishing gets a health check.")
        interrupt_timeout_seconds: int = Field(default=30, description="How long `interrupt` waits for the subagent to go idle.")
        panel_refresh_seconds: int = Field(default=8, description="Live panel refresh interval (needs iframe same-origin). "
                           "One request per tick, for the parent chat only; the browser clamps this to at least 3 s "
                           "and backs off to 60 s on HTTP errors.")
        health_checks: bool = Field(default=True, description="Diagnose stalled or answerless runs with the healthcheck agent.")
        show_panel: bool = Field(default=True, description="Show the inline subagent panel when a run is spawned.")
        default_terminal: str = Field(default="", description="terminal_server connection id (Admin Panel -> Terminals) attached to subagent runs when the parent chat's terminal is absent or unusable. The connection must be enabled, exposed for chat, and accessible to each run's owner, otherwise the id is skipped silently. Subagents get their own session on the terminal server, not the parent's live shell.")

    def __init__(self):
        self.valves = self.Valves()

    async def _rt_for(self, request) -> tuple[Runtime, "OpenWebUIEffects"]:
        rt = self._rt()
        fx = OpenWebUIEffects(request)
        # The sweep lists every internal chat and reconciles orphans. It must happen after a
        # restart, but not inside the user's tool call: schedule it once and keep the reference
        # (rt.swept still makes it once per process, and a reload adopts sweep_task).
        rt.schedule_startup_sweep(fx)
        return rt, fx

    def _rt(self) -> Runtime:
        rt = _runtime()
        v = self.valves
        rt.limits = Limits(v.max_concurrent, v.max_iterations, v.max_turns, v.max_output, v.liveness_seconds,
                           v.stall_seconds, v.interrupt_timeout_seconds, v.panel_refresh_seconds, v.health_checks,
                           default_terminal=v.default_terminal)
        return rt

    @staticmethod
    def _snapshot(meta: dict) -> dict:
        return {
            "model_id": meta.get("model_id") or (meta.get("model") or {}).get("id"),
            "session_id": meta.get("session_id"), "tool_ids": list(meta.get("tool_ids") or []),
            "skill_ids": list(meta.get("skill_ids") or []), "chat_context": copy.deepcopy(meta.get("chat_context")),
            "filter_ids": list(meta.get("filter_ids") or []), "terminal_id": meta.get("terminal_id"),
            "features": copy.deepcopy(meta.get("features") or {}), "variables": copy.deepcopy(meta.get("variables") or {}),
        }

    @staticmethod
    def refusal_text(refused: DelegationRefused) -> str:
        """The model-facing sentence for a refused delegation: the one home of this prose
        (Runtime returns only the code and its data)."""
        r, d = refused.reason, refused.detail
        if r == "empty-task":
            return "Error: task must not be empty — and it must be self-contained: the subagent sees no conversation."
        if r == "no-chat":
            return "Error: a saved chat and a signed-in user are required."
        if r == "temporary-chat":
            return "Error: subagents need a saved chat (not a temporary chat or channel)."
        if r == "unknown-agent":
            names = ", ".join(refused.names) or "(none — run install.py)"
            return f'Error: Unknown agent "{d}". Available agents: {names}.'
        if r == "healthcheck":
            return "Error: the healthcheck agent is spawned automatically; it cannot be delegated to by hand."
        if r == "lineage":
            names = ", ".join(refused.names) or "none"
            return f"Error: {d} Agents you may call: {names}."
        if r == "capacity":
            return f"Error: subagent capacity reached ({d} running). Wait for a briefing, or cancel one."
        return f"Error: failed to launch the subagent: {d}"

    async def _panel(self, rt: Runtime, runs: list[RunRecord], parent_chat_id: str, emitter, scope=None,
                     message_id: Optional[str] = None, fx=None) -> Optional[str]:
        page = render_viewer_html(runs, parent_chat_id, rt.clock(), refresh_seconds=rt.limits.panel_refresh_seconds, scope=scope)
        if emitter:
            # Open WebUI appends embeds unless replace=True, which stacked one panel per tool call on the message.
            # Replace, but keep embeds other tools put on the same message (order matches OWUI's own prepend).
            others = await _existing_foreign_embeds(fx, parent_chat_id, message_id) if fx else []
            await emitter({"type": "embeds", "data": {"embeds": [page, *others], "replace": True}})
            return None
        return page

    async def subagent(
        self,
        agent: str,
        task: str,
        context: str = "",
        model: str = "",
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __chat_id__: str = None,
        __message_id__: str = None,
        __event_emitter__=None,
    ) -> str:
        """
        Delegate a self-contained task to a specialised subagent. It runs in the background in its own chat
        session (the user can open it), and you get a run id back at once — NOT the answer.
        There is no blocking wait: finish your turn after delegating (do any other work first). When the
        subagent reports or finishes you are woken automatically with a briefing that carries its answer.
        Never poll subagent_tasks waiting for it. You may delegate to several agents in one turn; their
        completions arrive together in one briefing.
        :param agent: Agent name, e.g. "researcher", "worker", "reviewer" (unknown names list the available agents)
        :param task: The task, self-contained: the subagent cannot see this conversation. Include every fact, constraint and definition it needs.
        :param context: Optional extra context (decisions so far, data, excerpts) appended under "## Context".
        :param model: Optional model id to run this agent on instead of its preset (disables its fallbacks).
        :return: The run id and a link to its session, or an error explaining what to fix.
        """
        if __request__ is None:
            return "Error: request context not available."
        rt, fx = await self._rt_for(__request__)
        meta = __metadata__ or {}
        request = DelegationRequest(
            agent_name=agent, task=task, context=context, model=model,
            parent_chat_id=__chat_id__ or meta.get("chat_id") or "",
            parent_message_id=__message_id__, snapshot=self._snapshot(meta))
        rec = await rt.spawn(fx, request, __user__ or {})
        if isinstance(rec, DelegationRefused):
            return self.refusal_text(rec)
        if self.valves.show_panel:
            try:
                runs = await rt.load_parent_runs(rec.parent_chat_id, rec.owner_user_id, fx)
                # One panel per message, updated in place: every run this message spawned, plus others still running.
                mine = [r for r in runs if r.run_id == rec.run_id or r.status == "running"
                        or (__message_id__ and r.parent_message_id == __message_id__)]
                await self._panel(rt, mine, rec.parent_chat_id, __event_emitter__, message_id=__message_id__, fx=fx,
                                  scope=[r.run_id for r in mine])  # scope keeps the live refresh to these runs
            except Exception:
                pass
        return json.dumps({
            "status": "dispatched", "run_id": rec.run_id, "agent": rec.agent, "session": session_link(rec),
            "note": f"{rec.agent} is working on it in the background. Do NOT wait or poll: end your turn now "
                    "(after any other independent work). You will be woken with a briefing carrying its answer.",
        }, ensure_ascii=False)

    async def subagent_tasks(
        self,
        action: str,
        ids: list[str] = None,
        text: str = "",
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __chat_id__: str = None,
        __message_id__: str = None,
        __event_emitter__=None,
    ) -> str:
        """
        Inspect and steer subagent runs you delegated from this chat. None of these wait for a run to finish —
        you are woken with a briefing when runs report or finish, so never call this in a loop.
        Actions: "list" (all runs of this chat), "status" (is it still running), "result" (a finished run's answer
        and reports), "message" (queue an instruction for a running subagent; delivered after its current turn,
        without aborting it), "interrupt" (stop its current work and replace it with `text` as new instructions;
        it keeps its session), "cancel" (stop it for good), "view" (show the live panel of runs with links to
        open each session).
        :param action: One of list, status, result, message, interrupt, cancel, view.
        :param ids: Run ids (sub-xxxx). Required for status, result, message, interrupt and cancel.
        :param text: The instruction for "message", or the replacement prompt for "interrupt".
        :return: Text describing the runs or the outcome of the action.
        """
        if __request__ is None:
            return "Error: request context not available."
        rt, fx = await self._rt_for(__request__)
        user_id = (__user__ or {}).get("id") or ""
        parent = __chat_id__ or (__metadata__ or {}).get("chat_id") or ""
        action = (action or "").strip().lower()
        if action not in ("list", "status", "result", "message", "interrupt", "cancel", "view"):
            return 'Error: action must be one of list, status, result, message, interrupt, cancel, view.'
        runs = await rt.load_parent_runs(parent, user_id, fx)
        await rt.reconcile_orphans(runs, fx)
        rt.ensure_liveness()
        by_id = {r.run_id: r for r in runs}
        now = rt.clock()

        if action in ("list", "view") and not ids:
            if action == "view":
                page = await self._panel(rt, runs, parent, __event_emitter__, message_id=__message_id__, fx=fx)
                if page is not None:
                    from fastapi.responses import HTMLResponse
                    return HTMLResponse(content=page, headers={"Content-Disposition": "inline"})
                return f"Showing the panel for {len(runs)} run(s) of this chat." if runs else "No subagent runs in this chat yet."
            if not runs:
                return "No subagent runs in this chat."
            return "\n".join(f"{r.run_id}  {r.agent:<12} {r.status:<9} {fmt_duration((r.finished_at or now) - r.started_at):>7}  "
                             f"{session_link(r)}  {r.task[:80]!r}" for r in runs)

        ids = [str(i).strip() for i in (ids or []) if str(i).strip()]
        if not ids:
            return f'Error: action "{action}" needs at least one run id (see action "list").'
        unknown = [i for i in ids if i not in by_id]
        if unknown:
            return f"Error: unknown run id(s) for this chat: {', '.join(unknown)}. Known: {', '.join(by_id) or 'none'}."
        targets = [by_id[i] for i in ids]
        if action in ("message", "interrupt") and not (text or "").strip():
            return f'Error: action "{action}" needs a non-empty "text".'

        out = []
        for rec in targets:
            if action == "status":
                extra = f", {len(rec.inbox)} queued message(s)" if rec.inbox else ""
                rep = f", {len(rec.reports)} report(s)" if rec.reports else ""
                hc = f", health check {rec.health_check_run}" if rec.health_check_run else ""
                out.append(f"{rec.run_id} ({rec.agent}): {rec.status}, {fmt_duration((rec.finished_at or now) - rec.started_at)}"
                           f", turn {rec.turns}{extra}{rep}{hc} — {session_link(rec)}")
            elif action == "result":
                block = render_run_block(rec, rt.limits.max_output, now)
                if rec.status == "running":
                    block += "\n(still running — its answer arrives in a briefing when it finishes)"
                reports = [r for r in rec.reports if not r.get("system")]
                if reports:
                    block += "\n\nReports:\n" + "\n".join(f"- {clip(str(r['message']), 2000)}" for r in reports)
                out.append(block)
            elif action == "message":
                out.append(await rt.message(rec, fx, text.strip()))
            elif action == "interrupt":
                out.append(await rt.interrupt(rec, fx, text.strip()))
            elif action == "cancel":
                out.append(await rt.cancel(rec, fx))
        if action == "view":
            page = await self._panel(rt, targets, parent, __event_emitter__, scope=ids, message_id=__message_id__, fx=fx)
            if page is not None:
                from fastapi.responses import HTMLResponse
                return HTMLResponse(content=page, headers={"Content-Disposition": "inline"})
            return f"Showing the panel for {', '.join(ids)}."
        return "\n\n".join(out)

    async def subagent_report(
        self,
        message: str,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __chat_id__: str = None,
    ) -> str:
        """
        Subagents only: send an interim finding or a blocking question to the agent that delegated to you.
        You keep running afterwards — this does not end your task, and your final answer is still your last
        message. Do not use it for the final answer.
        :param message: The finding or question, self-contained.
        :return: Confirmation, or an error when this chat is not a subagent session.
        """
        if __request__ is None:
            return "Error: request context not available."
        if not (message or "").strip():
            return "Error: message must not be empty."
        rt, fx = await self._rt_for(__request__)
        _, mine = await rt.lineage_of(__chat_id__ or (__metadata__ or {}).get("chat_id") or "", fx)
        if mine is None or mine.owner_user_id != (__user__ or {}).get("id"):
            return "Error: subagent_report is only for subagents; this chat was not delegated to. Just answer the user."
        live = rt.runs.get(mine.run_id)
        if live is not None and (live.child_chat_id != mine.child_chat_id or live.owner_user_id != mine.owner_user_id):
            return "Error: subagent_report is only for subagents; this chat was not delegated to. Just answer the user."
        rec = live or mine
        rt.runs.setdefault(rec.run_id, rec)
        rt.effects.setdefault(rec.run_id, fx)
        if rec.status != "running":
            return f"Error: run {rec.run_id} is {rec.status}."
        await rt.report(rec, fx, message.strip())
        return "Reported. Keep working; your final message is still your answer."
