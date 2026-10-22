"""End-to-end plugin lifecycle test (Task 14).

All four plugin files are loaded the way Open WebUI execs them, and they share
one real ``SQLiteLedgerStore``. The host's replay functions are replaced by a
faithful pass-through, and the worker model by a scripted ``ChatAdapter``.
Every other part is production code: the Filter's inlet compaction and
preamble, the outlet's scheduling of ``run_cycle``, the Observer's parsing, the
ledger writes, the Tool's recall and memory-id lookup, the Action's memory
panel, and the Event's chat-deletion cleanup.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from open_webui_blackhole.host import HostReplay
from open_webui_blackhole.ledger import ChatState, SQLiteLedgerStore

ROOT = Path(__file__).resolve().parent.parent.parent
#: Logical plugin id -> source file at the repository root (plugins/ was flattened).
PLUGIN_FILENAMES = {"blackhole_filter": "filter.py", "blackhole_recall": "tool.py",
                    "blackhole_action": "action.py", "blackhole_event": "event.py"}
CHAT_ID = str(uuid.UUID(int=0xB1AC))
USER = {"id": "user-1", "name": "Tester", "email": "t@example.com", "role": "user"}
MODEL_ID = "provider/chat-model"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / PLUGIN_FILENAMES[name])
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _passthrough_replay() -> HostReplay:
    """Mirrors the host's replay for plain-text messages: it drops the bookkeeping keys."""

    def process(messages, reasoning_format=None, include_file_context=False):
        out = []
        for message in messages:
            clean = dict(message)
            for key in ("id", "output", "model", "contextSummary", "usage", "meta", "files"):
                clean.pop(key, None)
            out.append(clean)
        return out

    return HostReplay(
        process_messages_with_output=process,
        sanitize_tool_pairs=lambda messages: list(messages),
        get_reasoning_format=lambda model: None,
    )


