"""Tests for the Open WebUI Tool plugin ``blackhole_recall`` (Task 12).

The plugin file is loaded via ``importlib.util.spec_from_file_location``,
mirroring how Open WebUI execs it. The ``_load_map`` / ``_replay_factory`` /
``_store_factory`` seams are injected per test. The published-tool surface
tests replicate Open WebUI's ``get_functions_from_tool`` (dir() minus
underscore names minus classes) and its ``**kwargs``-becomes-required
behavior, without depending on the gitignored ``owui_extract`` folder.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

from open_webui_blackhole.host import HostReplay
from open_webui_blackhole.ledger import SQLiteLedgerStore
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.records import observation_entry
from open_webui_blackhole.ledger import make_entry_id

PLUGIN_PATH = Path(__file__).resolve().parent.parent.parent / "tool.py"

CHAT_ID = str(uuid.uuid4())
USER_ID = "test-user-1"
MODEL_ID = "provider/model"

# One content-bearing tool call: a full-file write with a path + content.
WRITE_ARGS = json.dumps(
    {"path": "src/auth.py", "content": "def login():\n    return secret_token"}
)


# ── Plugin loading ────────────────────────────────────────────────────────────


def _load_plugin(name: str = "blackhole_recall"):
    """Load the plugin file the way Open WebUI execs it."""
    spec = importlib.util.spec_from_file_location(name, PLUGIN_PATH)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Fixtures ──────────────────────────────────────────────────────────────────


def _make_replay() -> HostReplay:
    """A pass-through replay that expands an assistant ``output`` list into
    assistant(tool_calls) + tool + assistant(message), mirroring the real
    ``process_messages_with_output`` shape."""

    def pmo(messages, reasoning_format=None, include_file_context=False):
        result = []
        for msg in messages:
            output = msg.get("output")
            if msg.get("role") == "assistant" and isinstance(output, list) and output:
                for item in output:
                    itype = item.get("type") if isinstance(item, Mapping) else None
                    if itype == "function_call":
                        result.append(
                            {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc1",
                                        "type": "function",
                                        "function": {
                                            "name": item.get("name", "tool"),
                                            "arguments": item.get("arguments", "{}"),
                                        },
                                    }
                                ],
                            }
                        )
                    elif itype == "function_call_output":
                        result.append(
                            {"role": "tool", "content": item.get("content", ""), "tool_call_id": "tc1"}
                        )
                    else:
                        result.append({"role": "assistant", "content": item.get("content", "")})
            else:
                clean = {k: v for k, v in msg.items() if k != "id"}
                result.append(clean)
        return result

    return HostReplay(
        process_messages_with_output=pmo,
        sanitize_tool_pairs=lambda messages: list(messages),
        get_reasoning_format=lambda model: None,
    )


def _lineage_map() -> dict:
    """m1 -> m2(3-entry expansion) -> m3 -> m4. Transcript indices:
    #0 m1, #1 assistant(tool_calls), #2 tool result, #3 assistant,
    #4 m3, #5 m4."""
    return {
        "m1": {
            "id": "m1",
            "role": "user",
            "content": "Fix the auth module",
            "parentId": None,
            "timestamp": 100.0,
            "model": MODEL_ID,
        },
        "m2": {
            "id": "m2",
            "role": "assistant",
            "content": "",
            "output": [
                {"type": "function_call", "name": "write_file", "arguments": WRITE_ARGS, "content": "call"},
                {"type": "function_call_output", "content": "wrote src/auth.py", "tool_call_id": "tc1"},
                {"type": "message", "content": "Done fixing auth"},
            ],
            "parentId": "m1",
            "timestamp": 200.0,
            "model": MODEL_ID,
        },
        "m3": {
            "id": "m3",
            "role": "user",
            "content": "Now add the billing report",
            "parentId": "m2",
            "timestamp": 300.0,
            "model": MODEL_ID,
        },
        "m4": {
            "id": "m4",
            "role": "assistant",
            "content": "Sure, here is the billing report summary.",
            "parentId": "m3",
            "timestamp": 400.0,
            "model": MODEL_ID,
        },
    }


