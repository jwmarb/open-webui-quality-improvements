"""Tests for the shared host adapter (Task 11).

Pins:
- ``is_saved_chat_id``: empty/None/prefixed strings return False; a UUID returns True.
- ``build_transcript``: timestamp propagation, multi-output expansion, empty
  assistant drop, sanitize drop, leading system run removal, MESSAGE_REPLAY_KEYS
  filtering, input non-mutation, replay=None gives None, tag absence in output.
- A hand-written replay mimicking the real ``process_messages_with_output``
  shape to verify #N index alignment with ``compile_values``.
- Task 12 additions: ``message_chain`` (mirrors ``get_message_list``),
  ``branch_chains`` (current chain + other leaves), and
  ``load_accessible_messages_map`` (access-checked host chat loader).
"""

from __future__ import annotations

import asyncio
import copy
import sys
import types
import uuid

import pytest

from open_webui_blackhole.host import (
    MESSAGE_REPLAY_KEYS,
    HostReplay,
    branch_chains,
    build_transcript,
    is_saved_chat_id,
    load_accessible_messages_map,
    message_chain,
)
from open_webui_blackhole.compile import compile_values
from open_webui_blackhole.config import default_config

# ── is_saved_chat_id ──────────────────────────────────────────────────────────


def test_is_saved_chat_id_empty_string():
    assert is_saved_chat_id("") is False


def test_is_saved_chat_id_none():
    assert is_saved_chat_id(None) is False


def test_is_saved_chat_id_temporary_prefix():
    assert is_saved_chat_id("temporary:abc123") is False


def test_is_saved_chat_id_local_prefix():
    assert is_saved_chat_id("local:abc123") is False


def test_is_saved_chat_id_channel_prefix():
    assert is_saved_chat_id("channel:abc123") is False


def test_is_saved_chat_id_valid_uuid():
    assert is_saved_chat_id(str(uuid.uuid4())) is True


def test_is_saved_chat_id_non_string():
    assert is_saved_chat_id(42) is False


# ── build_transcript with a fake HostReplay ──────────────────────────────────


def _make_fake_replay(
    pmo_overrides: dict | None = None,
    sanitize_overrides: dict | None = None,
) -> HostReplay:
    """Build a fake HostReplay whose process_messages_with_output passes
    messages through unchanged (just strips the 'output' key like the real
    one does for simple content messages), and whose sanitize_tool_pairs
    passes through."""

    def process_messages_with_output(messages, reasoning_format=None, include_file_context=False):
        result = []
        for msg in messages:
            clean = dict(msg)
            clean.pop("id", None)
            clean.pop("output", None)
            clean.pop("model", None)
            clean.pop("contextSummary", None)
            clean.pop("usage", None)
            clean.pop("meta", None)
            clean.pop("files", None)
            result.append(clean)
        return result

    def sanitize_tool_pairs(messages):
        return list(messages)

    def get_reasoning_format(model):
        return None

    return HostReplay(
        process_messages_with_output=process_messages_with_output,
        sanitize_tool_pairs=sanitize_tool_pairs,
        get_reasoning_format=get_reasoning_format,
    )


