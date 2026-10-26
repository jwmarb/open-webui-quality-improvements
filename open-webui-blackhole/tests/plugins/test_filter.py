"""Tests for the Open WebUI Filter plugin (Task 11).

The plugin file is loaded via ``importlib.util.spec_from_file_location``,
mirroring how Open WebUI execs it. ``SQLiteLedgerStore`` on ``tmp_path``
is injected via the ``_store_factory`` seam.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from open_webui_blackhole.config import default_config
from open_webui_blackhole.ledger import SQLiteLedgerStore
from open_webui_blackhole.om.records import observation_entry, reflection_entry
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.ledger import make_entry_id

PLUGIN_PATH = Path(__file__).resolve().parent.parent.parent / "filter.py"

CHAT_ID = str(uuid.uuid4())
USER_ID = "test-user-1"
MODEL_ID = "provider/model"


def _load_plugin():
    """Load the plugin file the way Open WebUI execs it."""
    spec = importlib.util.spec_from_file_location("blackhole_filter", PLUGIN_PATH)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_store(tmp_path: Path) -> SQLiteLedgerStore:
    """Create a file-based SQLiteLedgerStore (persists between connections)."""
    return SQLiteLedgerStore(str(tmp_path / "ledger.db"))


def _make_filter(module, store: SQLiteLedgerStore | None = None, **overrides) -> "Any":
    """Construct a Filter with injected seams."""
    f = module.Filter()
    if store is not None:
        f._store_factory = lambda: store
        f._store = store
        f._store_created = True
    for key, val in overrides.items():
        setattr(f, key, val)
    return f


def _make_body(messages: list[dict], chat_id: str = CHAT_ID) -> dict:
    return {"messages": messages, "chat_id": chat_id, "session_id": "sess1", "model": MODEL_ID}


def _make_metadata(chat_id: str = CHAT_ID) -> dict:
    return {"chat_id": chat_id, "session_id": "sess1"}


def _make_user() -> dict:
    return {"id": USER_ID, "name": "Test User", "email": "test@example.com"}


def _make_request(app_state_models=None):
    """A minimal fake request object with .app.state.MODELS."""
    class FakeState:
        def __init__(self):
            self.MODELS = app_state_models or {MODEL_ID: {"id": MODEL_ID, "info": {"params": {}}}}

    class FakeApp:
        def __init__(self):
            self.state = FakeState()

    class FakeRequest:
        def __init__(self):
            self.app = FakeApp()

    return FakeRequest()


def _make_replay_stub():
    """A minimal replay stub that passes messages through."""
    from open_webui_blackhole.host import HostReplay

    def pmo(messages, reasoning_format=None, include_file_context=False):
        return [dict(m) for m in messages]

    def sanitize(messages):
        return list(messages)

    def get_rf(model):
        return None

    return HostReplay(
        process_messages_with_output=pmo,
        sanitize_tool_pairs=sanitize,
        get_reasoning_format=get_rf,
    )


# ── Construction ──────────────────────────────────────────────────────────────


def test_no_toggle_so_a_global_filter_runs_for_every_chat():
    module = _load_plugin()
    f = module.Filter()
    assert not hasattr(f, "toggle")


def test_zero_arg_construction():
    module = _load_plugin()
    f = module.Filter()
    assert f.valves is not None


def test_config_dict_construction():
    module = _load_plugin()
    f = module.Filter({"debug": True})
    assert f.valves.debug is True


def test_valves_to_config_defaults_match():
    module = _load_plugin()
    cfg = module.valves_to_config(module.Filter().valves)
    assert cfg == default_config()


def test_valves_to_config_compact_after_tokens_zero_gives_none():
    module = _load_plugin()
    f = module.Filter({"compact_after_tokens": 0})
    cfg = module.valves_to_config(f.valves)
    assert cfg.compaction.compact_after_tokens is None


def test_valves_to_config_model_string_split():
    module = _load_plugin()
    f = module.Filter({"observer_models": " a/b , ,c "})
    cfg = module.valves_to_config(f.valves)
    assert cfg.models.observer == ("a/b", "c")


def test_valves_to_config_out_of_range_fallback():
    module = _load_plugin()
    f = module.Filter({"keep_recent_messages": -1, "cooldown_seconds": 5})
    cfg = module.valves_to_config(f.valves)
    assert cfg.compaction.keep_recent_messages == 6  # falls back to default
    assert cfg.cooldown_seconds == 30  # floor


# ── Config write ──────────────────────────────────────────────────────────────


def test_no_config_write_in_init(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    write_calls = []
    store.write_config = lambda config: write_calls.append(config)
    f = _make_filter(module, store)
    # No write at init
    assert len(write_calls) == 0


def test_first_inlet_writes_config(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    write_calls = []
    store.write_config = lambda config: write_calls.append(config)

    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "hi"}])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert len(write_calls) == 1


def test_unchanged_second_inlet_does_not_write(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    write_calls = []
    store.write_config = lambda config: write_calls.append(config)

    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "hi"}])
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert len(write_calls) == 1


def test_changed_valve_triggers_write(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    write_calls = []
    store.write_config = lambda config: write_calls.append(config)

    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "hi"}])
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert len(write_calls) == 1

    # Change a valve
    f.valves = module.Filter.Valves(debug=True)
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert len(write_calls) == 2


def test_write_config_failure_does_not_break_inlet(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)

    def raising_write(config):
        raise RuntimeError("disk full")

    store.write_config = raising_write
    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "hi"}])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body  # no change, returns original



def test_write_config_failure_is_retried_on_next_call(tmp_path):
    """A failed write leaves the cache untouched, so the next call writes again."""
    module = _load_plugin()
    store = _make_store(tmp_path)
    calls: list[object] = []

    def flaky_write(config):
        calls.append(config)
        if len(calls) == 1:
            raise RuntimeError("db busy")

    store.write_config = flaky_write
    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "hi"}])
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert len(calls) == 2  # failed, then succeeded, then cached


def test_config_cache_is_set_only_after_a_successful_write(tmp_path):
    """While a write is in flight the cache still holds the previous JSON, so a
    concurrent request with different valves is not skipped."""
    module = _load_plugin()
    store = _make_store(tmp_path)
    observed: list[object] = []
    f = _make_filter(module, store)

    def write(config):
        observed.append(f._last_config_json)

    store.write_config = write
    asyncio.run(f.inlet(_make_body([{"role": "user", "content": "hi"}]), __metadata__=_make_metadata()))
    assert observed == [None]
    assert f._last_config_json is not None


def test_negative_compact_after_tokens_uses_ratio(tmp_path):
    module = _load_plugin()
    f = module.Filter({"compact_after_tokens": -5})
    assert module.valves_to_config(f.valves).compaction.compact_after_tokens is None


def test_background_task_set_survives_plugin_reexec():
    """Open WebUI re-execs the plugin file when its content changes; the strong
    reference set must outlive the old module."""
    from open_webui_blackhole.host import BACKGROUND_TASKS

    first = _load_plugin()
    second = _load_plugin()
    assert first is not second
    assert first._TASKS is BACKGROUND_TASKS
    assert second._TASKS is BACKGROUND_TASKS


# ── Inlet below threshold ─────────────────────────────────────────────────────


def test_inlet_below_threshold_returns_body_identity(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    body = _make_body([{"role": "user", "content": "short message"}])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body


# ── Inlet above threshold ─────────────────────────────────────────────────────


def _make_long_body(n_messages: int = 20, chars: int = 5000) -> dict:
    """Create a body with enough messages to exceed the compaction threshold."""
    messages = [{"role": "system", "content": "You are helpful."}]
    for i in range(n_messages):
        role = "user" if i % 2 == 0 else "assistant"
        messages.append({"role": role, "content": f"message {i} " + "x" * chars})
    return _make_body(messages)


def test_inlet_above_threshold_system_stays_first(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=100)
    body = _make_long_body()
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body
    msgs = result["messages"]
    assert msgs[0]["role"] == "system"


def test_inlet_above_threshold_compaction_block_follows_system(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=100)
    body = _make_long_body()
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    msgs = result["messages"]
    # The compaction block should be the second message (after system)
    assert "OPEN_WEBUI_BLACKHOLE_COMPACTION_V1" in str(msgs[1].get("content", ""))


def test_inlet_above_threshold_last_keep_recent_unchanged(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=100, keep_recent_messages=4)
    body = _make_long_body(n_messages=20, chars=5000)
    original_msgs = copy.deepcopy(body["messages"])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    msgs = result["messages"]
    # Last 4 messages should be unchanged
    for i in range(4):
        orig_idx = len(original_msgs) - 4 + i
        assert msgs[-4 + i] == original_msgs[orig_idx]


def test_inlet_raw_messages_not_mutated(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=100)
    body = _make_long_body()
    original = copy.deepcopy(body["messages"])
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert body["messages"] == original


def test_inlet_returns_new_dict_not_body(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=100)
    body = _make_long_body()
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body


# ── Force compaction ──────────────────────────────────────────────────────────


def test_force_compact_below_threshold(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)  # high threshold

    # Set the force flag
    state = store.get_state(CHAT_ID)
    state.force_compact = True
    store.save_state(state)

    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "short"},
        {"role": "assistant", "content": "short reply"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    # Force should have triggered compaction
    assert result is not body
    msgs = result["messages"]
    assert "OPEN_WEBUI_BLACKHOLE_COMPACTION_V1" in str(msgs[1].get("content", ""))


def test_force_flag_consumed(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)

    state = store.get_state(CHAT_ID)
    state.force_compact = True
    store.save_state(state)

    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "short"},
        {"role": "assistant", "content": "short reply"},
    ])
    # First call consumes the flag
    asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    # Second call should not compact (flag is consumed)
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body


def test_force_flag_not_consumed_when_compaction_disabled(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compaction_enabled=False, compact_after_tokens=999999)

    state = store.get_state(CHAT_ID)
    state.force_compact = True
    store.save_state(state)

    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "short"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body
    # Flag should still be set
    assert store.get_state(CHAT_ID).force_compact is True


# ── Context window ────────────────────────────────────────────────────────────


def test_context_window_from_model_info(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    # With compact_after_tokens=0, the ratio path is used.
    # With a small context window (1000), ratio 0.75 gives threshold = max(1, 750-4000) = 1.
    f.valves = module.Filter.Valves(compact_after_tokens=0, compact_after_ratio=0.75, compact_reserve_tokens=4000)
    model = {"info": {"params": {"num_ctx": 1000}}}
    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello world this is a test"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata(), __model__=model))
    assert result is not body  # compacted


def test_context_window_default_128k_no_compact(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=0, compact_after_ratio=0.75, compact_reserve_tokens=4000)
    # With 128k default: 128000 * 0.75 - 4000 = 92000. Our messages are tiny.
    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata(), __model__=None))
    assert result is body  # not compacted


# ── Preamble ──────────────────────────────────────────────────────────────────


def _seed_ledger(store: SQLiteLedgerStore, chat_id: str) -> None:
    """Seed the ledger with one observation and one reflection."""
    obs_content = "The user prefers dark mode."
    obs_draft = ObservationDraft(
        id=make_entry_id(obs_content),
        content=obs_content,
        relevance="medium",
        source_entry_ids=("#0",),
        timestamp="2025-01-01 12:00",
        token_count=10,
    )
    store.append_entry(observation_entry(obs_draft, chat_id, USER_ID, created_at=1000.0))

    refl_content = "User has a strong preference for dark interfaces."
    refl_draft = ReflectionDraft(
        id=make_entry_id(refl_content),
        content=refl_content,
        supporting_observation_ids=(make_entry_id(obs_content),),
        token_count=10,
    )
    store.append_entry(reflection_entry(refl_draft, chat_id, USER_ID, created_at=1001.0))


def test_preamble_inserted_after_leading_system(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    _seed_ledger(store, CHAT_ID)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)  # no compaction
    body = _make_body([
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body
    msgs = result["messages"]
    # System prompt first, preamble second, then user
    assert msgs[0]["role"] == "system"
    assert msgs[0]["content"] == "You are helpful."
    assert msgs[1]["role"] == "system"
    assert "## Reflections" in msgs[1]["content"]
    assert msgs[2]["role"] == "user"


def test_preamble_not_inserted_before_assistant_after_system(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    _seed_ledger(store, CHAT_ID)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)
    body = _make_body([
        {"role": "system", "content": "You are helpful."},
        {"role": "assistant", "content": "assistant before user"},
        {"role": "user", "content": "hello"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body
    msgs = result["messages"]
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "system"
    assert "## Reflections" in msgs[1]["content"]
    assert msgs[2]["role"] == "assistant"


def test_preamble_fits_token_budget(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    _seed_ledger(store, CHAT_ID)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999, preamble_token_budget=300)
    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body
    msgs = result["messages"]
    preamble = msgs[1]["content"]
    from open_webui_blackhole.compile import estimate_tokens
    assert estimate_tokens(preamble) <= 300


def test_no_preamble_when_memory_disabled(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    _seed_ledger(store, CHAT_ID)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(memory_enabled=False, compact_after_tokens=999999)
    body = _make_body([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body


def test_no_store_factory_called_for_temporary_chat():
    module = _load_plugin()
    store_calls = []

    def raising_factory():
        store_calls.append(1)
        raise RuntimeError("should not be called")

    f = _make_filter(module)
    f._store_factory = raising_factory
    f._store_created = False
    f._store = None

    body = _make_body([
        {"role": "user", "content": "hello"},
    ], chat_id="temporary:abc")
    result = asyncio.run(f.inlet(body, __metadata__={"chat_id": "temporary:abc"}))
    assert result is body


def test_preamble_at_end_when_all_system(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    _seed_ledger(store, CHAT_ID)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)
    body = _make_body([
        {"role": "system", "content": "You are helpful."},
        {"role": "system", "content": "Extra context."},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is not body
    msgs = result["messages"]
    # Preamble goes at the end (after all system messages)
    assert msgs[-1]["role"] == "system"
    assert "## Reflections" in msgs[-1]["content"]


# ── Outlet ────────────────────────────────────────────────────────────────────


def _make_outlet_body(n_messages: int = 10, chars: int = 1000) -> dict:
    """Create an outlet body with messages and the last assistant message."""
    messages = []
    for i in range(n_messages):
        role = "user" if i % 2 == 0 else "assistant"
        messages.append({
            "id": f"msg{i}",
            "role": role,
            "content": f"message {i} " + "x" * chars,
            "timestamp": 1000.0 + i,
        })
    # Last message must be assistant with id matching body["id"]
    last_id = f"msg{n_messages}"
    messages.append({
        "id": last_id,
        "role": "assistant",
        "content": "final answer " + "x" * chars,
        "timestamp": 1000.0 + n_messages,
    })
    return {
        "model": MODEL_ID,
        "messages": messages,
        "filter_ids": [],
        "chat_id": CHAT_ID,
        "session_id": "sess1",
        "id": last_id,
    }


def test_outlet_schedules_one_task_above_threshold(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    # Inject a fake replay and adapter
    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []

    def capture_schedule(coro):
        scheduled.append(coro)
        # Close the coroutine to avoid warnings
        coro.close()

    f._schedule = capture_schedule

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert result is body
    assert len(scheduled) == 1


def test_outlet_no_schedule_below_threshold(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=999999)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=2, chars=10)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert result is body
    assert len(scheduled) == 0


def test_outlet_no_schedule_when_last_is_user(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    # Change last message to user
    body["messages"][-1] = {"id": body["id"], "role": "user", "content": "hi", "timestamp": 999.0}
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_when_id_mismatch(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    # Change body["id"] to not match last message
    body["id"] = "different_id"
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_memory_disabled(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(memory_enabled=False, observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_unsaved_chat(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    body["chat_id"] = "temporary:xyz"
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_retry_gate_active(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    # Set the retry gate in the future
    state = store.get_state(CHAT_ID)
    state.cursors["retry_gate_until"] = time.time() + 3600
    store.save_state(state)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_adapter_none(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: None  # returns None

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_no_schedule_replay_none(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: None  # no replay
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert len(scheduled) == 0


def test_outlet_always_returns_body_untouched(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    scheduled = []
    f._schedule = lambda coro: scheduled.append(coro) or coro.close()

    body = _make_outlet_body(n_messages=10, chars=1000)
    original = copy.deepcopy(body)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert result is body
    assert body == original


def test_outlet_captured_coroutine_is_run_cycle(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    captured = []

    def capture(coro):
        captured.append(coro)
        coro.close()

    f._schedule = capture

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))

    assert len(captured) == 1
    # The captured coroutine should be a run_cycle coroutine
    coro = captured[0]
    assert coro.cr_code.co_name == "run_cycle"


def test_strong_reference_set_holds_task(tmp_path):
    """With the real _schedule_background, the task set holds the task until done."""
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    # Use the real _schedule_background with a controllable run_cycle
    event = asyncio.Event()

    async def fake_run_cycle(chat_id, user_id, model_id, transcript, deps):
        event.set()
        await asyncio.sleep(0.05)

    # Monkeypatch run_cycle in the module
    original_run_cycle = module.run_cycle
    module.run_cycle = fake_run_cycle

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()

    async def run_test():
        result = await f.outlet(body, __user__=_make_user(), __request__=request)
        # The task should be in _TASKS (it's running, not yet done)
        assert len(module._TASKS) >= 1
        # Wait for the task to complete
        await event.wait()
        await asyncio.sleep(0.01)
        return result

    asyncio.run(run_test())
    module.run_cycle = original_run_cycle


# ── Failure injection ─────────────────────────────────────────────────────────


def test_inlet_store_factory_raising():
    module = _load_plugin()

    def raising_factory():
        raise RuntimeError("no store")

    f = _make_filter(module)
    f._store_factory = raising_factory
    f._store_created = False
    f._store = None

    body = _make_body([{"role": "user", "content": "hi"}])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body


def test_inlet_compile_values_raising(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=1)  # force compaction

    original_compile = module.compile_values

    def raising_compile(*args, **kwargs):
        raise RuntimeError("compile failed")

    module.compile_values = raising_compile
    try:
        body = _make_body([
            {"role": "user", "content": "hello " + "x" * 100},
        ])
        result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
        assert result is body
    finally:
        module.compile_values = original_compile


def test_inlet_list_entries_raising(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)

    def raising_list_entries(chat_id):
        raise RuntimeError("db error")

    store.list_entries = raising_list_entries
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(compact_after_tokens=999999)  # no compaction, but memory enabled

    body = _make_body([
        {"role": "user", "content": "hello"},
    ])
    result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
    assert result is body


def test_outlet_build_transcript_raising(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    def raising_pmo(messages, **kw):
        raise RuntimeError("replay failed")

    from open_webui_blackhole.host import HostReplay
    bad_replay = HostReplay(
        process_messages_with_output=raising_pmo,
        sanitize_tool_pairs=lambda msgs: list(msgs),
        get_reasoning_format=lambda m: None,
    )
    f._replay_factory = lambda: bad_replay
    f._adapter_factory = lambda app, user, *_a: object()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert result is body


def test_outlet_get_state_raising(tmp_path):
    module = _load_plugin()
    store = _make_store(tmp_path)

    def raising_get_state(chat_id):
        raise RuntimeError("state error")

    store.get_state = raising_get_state
    f = _make_filter(module, store)
    f.valves = module.Filter.Valves(observer_threshold_tokens=100)

    f._replay_factory = lambda: _make_replay_stub()
    f._adapter_factory = lambda app, user, *_a: object()

    body = _make_outlet_body(n_messages=10, chars=1000)
    request = _make_request()
    result = asyncio.run(f.outlet(body, __user__=_make_user(), __request__=request))
    assert result is body


# ── Core-missing guard ────────────────────────────────────────────────────────


def test_core_missing_construction_and_inlet():
    """When open_webui_blackhole is blocked, construction works and inlet returns body."""
    # Save and remove all open_webui_blackhole modules
    saved_modules = {}
    for key in list(sys.modules.keys()):
        if key.startswith("open_webui_blackhole"):
            saved_modules[key] = sys.modules[key]
            del sys.modules[key]
    sys.modules["open_webui_blackhole"] = None

    try:
        # Load the plugin with core blocked
        spec = importlib.util.spec_from_file_location("blackhole_filter_no_core", PLUGIN_PATH)
        assert spec is not None
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        assert m._CORE is False

        f = m.Filter()
        assert not hasattr(f, "toggle")

        body = _make_body([{"role": "user", "content": "hi"}])
        result = asyncio.run(f.inlet(body, __metadata__=_make_metadata()))
        assert result is body
    finally:
        # Restore
        sys.modules.pop("open_webui_blackhole", None)
        for key, mod in saved_modules.items():
            sys.modules[key] = mod


# ── worker_disable_reasoning valve ───────────────────────────────────────────


def test_valves_to_config_maps_worker_disable_reasoning():
    module = _load_plugin()
    assert module.valves_to_config(module.Filter.Valves()).worker_disable_reasoning is True
    off = module.valves_to_config(module.Filter.Valves(worker_disable_reasoning=False))
    assert off.worker_disable_reasoning is False


@pytest.mark.parametrize("valve,expected", [(None, True), (True, True), (False, False)])
def test_outlet_passes_worker_disable_reasoning_to_the_adapter_factory(tmp_path, valve, expected):
    module = _load_plugin()
    store = _make_store(tmp_path)
    f = _make_filter(module, store)
    kwargs = {"observer_threshold_tokens": 100}
    if valve is not None:
        kwargs["worker_disable_reasoning"] = valve
    f.valves = module.Filter.Valves(**kwargs)
    f._replay_factory = lambda: _make_replay_stub()
    seen = []

    def factory(app, user, disable_reasoning):
        seen.append(disable_reasoning)
        return object()

    f._adapter_factory = factory
    f._schedule = lambda coro: coro.close()
    asyncio.run(f.outlet(_make_outlet_body(n_messages=10, chars=1000), __user__=_make_user(), __request__=_make_request()))
    assert seen == [expected]