def _regenerate_map() -> dict:
    """m1 -> {m2a, m2b}; m2b -> m3 -> m4 (current). The regenerated sibling
    m2a carries unique text not on the current chain."""
    return {
        "m1": {
            "id": "m1",
            "role": "user",
            "content": "Kick off the shared prefix task",
            "timestamp": 100.0,
            "model": MODEL_ID,
        },
        "m2a": {
            "id": "m2a",
            "role": "assistant",
            "content": "First attempt at the auth fix, no retries.",
            "parentId": "m1",
            "timestamp": 200.0,
            "model": MODEL_ID,
        },
        "m2b": {
            "id": "m2b",
            "role": "assistant",
            "content": "Second attempt at the auth fix, with retries.",
            "parentId": "m1",
            "timestamp": 210.0,
            "model": MODEL_ID,
        },
        "m3": {
            "id": "m3",
            "role": "user",
            "content": "Now add the billing report",
            "parentId": "m2b",
            "timestamp": 300.0,
            "model": MODEL_ID,
        },
        "m4": {
            "id": "m4",
            "role": "assistant",
            "content": "Sure, here is the billing report.",
            "parentId": "m3",
            "timestamp": 400.0,
            "model": MODEL_ID,
        },
    }


def _two_branch_map() -> dict:
    """s1 -> {s2, s5(current)}; s2 -> {s3, s4}. Branches [s1,s2,s4] (ts 250)
    and [s1,s2,s3] (ts 300) share the prefix s1,s2; s4 is processed first."""
    return {
        "s1": {"id": "s1", "role": "user", "content": "start the shared prefix", "parentId": None, "timestamp": 100.0},
        "s2": {"id": "s2", "role": "assistant", "content": "shared midpoint marker", "parentId": "s1", "timestamp": 200.0},
        "s3": {"id": "s3", "role": "assistant", "content": "tail alpha content", "parentId": "s2", "timestamp": 300.0},
        "s4": {"id": "s4", "role": "assistant", "content": "tail beta content", "parentId": "s2", "timestamp": 250.0},
        "s5": {"id": "s5", "role": "assistant", "content": "current answer", "parentId": "s1", "timestamp": 400.0},
    }


class _FakeStore:
    """A LedgerStore stand-in whose list_entries can raise."""

    def __init__(self, entries, list_exc: Exception | None = None) -> None:
        self._entries = entries
        self._list_exc = list_exc

    def list_entries(self, chat_id: str) -> list:
        if self._list_exc is not None:
            raise self._list_exc
        return [e for e in self._entries if e.chat_id == chat_id]

    def read_config(self):
        from open_webui_blackhole.config import default_config

        return default_config()


def _make_tool(
    map_result: dict | None = None,
    *,
    replay: HostReplay | None = ...,
    store: Any = None,
    map_override: Any = None,
    replay_factory_override: Any = None,
    store_factory_override: Any = None,
):
    """Construct a Tools instance with injected seams. ``...`` means the
    production default for that seam is replaced by the test fixture."""
    module = _load_plugin()
    t = module.Tools()
    if replay_factory_override is not None:
        t._replay_factory = replay_factory_override
    else:
        t._replay_factory = lambda: replay if replay is not ... else _make_replay()
    if store_factory_override is not None:
        t._store_factory = store_factory_override
    else:
        t._store_factory = lambda: store
    if map_override is not None:
        t._load_map = map_override
    else:

        async def load_map(chat_id: str, user: Mapping[str, object] | None):
            load_map.calls.append(chat_id)
            return map_result

        load_map.calls = []  # type: ignore[attr-defined]
        t._load_map = load_map
    return t


def _metadata(leaf: str, user_leaf: str | None = None) -> dict:
    meta = {"chat_id": CHAT_ID, "message_id": leaf}
    if user_leaf is not None:
        meta["user_message_id"] = user_leaf
    return meta


def _call(t, query: str, **kwargs) -> dict:
    out = asyncio.run(t.blackhole_recall(query, **kwargs))
    assert isinstance(out, str), f"expected a str, got {type(out)}"
    return json.loads(out)


def _user() -> dict:
    return {"id": USER_ID, "name": "Test User", "email": "test@example.com"}


# ── Published-tool surface ────────────────────────────────────────────────────


def test_published_tool_surface_is_only_blackhole_recall():
    """Replicates Open WebUI's get_functions_from_tool over the instance."""
    module = _load_plugin()
    t = module.Tools()
    names = [
        n
        for n in dir(t)
        if callable(getattr(t, n)) and not n.startswith("_") and not inspect.isclass(getattr(t, n))
    ]
    assert names == ["blackhole_recall"]