def test_build_transcript_timestamp_propagation():
    """Each output entry carries the source message's timestamp."""
    replay = _make_fake_replay()
    messages = [
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0},
        {"id": "m2", "role": "assistant", "content": "hi", "timestamp": 2000.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    assert len(entries) == 2
    assert entries[0].timestamp == 1000.0
    assert entries[1].timestamp == 2000.0


def test_build_transcript_single_message_expanding_to_three():
    """A single assistant message with output items that expand to three
    entries all get the same timestamp."""

    def process_messages_with_output(messages, reasoning_format=None, include_file_context=False):
        # Simulate: one assistant message with output expands to 3 messages
        result = []
        for msg in messages:
            if msg.get("role") == "assistant" and msg.get("output"):
                result.append({"role": "assistant", "content": "thinking", "tool_calls": [...]})
                result.append({"role": "tool", "content": "result", "tool_call_id": "tc1"})
                result.append({"role": "assistant", "content": "final answer"})
            else:
                clean = dict(msg)
                clean.pop("id", None)
                clean.pop("output", None)
                clean.pop("model", None)
                clean.pop("contextSummary", None)
                clean.pop("usage", None)
                clean.pop("meta", None)
                clean.pop("files", None)
                result.append(clean)
        return result

    replay = HostReplay(
        process_messages_with_output=process_messages_with_output,
        sanitize_tool_pairs=lambda msgs: list(msgs),
        get_reasoning_format=lambda model: None,
    )
    messages = [
        {"id": "m1", "role": "user", "content": "do a thing", "timestamp": 500.0},
        {"id": "m2", "role": "assistant", "content": "", "output": ["a", "b", "c"], "timestamp": 600.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    assert len(entries) == 4  # user + 3 expanded
    # All three expanded entries share the source timestamp
    assert entries[1].timestamp == 600.0
    assert entries[2].timestamp == 600.0
    assert entries[3].timestamp == 600.0


def test_build_transcript_empty_assistant_dropped():
    """An assistant message with no content and no output is dropped before replay."""
    replay = _make_fake_replay()
    messages = [
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0},
        {"id": "m2", "role": "assistant", "content": "", "output": None, "timestamp": 2000.0},
        {"id": "m3", "role": "user", "content": "world", "timestamp": 3000.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    assert len(entries) == 2
    assert entries[0].message.get("content") == "hello"
    assert entries[1].message.get("content") == "world"


def test_build_transcript_sanitize_drop_closes_indices():
    """When sanitize_tool_pairs drops an item, indices close up."""

    def sanitize_drop_first(messages):
        # Drop the first message
        return list(messages[1:])

    replay = HostReplay(
        process_messages_with_output=lambda msgs, **kw: [dict(m) for m in msgs],
        sanitize_tool_pairs=sanitize_drop_first,
        get_reasoning_format=lambda model: None,
    )
    messages = [
        {"id": "m1", "role": "user", "content": "a", "timestamp": 100.0},
        {"id": "m2", "role": "assistant", "content": "b", "timestamp": 200.0},
        {"id": "m3", "role": "user", "content": "c", "timestamp": 300.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    assert len(entries) == 2
    assert entries[0].index == 0
    assert entries[1].index == 1


def test_build_transcript_leading_system_run_removed():
    """Leading system messages are excluded from the transcript."""
    replay = _make_fake_replay()
    messages = [
        {"id": "s1", "role": "system", "content": "You are helpful.", "timestamp": 10.0},
        {"id": "s2", "role": "system", "content": "Extra context.", "timestamp": 20.0},
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0},
        {"id": "m2", "role": "assistant", "content": "hi", "timestamp": 2000.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    assert len(entries) == 2
    assert entries[0].message.get("content") == "hello"
    assert entries[1].message.get("content") == "hi"


def test_build_transcript_only_replay_keys_reach_replay():
    """Only MESSAGE_REPLAY_KEYS are passed to process_messages_with_output."""
    seen_keys = []

    def spy_pmo(messages, reasoning_format=None, include_file_context=False):
        for msg in messages:
            seen_keys.extend(msg.keys())
        return [dict(m) for m in messages]

    replay = HostReplay(
        process_messages_with_output=spy_pmo,
        sanitize_tool_pairs=lambda msgs: list(msgs),
        get_reasoning_format=lambda model: None,
    )
    messages = [
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0, "extra_key": "should_not_appear"},
    ]
    build_transcript(messages, None, replay)
    assert "extra_key" not in seen_keys
    assert "timestamp" not in seen_keys
    for key in seen_keys:
        assert key in MESSAGE_REPLAY_KEYS


def test_build_transcript_input_not_mutated():
    """The input messages list and its dicts are not mutated."""
    replay = _make_fake_replay()
    messages = [
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0, "extra": "x"},
        {"id": "m2", "role": "assistant", "content": "hi", "timestamp": 2000.0, "extra": "y"},
    ]
    original = copy.deepcopy(messages)
    build_transcript(messages, None, replay)
    assert messages == original


def test_build_transcript_replay_none_gives_none():
    """When replay is None, build_transcript returns None."""
    messages = [{"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0}]
    assert build_transcript(messages, None, None) is None


def test_build_transcript_tag_absent_from_output():
    """The _blackhole_ts tag is stripped from the output message dicts."""
    replay = _make_fake_replay()
    messages = [
        {"id": "m1", "role": "user", "content": "hello", "timestamp": 1000.0},
    ]
    entries = build_transcript(messages, None, replay)
    assert entries is not None
    for entry in entries:
        assert "_blackhole_ts" not in entry.message


# ── Index alignment with compile_values ───────────────────────────────────────


def test_build_transcript_index_alignment_with_compile_values():
    """The #N indices from build_transcript match what compile_values would
    number for the equivalent inlet list.

    A hand-written replay mimics the real process_messages_with_output shape:
    an assistant output with function_call + function_call_output + message
    becomes assistant with tool_calls + role: tool + assistant.
    """

    def realistic_pmo(messages, reasoning_format=None, include_file_context=False):
        """Mimic the real process_messages_with_output for a simple case."""
        result = []
        for msg in messages:
            if msg.get("role") == "assistant" and msg.get("output"):
                output = msg["output"]
                # function_call item
                for item in output:
                    if item.get("type") == "function_call":
                        result.append({
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "tool", "arguments": "{}"}}],
                        })
                    elif item.get("type") == "function_call_output":
                        result.append({
                            "role": "tool",
                            "content": item.get("content", ""),
                            "tool_call_id": "tc1",
                        })
                    elif item.get("type") == "message":
                        result.append({
                            "role": "assistant",
                            "content": item.get("content", ""),
                        })
            else:
                clean = dict(msg)
                clean.pop("id", None)
                clean.pop("output", None)
                clean.pop("model", None)
                clean.pop("contextSummary", None)
                clean.pop("usage", None)
                clean.pop("meta", None)
                clean.pop("files", None)
                result.append(clean)
        return result

    replay = HostReplay(
        process_messages_with_output=realistic_pmo,
        sanitize_tool_pairs=lambda msgs: list(msgs),
        get_reasoning_format=lambda model: None,
    )

    # Outlet messages (from DB chain):
    # system, user, assistant(with output: function_call + function_call_output + message)
    outlet_messages = [
        {"id": "s1", "role": "system", "content": "You are helpful.", "timestamp": 10.0},
        {"id": "m1", "role": "user", "content": "Do a tool call", "timestamp": 100.0},
        {
            "id": "m2",
            "role": "assistant",
            "content": "",
            "output": [
                {"type": "function_call", "content": "call"},
                {"type": "function_call_output", "content": "result"},
                {"type": "message", "content": "Here is the answer."},
            ],
            "timestamp": 200.0,
        },
    ]

    entries = build_transcript(outlet_messages, None, replay)
    assert entries is not None
    # system dropped, user stays, assistant expands to 3
    assert len(entries) == 4
    assert entries[0].index == 0  # user
    assert entries[1].index == 1  # assistant with tool_calls
    assert entries[2].index == 2  # tool
    assert entries[3].index == 3  # assistant final

    # Now build the equivalent inlet list (what the host would pass to inlet):
    # system, user, assistant(tool_calls), tool, assistant
    inlet_messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Do a tool call"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "tool", "arguments": "{}"}}]},
        {"role": "tool", "content": "result", "tool_call_id": "tc1"},
        {"role": "assistant", "content": "Here is the answer."},
    ]

    # compile_values numbers the remainder after the leading system run:
    # user=#0, assistant(tool_calls)=#1, tool=#2, assistant=#3
    view = compile_values(inlet_messages, default_config().compaction, 128_000, force=True)
    # The block should reference #0 through #3 (or a subset)
    block = view.block
    assert "#0" in block  # user message
    assert "#1" in block or "#2" in block or "#3" in block


def test_build_transcript_strips_reasoning_details_from_other_models_output():
    """Mirrors process_chat_payload: output from a different model loses its
    model-bound reasoning_details before replay; same-model output keeps them."""
    seen: list[list[dict]] = []

    def process_messages_with_output(messages, reasoning_format=None, include_file_context=False):
        seen.append(copy.deepcopy(messages))
        return [{"role": m["role"], "content": m.get("content", "")} for m in messages]

    replay = HostReplay(
        process_messages_with_output=process_messages_with_output,
        sanitize_tool_pairs=lambda messages: list(messages),
        get_reasoning_format=lambda model: None,
    )
    item = {"type": "reasoning", "id": "r1", "reasoning_details": [{"secret": 1}]}
    messages = [
        {"id": "u", "role": "user", "content": "q", "timestamp": 1},
        {"id": "a1", "role": "assistant", "content": "x", "model": "other", "output": [dict(item)], "timestamp": 2},
        {"id": "a2", "role": "assistant", "content": "y", "model": "current", "output": [dict(item)], "timestamp": 3},
    ]
    snapshot = copy.deepcopy(messages)
    build_transcript(messages, {"id": "current"}, replay)
    assert "reasoning_details" not in seen[1][0]["output"][0]
    assert seen[2][0]["output"][0]["reasoning_details"] == [{"secret": 1}]
    assert messages == snapshot


# ── message_chain (Task 12) ───────────────────────────────────────────────────


def _linear_map() -> dict:
    return {
        "a": {"id": "a", "role": "user", "content": "one", "parentId": None, "timestamp": 1.0},
        "b": {"id": "b", "role": "assistant", "content": "two", "parentId": "a", "timestamp": 2.0},
        "c": {"id": "c", "role": "user", "content": "three", "parentId": "b", "timestamp": 3.0},
    }


def test_message_chain_linear_root_first():
    chain = message_chain(_linear_map(), "c")
    assert [m["id"] for m in chain] == ["a", "b", "c"]


def test_message_chain_single_leaf():
    chain = message_chain(_linear_map(), "a")
    assert [m["id"] for m in chain] == ["a"]


def test_message_chain_unknown_leaf():
    assert message_chain(_linear_map(), "zzz") == []


def test_message_chain_none_leaf():
    assert message_chain(_linear_map(), None) == []


def test_message_chain_empty_map():
    assert message_chain({}, "a") == []


def test_message_chain_cycle_terminates():
    m = {
        "a": {"id": "a", "parentId": "b", "timestamp": 1.0},
        "b": {"id": "b", "parentId": "a", "timestamp": 2.0},
    }
    chain = message_chain(m, "a")
    assert [x["id"] for x in chain] == ["b", "a"]


def test_message_chain_dangling_parent():
    m = {
        "a": {"id": "a", "parentId": "missing", "timestamp": 1.0},
        "b": {"id": "b", "parentId": "a", "timestamp": 2.0},
    }
    assert [x["id"] for x in message_chain(m, "b")] == ["a", "b"]


def test_message_chain_input_not_mutated():
    m = _linear_map()
    original = copy.deepcopy(m)
    message_chain(m, "c")
    assert m == original


# ── branch_chains (Task 12) ───────────────────────────────────────────────────


def _regenerate_map() -> dict:
    """m1 -> {m2a, m2b}; m2b -> m3. Current leaf m3; other leaf m2a."""
    return {
        "m1": {"id": "m1", "role": "user", "content": "q", "parentId": None, "timestamp": 10.0},
        "m2a": {"id": "m2a", "role": "assistant", "content": "attempt one", "parentId": "m1", "timestamp": 20.0},
        "m2b": {"id": "m2b", "role": "assistant", "content": "attempt two", "parentId": "m1", "timestamp": 30.0},
        "m3": {"id": "m3", "role": "user", "content": "next", "parentId": "m2b", "timestamp": 40.0},
    }


def test_branch_chains_regenerate_gives_one_other_leaf():
    current, others = branch_chains(_regenerate_map(), "m3")
    assert [x["id"] for x in current] == ["m1", "m2b", "m3"]
    assert [leaf for leaf, _ in others] == ["m2a"]
    assert [x["id"] for x in others[0][1]] == ["m1", "m2a"]


def test_branch_chains_mid_chat_edit_shared_prefix():
    """Editing m2 (replacing it with m2e) yields an other branch sharing m1."""
    m = {
        "m1": {"id": "m1", "role": "user", "content": "q", "parentId": None, "timestamp": 10.0},
        "m2": {"id": "m2", "role": "assistant", "content": "old answer", "parentId": "m1", "timestamp": 20.0},
        "m3": {"id": "m3", "role": "user", "content": "follow-up", "parentId": "m2", "timestamp": 30.0},
        "m2e": {"id": "m2e", "role": "assistant", "content": "edited answer", "parentId": "m1", "timestamp": 40.0},
        "m4": {"id": "m4", "role": "user", "content": "new follow-up", "parentId": "m2e", "timestamp": 50.0},
    }
    current, others = branch_chains(m, "m4")
    assert [x["id"] for x in current] == ["m1", "m2e", "m4"]
    assert [leaf for leaf, _ in others] == ["m3"]
    assert [x["id"] for x in others[0][1]] == ["m1", "m2", "m3"]


def test_branch_chains_leaves_ordered_by_timestamp():
    m = {
        "root": {"id": "root", "role": "user", "content": "r", "parentId": None, "timestamp": 1.0},
        "late": {"id": "late", "role": "assistant", "content": "L", "parentId": "root", "timestamp": 50.0},
        "early": {"id": "early", "role": "assistant", "content": "E", "parentId": "root", "timestamp": 20.0},
        "current": {"id": "current", "role": "assistant", "content": "C", "parentId": "root", "timestamp": 90.0},
    }
    _current, others = branch_chains(m, "current")
    assert [leaf for leaf, _ in others] == ["early", "late"]


def test_branch_chains_excludes_leaves_on_current_chain():
    """A sibling of an interior current-chain message is not itself on the
    current chain, so it stays an other leaf; the current leaf is excluded."""
    m = _regenerate_map()
    _current, others = branch_chains(m, "m2a")
    assert [x["id"] for x in _current] == ["m1", "m2a"]
    assert [leaf for leaf, _ in others] == ["m3"]


def test_branch_chains_none_leaf():
    current, others = branch_chains(_regenerate_map(), None)
    assert current == []
    # Every leaf is an "other" leaf, ordered by timestamp.
    assert [leaf for leaf, _ in others] == ["m2a", "m3"]


def test_branch_chains_empty_map():
    assert branch_chains({}, "m1") == ([], [])


# ── load_accessible_messages_map (Task 12) ────────────────────────────────────


def _hide_open_webui(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove any open_webui modules from sys.modules (restored by monkeypatch)."""
    for key in list(sys.modules):
        if key == "open_webui" or key.startswith("open_webui."):
            monkeypatch.delitem(sys.modules, key, raising=False)


def test_load_accessible_messages_map_no_host(monkeypatch: pytest.MonkeyPatch):
    """Without open_webui installed the loader gives None, not an exception."""
    _hide_open_webui(monkeypatch)
    out = asyncio.run(load_accessible_messages_map("chat1", {"id": "u1"}))
    assert out is None


def _install_fake_chats(
    monkeypatch: pytest.MonkeyPatch,
    *,
    map_result: object = None,
    access_result: object = "CHAT",
    access_exc: Exception | None = None,
    map_exc: Exception | None = None,
    user_model: object = "USER_MODEL",
) -> dict:
    """Fake open_webui.models.chats / .users in sys.modules; records calls."""
    seen: dict = {}

    class FakeUserModel:
        @classmethod
        def model_validate(cls, data: object) -> object:
            seen["validated"] = data
            return user_model

    class FakeChats:
        @classmethod
        async def get_accessible_chat_by_id(cls, chat_id: str, user: object, permission: str = "read", **kw: object) -> object:
            seen["chat_id"] = chat_id
            seen["user"] = user
            seen["permission"] = permission
            if access_exc is not None:
                raise access_exc
            return access_result

        @classmethod
        async def get_messages_map_by_chat_id(cls, chat_id: str) -> object:
            if map_exc is not None:
                raise map_exc
            return map_result

    monkeypatch.setitem(sys.modules, "open_webui", types.ModuleType("open_webui"))
    monkeypatch.setitem(sys.modules, "open_webui.models", types.ModuleType("open_webui.models"))
    monkeypatch.setitem(sys.modules, "open_webui.models.users", types.ModuleType("open_webui.models.users"))
    sys.modules["open_webui.models.users"].UserModel = FakeUserModel
    monkeypatch.setitem(sys.modules, "open_webui.models.chats", types.ModuleType("open_webui.models.chats"))
    sys.modules["open_webui.models.chats"].Chats = FakeChats
    return seen


def test_load_accessible_messages_map_granted(monkeypatch: pytest.MonkeyPatch):
    seen = _install_fake_chats(monkeypatch, map_result={"m1": {"id": "m1", "role": "user"}})
    out = asyncio.run(load_accessible_messages_map("chat1", {"id": "u1", "name": "N"}))
    assert out == {"m1": {"id": "m1", "role": "user"}}
    assert seen["permission"] == "read"
    assert seen["user"] == "USER_MODEL"
    assert seen["validated"] == {"id": "u1", "name": "N"}
    assert seen["chat_id"] == "chat1"


def test_load_accessible_messages_map_access_none(monkeypatch: pytest.MonkeyPatch):
    _install_fake_chats(monkeypatch, map_result={"m1": {}}, access_result=None)
    assert asyncio.run(load_accessible_messages_map("chat1", {"id": "u1"})) is None


def test_load_accessible_messages_map_empty_map_gives_empty_dict(monkeypatch: pytest.MonkeyPatch):
    _install_fake_chats(monkeypatch, map_result=None)
    assert asyncio.run(load_accessible_messages_map("chat1", {"id": "u1"})) == {}


def test_load_accessible_messages_map_access_raises(monkeypatch: pytest.MonkeyPatch):
    _install_fake_chats(monkeypatch, access_exc=RuntimeError("db down"))
    assert asyncio.run(load_accessible_messages_map("chat1", {"id": "u1"})) is None


def test_load_accessible_messages_map_map_raises(monkeypatch: pytest.MonkeyPatch):
    _install_fake_chats(monkeypatch, map_result={"m1": {}}, map_exc=RuntimeError("db down"))
    assert asyncio.run(load_accessible_messages_map("chat1", {"id": "u1"})) is None


def test_load_accessible_messages_map_none_user(monkeypatch: pytest.MonkeyPatch):
    """A None user skips model_validate and is passed through as None."""
    seen = _install_fake_chats(monkeypatch, map_result={"m1": {}})
    out = asyncio.run(load_accessible_messages_map("chat1", None))
    assert out == {"m1": {}}
    assert seen["user"] is None
    assert "validated" not in seen