class ScriptedObserver:
    """A ChatAdapter whose Observer reply cites the first source entry it is shown."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, model_id, messages, max_tokens, task):  # noqa: ARG002
        self.calls += 1
        prompt = "\n".join(str(m.get("content", "")) for m in messages)
        source = "#0" if "#0" in prompt else "#1"
        return json.dumps({
            "observations": [{
                "content": "The user is debugging the auth token refresh in src/auth.py.",
                "relevance": "high",
                "sourceEntryIds": [source],
            }],
            "complete": True,
        })


def _chain(turns: int) -> list[dict[str, Any]]:
    """A saved-chat DB chain whose user and assistant messages carry ids and timestamps."""
    chain: list[dict[str, Any]] = []
    for i in range(turns):
        role = "user" if i % 2 == 0 else "assistant"
        text = f"turn {i}: auth token refresh notes " + "x" * 900
        chain.append({"id": f"m{i}", "role": role, "content": text, "timestamp": 1_700_000_000 + i})
    return chain


async def _drain(module: ModuleType) -> None:
    for _ in range(50):
        pending = [task for task in module._TASKS if not task.done()]
        if not pending:
            return
        await asyncio.gather(*pending)


def test_complete_plugin_lifecycle(tmp_path):
    filter_mod = _load("blackhole_filter")
    recall_mod = _load("blackhole_recall")
    action_mod = _load("blackhole_action")
    event_mod = _load("blackhole_event")

    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    replay = _passthrough_replay()
    adapter = ScriptedObserver()

    flt = filter_mod.Filter()
    flt.valves = flt.Valves(compact_after_tokens=2000, observer_threshold_tokens=500)
    flt._store_factory = lambda: store
    flt._replay_factory = lambda: replay
    flt._adapter_factory = lambda app, user: adapter

    chain = _chain(32)
    meta = {"chat_id": CHAT_ID, "session_id": "s1", "message_id": "m31", "user_message_id": "m30"}
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(MODELS={MODEL_ID: {"id": MODEL_ID}})))

    async def scenario() -> None:
        # 1. Inlet: a long chat compacts; the system prompt stays first, and the raw body is untouched.
        inlet_messages = [{"role": "system", "content": "You are helpful."}] + [
            {"role": m["role"], "content": m["content"]} for m in chain
        ]
        body = {"model": MODEL_ID, "messages": inlet_messages}
        snapshot = copy.deepcopy(body)
        out = await flt.inlet(body, __user__=USER, __metadata__=meta, __model__={"id": MODEL_ID})
        assert out is not body and body == snapshot
        assert out["messages"][0] == {"role": "system", "content": "You are helpful."}
        assert "OPEN_WEBUI_BLACKHOLE_COMPACTION_V1" in out["messages"][1]["content"]
        assert len(out["messages"]) < len(inlet_messages)
        assert store.has_config()  # the Filter published the canonical config

        # 2. Outlet: schedules exactly one memory cycle, and the cycle writes the ledger.
        outlet_body = {"model": MODEL_ID, "messages": copy.deepcopy(chain), "chat_id": CHAT_ID,
                       "session_id": "s1", "id": "m31", "filter_ids": ["blackhole"]}
        outlet_snapshot = copy.deepcopy(outlet_body)
        returned = await flt.outlet(outlet_body, __user__=USER, __metadata__=meta,
                                    __model__={"id": MODEL_ID}, __request__=request)
        assert returned is outlet_body and outlet_body == outlet_snapshot
        await _drain(filter_mod)
        assert adapter.calls >= 1
        entries = store.list_entries(CHAT_ID)
        observations = [e for e in entries if e.kind == "observation"]
        assert observations, "run_cycle wrote no observation"
        assert store.get_state(CHAT_ID).last_observer_checkpoint is not None

        # 3. The next inlet carries the memory preamble right after the leading system run.
        out2 = await flt.inlet({"model": MODEL_ID, "messages": inlet_messages}, __user__=USER,
                               __metadata__=meta, __model__={"id": MODEL_ID})
        systems = [m for m in out2["messages"] if m["role"] == "system"]
        assert any("## Observations" in m["content"] and "src/auth.py" in m["content"] for m in systems)

        # 4. Recall: raw history is searchable, and the observation's id resolves.
        tool = recall_mod.Tools()
        tool._replay_factory = lambda: replay
        tool._store_factory = lambda: store

        async def load_map(chat_id, user):
            assert chat_id == CHAT_ID
            mapped = {}
            parent = None
            for message in chain:
                mapped[message["id"]] = {**message, "parentId": parent}
                parent = message["id"]
            return mapped

        tool._load_map = load_map
        recalled = json.loads(await tool.blackhole_recall(
            "refresh", __chat_id__=CHAT_ID, __user__=USER, __metadata__=meta, __model__={"id": MODEL_ID}))
        assert recalled["total"] > 0
        by_id = json.loads(await tool.blackhole_recall(
            observations[0].id, __chat_id__=CHAT_ID, __user__=USER, __metadata__=meta))
        assert by_id["total"] == 1

        # 5. Action: the Memory view panel shows the observation, and the action returns None.
        emitted: list[dict[str, Any]] = []

        async def emitter(event):
            emitted.append(event)

        action = action_mod.Action()
        action._store_factory = lambda: store
        result = await action.action({"chat_id": CHAT_ID, "id": "m31", "model": MODEL_ID},
                                     __id__="memory", __user__=USER, __event_emitter__=emitter)
        assert result is None
        assert emitted and emitted[0]["type"] == "embeds"
        assert observations[0].id in emitted[0]["data"]["embeds"][0]

        # 6. Event: chat deletion clears this chat's entries and state.
        ev = event_mod.Event()
        ev._store_factory = lambda: store
        await ev.event({"event": "chat.deleted", "subject": {"id": CHAT_ID, "type": "chat"}},
                       __event_name__="chat.deleted")
        assert store.list_entries(CHAT_ID) == []
        assert store.get_state(CHAT_ID) == ChatState.empty(CHAT_ID)

    asyncio.run(scenario())