def test_signature_has_no_var_keyword():
    """A **kwargs parameter becomes a REQUIRED 'kwargs' property in the
    model-facing schema, so the method must not have one."""
    sig = inspect.signature(_load_plugin().Tools.blackhole_recall)
    assert not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def test_non_dunder_params_and_defaults():
    sig = inspect.signature(_load_plugin().Tools.blackhole_recall)
    params = [n for n in sig.parameters if not n.startswith("__") and n != "self"]
    assert params == ["query", "page", "scope", "mode"]
    assert sig.parameters["query"].default is inspect.Parameter.empty
    assert sig.parameters["page"].default == 1
    assert sig.parameters["scope"].default == "lineage"
    assert sig.parameters["mode"].default == "hybrid"


def test_docstring_name_and_param_lines():
    doc = _load_plugin().Tools.blackhole_recall.__doc__
    assert "blackhole_recall" in doc
    for name in ("query", "page", "scope", "mode"):
        assert f":param {name}:" in doc


# ── Validation ────────────────────────────────────────────────────────────────


def _validation_case(call_kwargs: dict, extra: dict | None = None):
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, **call_kwargs, **({"__user__": _user(), "__metadata__": _metadata("m4")} if extra is None else extra))
    assert "error" in data
    assert t._load_map.calls == []  # type: ignore[attr-defined]
    return data


def test_validation_rejects_empty_query():
    _validation_case({"query": "   "})


def test_validation_rejects_page_zero():
    _validation_case({"query": "billing", "page": 0})


def test_validation_rejects_page_bool():
    _validation_case({"query": "billing", "page": True})


def test_validation_rejects_bad_scope():
    _validation_case({"query": "billing", "scope": "everything"})


def test_validation_rejects_bad_mode():
    _validation_case({"query": "billing", "mode": "everything"})


def test_validation_rejects_unsaved_chat():
    _validation_case({"query": "billing"}, extra={"__user__": _user(), "__metadata__": {"chat_id": "temporary:x"}, "__chat_id__": "temporary:x"})


def test_validation_rejects_missing_chat():
    _validation_case({"query": "billing"}, extra={"__user__": _user(), "__metadata__": {}})


# ── Lineage ───────────────────────────────────────────────────────────────────


def test_lineage_hybrid_hit_indices():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "summary", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["index"] == 5
    assert data["results"][0]["chat_id"] == CHAT_ID

    data = _call(t, "secret_token", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["index"] == 1


def test_lineage_indices_match_build_transcript_expansion():
    """The tool-using assistant expands into 3 entries, so #3 is the
    post-tool-call assistant text and #5 the last message."""
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "Done fixing auth", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["index"] == 3
    assert "wrote src/auth.py" not in data["results"][0]["summary"]
    data = _call(t, "summary", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["results"][0]["index"] == 5


def test_lineage_drilldown_text():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "#3:text", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["index"] == 3
    assert "Done fixing auth" in data["results"][0]["summary"]


def test_bare_n_routes_to_n_text():
    """A bare #N resolves as #N:text (the message body, paged)."""
    t = _make_tool(map_result=_lineage_map())
    bare = _call(t, "#3", __user__=_user(), __metadata__=_metadata("m4"))
    explicit = _call(t, "#3:text", __user__=_user(), __metadata__=_metadata("m4"))
    assert bare == explicit


def test_lineage_drilldown_path_on_tool_call():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "#1:auth.py", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["index"] == 1
    assert "def login():" in data["results"][0]["summary"]
    assert "secret_token" in data["results"][0]["summary"]


def test_lineage_touched_mode():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "anything", mode="touched", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["role"] == "touched"
    assert "src/auth.py" in data["results"][0]["summary"]
    assert "#1 (write_file)" in data["results"][0]["summary"]


def test_lineage_out_of_range_n_gives_not_found():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "#99:text", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 0
    assert "Entry #99 not found in session history." in data["message"]


# ── All scope ─────────────────────────────────────────────────────────────────


def test_all_finds_regenerated_sibling_with_branch_marker():
    """Text unique to the regenerated sibling is found only with
    scope='all', under the branch-marker chat_id."""
    t = _make_tool(map_result=_regenerate_map())
    data = _call(t, "First", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 0

    data = _call(t, "First", scope="all", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["chat_id"] == f"{CHAT_ID}@m2a"
    assert "First attempt at the auth fix, no retries." in data["results"][0]["summary"]


def test_lineage_never_returns_other_branch_text():
    t = _make_tool(map_result=_regenerate_map())
    data = _call(t, "First", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 0


def test_shared_prefix_indexed_once():
    """The shared prefix message appears once, under the bare chat_id."""
    t = _make_tool(map_result=_regenerate_map())
    data = _call(t, "Kick off", scope="all", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["chat_id"] == CHAT_ID
    assert data["results"][0]["index"] == 0


def test_drilldown_under_all_resolves_only_current_branch():
    """A #N that exists only in a branch transcript must not resolve, even
    with scope='all': drill-down is restricted to lineage entries."""
    m = _lineage_map()
    # A branch off m1 with a longer tail than the current chain. Branch
    # chain [m1, m2x, m2y, m2z, m2w]: m2z expands to 3 entries, so the
    # branch transcript has indices 0..6; the lineage chain has 0..5.
    m["m2x"] = {"id": "m2x", "role": "assistant", "content": "branch first", "parentId": "m1", "timestamp": 205.0}
    m["m2y"] = {"id": "m2y", "role": "user", "content": "branch second", "parentId": "m2x", "timestamp": 206.0}
    m["m2z"] = {
        "id": "m2z",
        "role": "assistant",
        "content": "",
        "output": [
            {"type": "function_call", "name": "write_file", "arguments": WRITE_ARGS, "content": "call"},
            {"type": "function_call_output", "content": "wrote src/auth.py", "tool_call_id": "tc1"},
            {"type": "message", "content": "branch done"},
        ],
        "parentId": "m2y",
        "timestamp": 207.0,
    }
    m["m2w"] = {"id": "m2w", "role": "assistant", "content": "branch final answer", "parentId": "m2z", "timestamp": 208.0}
    # #6 ("branch final answer") exists only in the branch transcript.
    t = _make_tool(map_result=m)
    data = _call(t, "#6:text", scope="all", __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 0
    assert "Entry #6 not found in session history." in data["message"]


def test_two_branches_share_their_prefix_once():
    """Two other branches that share a prefix index that prefix once, under
    the branch processed first (timestamp order)."""
    t = _make_tool(map_result=_two_branch_map())
    data = _call(t, "midpoint", scope="all", __user__=_user(), __metadata__=_metadata("s5"))
    assert data["total"] == 1
    assert data["results"][0]["chat_id"] == f"{CHAT_ID}@s4"

    data = _call(t, "alpha", scope="all", __user__=_user(), __metadata__=_metadata("s5"))
    assert data["total"] == 1
    assert data["results"][0]["chat_id"] == f"{CHAT_ID}@s3"

    data = _call(t, "beta", scope="all", __user__=_user(), __metadata__=_metadata("s5"))
    assert data["total"] == 1
    assert data["results"][0]["chat_id"] == f"{CHAT_ID}@s4"


# ── Current leaf ──────────────────────────────────────────────────────────────


def test_leaf_falls_back_to_user_message_id():
    t = _make_tool(map_result=_lineage_map())
    # message_id missing from the map; user_message_id present.
    data = _call(t, "summary", __user__=_user(), __metadata__={"chat_id": CHAT_ID, "message_id": "missing", "user_message_id": "m4"})
    assert data["total"] == 1
    assert data["results"][0]["index"] == 5


def test_leaf_missing_gives_error():
    t = _make_tool(map_result=_lineage_map())
    data = _call(t, "billing", __user__=_user(), __metadata__={"chat_id": CHAT_ID})
    assert data == {"error": "Current message not found in chat history."}


# ── Ledger id ─────────────────────────────────────────────────────────────────


def test_ledger_id_resolves_observation_case_insensitive(tmp_path: Path):
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    draft = ObservationDraft(
        id=make_entry_id("the observation text"),
        content="the observation text",
        relevance="low",
        source_entry_ids=("0",),
        timestamp="2026-01-01T00:00:00Z",
        token_count=5,
    )
    entry = observation_entry(draft, CHAT_ID, USER_ID, 1000.0)
    store.append_entry(entry)

    t = _make_tool(map_result=_lineage_map(), store=store)
    upper = entry.id.upper()
    assert upper != entry.id  # the id must actually exercise the case fold
    data = _call(t, upper, __user__=_user(), __metadata__=_metadata("m4"))
    assert data["total"] == 1
    assert data["results"][0]["memory_id"] == entry.id
    assert data["results"][0]["summary"] == "the observation text"
    assert data["results"][0]["source_entries"] == ["0"]


def test_ledger_id_no_store_gives_unavailable():
    t = _make_tool(map_result=_lineage_map(), store=None)
    data = _call(t, make_entry_id("some text"), __user__=_user(), __metadata__=_metadata("m4"))
    assert data == {"error": "Ledger unavailable."}


def test_ledger_list_entries_raises_gives_error():
    t = _make_tool(map_result=_lineage_map(), store=_FakeStore([], list_exc=RuntimeError("db down")))
    data = _call(t, make_entry_id("some text"), __user__=_user(), __metadata__=_metadata("m4"))
    assert "error" in data


# ── Access and availability ───────────────────────────────────────────────────


def test_access_none_gives_error_without_search():
    async def load_map(chat_id: str, user: Mapping[str, object] | None):
        load_map.calls.append(chat_id)  # type: ignore[attr-defined]
        return None

    load_map.calls = []  # type: ignore[attr-defined]
    t = _make_tool(map_result=None, map_override=load_map)
    data = _call(t, "billing", __user__=_user(), __metadata__=_metadata("m4"))
    assert data == {"error": "Chat not found or not accessible."}
    assert len(load_map.calls) == 1  # type: ignore[attr-defined]


def test_no_replay_gives_error():
    t = _make_tool(map_result=_lineage_map(), replay=None)
    data = _call(t, "billing", __user__=_user(), __metadata__=_metadata("m4"))
    assert data == {"error": "Recall is unavailable: Open WebUI host functions not found."}


# ── Failure injection ─────────────────────────────────────────────────────────


def test_load_map_raises_gives_error():
    async def boom(chat_id: str, user: Mapping[str, object] | None):
        raise RuntimeError("db down")

    t = _make_tool(map_result=_lineage_map(), map_override=boom)
    data = _call(t, "billing", __user__=_user(), __metadata__=_metadata("m4"))
    assert "error" in data


def test_replay_factory_raises_gives_error():
    def bad_factory():
        raise RuntimeError("replay down")

    t = _make_tool(map_result=_lineage_map(), replay_factory_override=bad_factory)
    data = _call(t, "billing", __user__=_user(), __metadata__=_metadata("m4"))
    assert "error" in data


# ── Core-missing guard ────────────────────────────────────────────────────────


def test_core_missing_guard():
    """With the core package absent, construction works and the call returns
    an error JSON."""
    saved = {}
    for key in list(sys.modules.keys()):
        if key == "open_webui_blackhole" or key.startswith("open_webui_blackhole."):
            saved[key] = sys.modules[key]
            del sys.modules[key]
    sys.modules["open_webui_blackhole"] = None
    try:
        module = _load_plugin("blackhole_recall_coreless")
        t = module.Tools()
        out = asyncio.run(t.blackhole_recall("billing", __user__=_user(), __metadata__=_metadata("m4")))
    finally:
        sys.modules.pop("open_webui_blackhole", None)
        for key, mod in saved.items():
            sys.modules[key] = mod
    assert isinstance(out, str)
    data = json.loads(out)
    assert "error" in data


# ── Envelope ──────────────────────────────────────────────────────────────────


def test_all_returns_are_json_strings():
    t = _make_tool(map_result=_lineage_map())
    kw = {"__user__": _user(), "__metadata__": _metadata("m4")}
    queries = [
        "billing",
        "#3:text",
        "#3",
        "#1:auth.py",
        "#99:text",
        "anything",
        "   ",
        "nope",
        make_entry_id("some text"),
    ]
    for query in queries:
        out = asyncio.run(t.blackhole_recall(query, **kw))
        assert isinstance(out, str)
        json.loads(out)
    for kwargs in ({"page": 0}, {"scope": "bad"}, {"mode": "bad"}, {"page": True}):
        out = asyncio.run(t.blackhole_recall("billing", **kw, **kwargs))
        assert isinstance(out, str)
        json.loads(out)
