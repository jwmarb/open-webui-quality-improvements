"""Tests for the Action and Event plugin shims (Task 13).

Both plugin files are loaded via ``importlib.util.spec_from_file_location``,
mirroring how Open WebUI execs them. A ``SQLiteLedgerStore`` on ``tmp_path`` is
injected through each plugin's ``_store_factory`` seam, and a recording emitter
stands in for the host's ``__event_emitter__``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from open_webui_blackhole import ledger as ledger_module
from open_webui_blackhole.config import parse_config
from open_webui_blackhole.ledger import ChatState, LedgerEntry, SQLiteLedgerStore, make_entry_id
from open_webui_blackhole.om.projection import project_ledger, render_export

ROOT = Path(__file__).resolve().parent.parent.parent
ACTION_PATH = ROOT / "action.py"
EVENT_PATH = ROOT / "event.py"

CHAT_ID = "c1"
USER_ID = "test-user-1"


def _load(path: Path, name: str) -> ModuleType:
    """Load a plugin file the way Open WebUI execs it."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_action() -> ModuleType:
    return _load(ACTION_PATH, "blackhole_action_test")


def _load_event() -> ModuleType:
    return _load(EVENT_PATH, "blackhole_event_test")


class RecordingEmitter:
    """Stands in for the host ``__event_emitter__``; records every event."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def __call__(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    @property
    def toasts(self) -> list[dict[str, Any]]:
        return [e["data"] for e in self.events if e.get("type") == "notification"]

    @property
    def embeds(self) -> list[str]:
        out: list[str] = []
        for e in self.events:
            if e.get("type") == "embeds":
                out.extend(e["data"]["embeds"])
        return out


def _body(chat_id: str = CHAT_ID) -> dict[str, Any]:
    """A chat_action body as the host sends it."""
    return {
        "model": "provider/model",
        "messages": [{"id": "m1", "role": "user", "content": "hi"}],
        "chat_id": chat_id,
        "session_id": "sess1",
        "id": "m1",
    }


def _make_action(module: ModuleType, store: Any) -> Any:
    action = module.Action()
    action._store_factory = lambda: store
    action._store = store
    action._store_created = True
    return action


def _make_event(module: ModuleType, store: Any) -> Any:
    event = module.Event()
    event._store_factory = lambda: store
    event._store = store
    event._store_created = True
    return event


def _seed(
    store: SQLiteLedgerStore,
    chat_id: str = CHAT_ID,
    user_id: str = USER_ID,
    obs_text: str = "the user prefers dark mode interfaces",
    refl_text: str = "the user consistently chooses dark interfaces",
) -> None:
    store.append_entry(LedgerEntry(
        id="", chat_id=chat_id, user_id=user_id, kind="observation",
        text=obs_text, source_entries=("#1",),
        meta={"relevance": "high", "timestamp": "2026-01-02 03:04"},
        created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id=chat_id, user_id=user_id, kind="reflection",
        text=refl_text, source_entries=(make_entry_id(obs_text),),
        created_at=1001.0,
    ))
    store.save_state(ChatState(chat_id=chat_id, last_observer_checkpoint=2))


# ── Action: declaration ─────────────────────────────────────────────────────


def test_action_declares_exact_four_subactions():
    module = _load_action()
    action = module.Action()  # zero-arg construction
    assert [a["name"] for a in action.actions] == [
        "Compact now", "Memory view", "Export", "Settings",
    ]
    assert [a["id"] for a in action.actions] == ["compact", "memory", "export", "settings"]


# ── Action: return value contract ───────────────────────────────────────────


def test_action_always_returns_none(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    for sub_id in ("compact", "memory", "export", "settings", "bogus", None):
        result = asyncio.run(
            action.action(_body(), __id__=sub_id, __event_emitter__=emitter)
        )
        assert result is None, f"action({sub_id!r}) must return None, got {result!r}"


# ── Action: compact ──────────────────────────────────────────────────────────


def test_compact_first_click_queues_and_toasts(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    assert any("next request" in t["content"] for t in emitter.toasts)
    assert store.get_state(CHAT_ID).force_compact is True
    # Only toasts — no embeds, no chat:message / replace events.
    assert all(e["type"] == "notification" for e in emitter.events)
    # The one-shot flag is consumable by the filter exactly once.
    assert store.consume_force_compact(CHAT_ID) is True
    assert store.consume_force_compact(CHAT_ID) is False


def test_compact_second_click_says_already(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    emitter2 = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter2))
    assert any("already" in t["content"] for t in emitter2.toasts)
    # Still queued exactly once.
    assert store.get_state(CHAT_ID).force_compact is True
    assert store.consume_force_compact(CHAT_ID) is True


def test_compact_disabled_config_warns(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    store.write_config(parse_config({"compaction": {"enabled": False}}))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    assert any("disabled" in t["content"] for t in emitter.toasts)
    assert store.get_state(CHAT_ID).force_compact is False


def test_compact_unsaved_chat_warns(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(
        action.action(_body(chat_id="temporary:xyz"), __id__="compact", __event_emitter__=emitter)
    )
    assert any("warning" == t["type"] for t in emitter.toasts)
    assert store.get_state("temporary:xyz") == ChatState.empty("temporary:xyz")


def test_compact_no_store_warns():
    module = _load_action()
    action = _make_action(module, None)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    assert any("unavailable" in t["content"].lower() for t in emitter.toasts)


def test_compact_reread_preserves_concurrent_cursors(tmp_path):
    """A runtime cycle that saved new cursors before the action's single
    read-modify-write hop must not be clobbered: the flag is flipped on the
    fresh row the hop reads."""
    module = _load_action()
    real = SQLiteLedgerStore(str(tmp_path / "ledger.db"))

    class SaveFirstStore:
        """get_state applies one pending concurrent runtime save first."""

        def __init__(self) -> None:
            self._first = True

        def get_state(self, chat_id: str) -> ChatState:
            if self._first:
                self._first = False
                fresh = real.get_state(chat_id)
                fresh.cursors = {"observer": 12345.0}
                real.save_state(fresh)
            return real.get_state(chat_id)

        def save_state(self, state: ChatState) -> None:
            real.save_state(state)

        def read_config(self) -> Any:
            return real.read_config()

    action = _make_action(module, SaveFirstStore())
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    final = real.get_state(CHAT_ID)
    assert final.force_compact is True
    assert final.cursors == {"observer": 12345.0}


def test_compact_concurrent_clicks_toast_once_each(tmp_path, monkeypatch):
    """Two clicks gathered together must serialize: exactly one "will run"
    toast and one "already" toast. The in-closure check reads the fresh row,
    so the second hop sees the flag the first hop set."""
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()

    # Serialize the thread hops: asyncio.to_thread would otherwise let the
    # two read-modify-write hops interleave in the default thread pool.
    hop_lock = threading.Lock()
    real_to_thread = asyncio.to_thread

    def serial_to_thread(func, /, *args, **kwargs):
        def run():
            with hop_lock:
                return func(*args, **kwargs)
        return real_to_thread(run)

    monkeypatch.setattr(asyncio, "to_thread", serial_to_thread)
    async def run_both() -> None:
        await asyncio.gather(
            action.action(_body(), __id__="compact", __event_emitter__=emitter),
            action.action(_body(), __id__="compact", __event_emitter__=emitter),
        )

    asyncio.run(run_both())
    toasts = [t["content"] for t in emitter.toasts]
    assert toasts.count("Compaction will run on the next request.") == 1
    assert toasts.count("Compaction is already queued for the next request.") == 1
    assert store.get_state(CHAT_ID).force_compact is True

# ── Action: memory ───────────────────────────────────────────────────────────


def test_memory_embeds_visible_projection_escaped(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    live = "the user prefers dark mode interfaces"
    dead = "a tombstoned note about a cancelled plan"
    store.append_entry(LedgerEntry(
        id="", chat_id=CHAT_ID, user_id=USER_ID, kind="observation",
        text=live, source_entries=("#1",),
        meta={"relevance": "high", "timestamp": "2026-01-02 03:04"},
        created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id=CHAT_ID, user_id=USER_ID, kind="observation",
        text=dead, source_entries=("#2",),
        meta={"relevance": "low", "timestamp": "2026-01-03 04:05"},
        created_at=1001.0,
    ))
    # Tombstone the second observation (re-append with tombstoned_at set).
    dead_entry = store.list_entries(CHAT_ID)[1]
    store.append_entry(replace(dead_entry, tombstoned_at=2000.0))

    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="memory", __event_emitter__=emitter))
    assert len(emitter.embeds) == 1
    doc = emitter.embeds[0]
    assert make_entry_id(live) in doc
    assert live in doc
    assert dead not in doc  # tombstoned observations are excluded
    # Appended by default: no replace flag.
    embed_events = [e for e in emitter.events if e.get("type") == "embeds"]
    assert all(e["data"].get("replace") is not True for e in embed_events)


def test_memory_no_store_toasts():
    module = _load_action()
    action = _make_action(module, None)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="memory", __event_emitter__=emitter))
    assert emitter.toasts
    assert emitter.embeds == []


# ── Action: export ───────────────────────────────────────────────────────────


def test_export_embeds_markdown_and_download_link(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, obs_text="prefers <dark> mode")
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="export", __event_emitter__=emitter))
    assert len(emitter.embeds) == 1
    doc = emitter.embeds[0]
    # Data-URI download link with the documented filename.
    assert "data:text/markdown;charset=utf-8," in doc
    assert f'download="blackhole-memory-{CHAT_ID[:8]}.md"' in doc
    # The markdown is percent-encoded in the URI and escaped in the <pre>.
    assert "%3Cdark%3E" in doc
    assert "prefers &lt;dark&gt; mode" in doc
    assert "prefers <dark> mode" not in doc
    # The embedded markdown is the render_export output for this chat.
    projection = project_ledger(store.list_entries(CHAT_ID), "visible")
    markdown = render_export(CHAT_ID, projection)
    assert markdown.startswith("# Blackhole Memory Export")


def test_export_no_store_toasts():
    module = _load_action()
    action = _make_action(module, None)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="export", __event_emitter__=emitter))
    assert emitter.toasts
    assert emitter.embeds == []


# ── Action: settings ─────────────────────────────────────────────────────────


def test_settings_notice_before_any_config(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="settings", __event_emitter__=emitter))
    assert len(emitter.embeds) == 1
    assert "Settings appear after the Blackhole filter has run once in any chat." in emitter.embeds[0]


def test_settings_no_store_shows_notice():
    module = _load_action()
    action = _make_action(module, None)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="settings", __event_emitter__=emitter))
    assert len(emitter.embeds) == 1
    assert "Settings appear after the Blackhole filter has run once in any chat." in emitter.embeds[0]


def test_settings_shows_effective_config(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    store.write_config(parse_config({
        "compaction": {"compactAfterTokens": 1234, "keepRecentMessages": 9},
        "cooldownSeconds": 300,
        "debug": True,
    }))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="settings", __event_emitter__=emitter))
    assert len(emitter.embeds) == 1
    doc = emitter.embeds[0]
    assert "compaction.compactAfterTokens" in doc
    assert "1234" in doc
    assert "compaction.keepRecentMessages" in doc
    assert "cooldownSeconds" in doc
    assert "300" in doc
    assert "true" in doc


# ── Action: errors ───────────────────────────────────────────────────────────


def test_unknown_id_toasts(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __id__="bogus", __event_emitter__=emitter))
    assert any("Unknown Blackhole action." in t["content"] for t in emitter.toasts)


def test_missing_id_toasts(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    asyncio.run(action.action(_body(), __event_emitter__=emitter))
    assert any("Unknown Blackhole action." in t["content"] for t in emitter.toasts)


def test_no_emitter_does_not_raise(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    action = _make_action(module, store)
    for sub_id in ("compact", "memory", "export", "settings", "bogus"):
        result = asyncio.run(action.action(_body(), __id__=sub_id, __event_emitter__=None))
        assert result is None


def test_failure_injection_error_toast_and_none(tmp_path):
    module = _load_action()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))

    def raising_get_state(chat_id: str) -> ChatState:
        raise RuntimeError("db error")

    store.get_state = raising_get_state  # type: ignore[method-assign]
    action = _make_action(module, store)
    emitter = RecordingEmitter()
    result = asyncio.run(action.action(_body(), __id__="compact", __event_emitter__=emitter))
    assert result is None
    assert any(t["type"] == "error" for t in emitter.toasts)


# ── Event ────────────────────────────────────────────────────────────────────


def test_event_startup_calls_factory(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    calls: list[int] = []
    event = module.Event()
    event._store_factory = lambda: (calls.append(1), store)[1]
    event._store = None
    event._store_created = False
    asyncio.run(event.event({"event": "system.startup.completed", "subject": {}}))
    assert calls == [1]


def test_event_unrelated_does_not_call_factory(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    calls: list[int] = []
    event = module.Event()
    event._store_factory = lambda: (calls.append(1), store)[1]
    event._store = None
    event._store_created = False
    for name in ("chat.updated", "chat.message.created", "model.updated", "user.created", "folder.deleted"):
        asyncio.run(event.event({"event": name, "subject": {"id": CHAT_ID, "type": "chat"}}))
    assert calls == []


def test_event_chat_deleted_removes_only_that_chat(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "c1")
    _seed(store, "c2")
    event = _make_event(module, store)
    asyncio.run(event.event({
        "event": "chat.deleted",
        "subject": {"id": "c1", "type": "chat"},
        "data": {"owner_id": USER_ID},
    }))
    assert store.list_entries("c1") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert len(store.list_entries("c2")) == 2
    assert store.get_state("c2").last_observer_checkpoint == 2


def test_event_chat_deleted_all_removes_user_across_chats(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "c1", "u1")
    _seed(store, "c2", "u1")
    _seed(store, "c3", "u2")
    event = _make_event(module, store)
    asyncio.run(event.event({
        "event": "chat.deleted_all",
        "subject": {"id": "u1", "type": "user"},
    }))
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert store.get_state("c2") == ChatState.empty("c2")
    # u2's data is intact.
    assert len(store.list_entries("c3")) == 2
    assert store.get_state("c3").last_observer_checkpoint == 2


def test_event_user_deleted_removes_user(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "c1", "u1")
    _seed(store, "c2", "u1")
    _seed(store, "c3", "u2")
    event = _make_event(module, store)
    asyncio.run(event.event({
        "event": "user.deleted",
        "subject": {"id": "u1", "type": "user"},
    }))
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert len(store.list_entries("c3")) == 2


# ── Event: orphan sweep (folder deletion, startup, NULL-user entries) ────────


def _sweep_seeded_store(tmp_path) -> SQLiteLedgerStore:
    """live1 (u2) stays; userchat (u1), orphan1 (u3) and orphan2 (NULL user)
    are ledger rows for chats the host no longer has."""
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "live1", "u2")
    _seed(store, "userchat", "u1")
    _seed(store, "orphan1", "u3")
    _seed(store, "orphan2", None)
    return store


def test_event_folder_deleted_with_contents_sweeps_orphans(tmp_path):
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)
    loaded: list[set[str]] = []

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        loaded.append(set(candidate_ids))
        return {"live1"}

    event = _make_event(module, store)
    event._load_live = load_live
    asyncio.run(event.event({
        "event": "folder.deleted",
        "subject": {"id": "f1", "type": "folder"},
        "data": {"folder_ids": ["f1"], "delete_contents": True},
    }))
    # The sweep asked about exactly the chats the ledger holds.
    assert loaded == [{"live1", "userchat", "orphan1", "orphan2"}]
    assert len(store.list_entries("live1")) == 2
    assert store.get_state("live1").last_observer_checkpoint == 2
    assert store.list_entries("userchat") == []
    assert store.list_entries("orphan1") == []
    assert store.list_entries("orphan2") == []  # NULL-user entry swept too
    assert store.get_state("orphan1") == ChatState.empty("orphan1")
    assert store.get_state("orphan2") == ChatState.empty("orphan2")


def test_event_folder_deleted_without_contents_does_not_sweep(tmp_path):
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)
    calls: list[str] = []

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        calls.append("load_live")
        return {"live1"}

    event = _make_event(module, store)
    event._load_live = load_live
    real_chat_ids = store.chat_ids
    real_delete_orphans = store.delete_orphans
    store.chat_ids = lambda: (calls.append("chat_ids"), real_chat_ids())[1]  # type: ignore[method-assign]
    store.delete_orphans = lambda live: (calls.append("delete_orphans"), real_delete_orphans(live))[1]  # type: ignore[method-assign]
    try:
        for data in (
            {"folder_ids": ["f1"], "delete_contents": False},
            {"folder_ids": ["f1"], "delete_contents": 1},  # truthy but not True
            {"folder_ids": ["f1"]},
            None,
        ):
            asyncio.run(event.event({
                "event": "folder.deleted",
                "subject": {"id": "f1", "type": "folder"},
                "data": data,
            }))
    finally:
        store.chat_ids = real_chat_ids  # type: ignore[method-assign]
        store.delete_orphans = real_delete_orphans  # type: ignore[method-assign]
    # Cheap early return: no store work, no host lookup, nothing removed.
    assert calls == []
    assert len(store.list_entries("orphan1")) == 2


def test_event_startup_sweeps_orphans(tmp_path):
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        return {"live1"}

    event = module.Event()
    event._store_factory = lambda: store
    event._store = None
    event._store_created = False
    event._load_live = load_live
    asyncio.run(event.event({"event": "system.startup.completed", "subject": {}}))
    assert len(store.list_entries("live1")) == 2
    assert store.list_entries("userchat") == []
    assert store.list_entries("orphan2") == []


def test_event_chat_deleted_all_sweeps_null_user_orphans(tmp_path):
    """delete_user cannot reach NULL-user entries; the post-delete sweep can."""
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        return {"live1"}

    event = _make_event(module, store)
    event._load_live = load_live
    asyncio.run(event.event({
        "event": "chat.deleted_all",
        "subject": {"id": "u1", "type": "user"},
    }))
    assert len(store.list_entries("live1")) == 2
    assert store.list_entries("userchat") == []  # delete_user's own work
    assert store.list_entries("orphan1") == []
    assert store.list_entries("orphan2") == []  # NULL-user orphan swept


def test_event_user_deleted_sweeps_null_user_orphans(tmp_path):
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        return {"live1"}

    event = _make_event(module, store)
    event._load_live = load_live
    asyncio.run(event.event({
        "event": "user.deleted",
        "subject": {"id": "u1", "type": "user"},
    }))
    assert len(store.list_entries("live1")) == 2
    assert store.list_entries("orphan2") == []


def test_event_sweep_loader_none_no_deletion(tmp_path):
    """A failed host lookup (None) means the sweep stands down entirely."""
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)
    calls: list[object] = []
    real_delete_orphans = store.delete_orphans
    store.delete_orphans = lambda live: (calls.append(live), real_delete_orphans(live))[1]  # type: ignore[method-assign]

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        return None

    event = _make_event(module, store)
    event._load_live = load_live
    asyncio.run(event.event({
        "event": "folder.deleted",
        "subject": {"id": "f1", "type": "folder"},
        "data": {"folder_ids": ["f1"], "delete_contents": True},
    }))
    assert calls == []
    assert store.chat_ids() == {"live1", "userchat", "orphan1", "orphan2"}


def test_event_sweep_loader_raises_keeps_rows(tmp_path):
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)

    async def load_live(candidate_ids: set[str]) -> set[str] | None:
        raise RuntimeError("host db down")

    event = _make_event(module, store)
    event._load_live = load_live
    asyncio.run(event.event({
        "event": "folder.deleted",
        "subject": {"id": "f1", "type": "folder"},
        "data": {"folder_ids": ["f1"], "delete_contents": True},
    }))
    assert store.chat_ids() == {"live1", "userchat", "orphan1", "orphan2"}

def test_event_no_store_cleanup_is_noop(tmp_path):
    module = _load_event()
    event = _make_event(module, None)
    asyncio.run(event.event({
        "event": "chat.deleted",
        "subject": {"id": "c1", "type": "chat"},
    }))


_MALFORMED_EVENTS: list[Any] = [
    None,
    "x",
    {},
    {"event": "chat.deleted"},
    {"event": "chat.deleted", "subject": None},
    {"event": "chat.deleted", "subject": "chat1"},
    {"event": "chat.deleted", "subject": {"id": 123, "type": "chat"}},
    {"event": "chat.deleted", "subject": {"id": "", "type": "chat"}},
    {"event": "chat.deleted", "subject": {"type": "chat"}},
    {"event": "chat.deleted", "subject": {"id": "c1"}},
]


@pytest.mark.parametrize("payload", _MALFORMED_EVENTS, ids=repr)
def test_event_malformed_noop(tmp_path, payload):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "c1")
    event = _make_event(module, store)
    asyncio.run(event.event(payload))  # must not raise
    assert len(store.list_entries("c1")) == 2
    assert store.get_state("c1").last_observer_checkpoint == 2


def test_event_name_precedence_over_payload(tmp_path):
    module = _load_event()
    store = SQLiteLedgerStore(str(tmp_path / "ledger.db"))
    _seed(store, "c1")
    _seed(store, "c2")
    event = _make_event(module, store)
    # __event_name__ says user.deleted, so the chat-shaped subject is ignored.
    asyncio.run(event.event(
        {"event": "chat.deleted", "subject": {"id": "c1", "type": "chat"}},
        __event_name__="user.deleted",
    ))
    assert len(store.list_entries("c1")) == 2
    # Conversely, __event_name__ governs even when the payload name differs.
    asyncio.run(event.event(
        {"event": "chat.updated", "subject": {"id": "c2", "type": "chat"}},
        __event_name__="chat.deleted",
    ))
    assert store.list_entries("c2") == []


def test_event_load_attempts_guarded_bootstrap(tmp_path, monkeypatch):
    """Module load attempts the table bootstrap even without host Event support."""
    called: list[int] = []
    monkeypatch.setattr(
        ledger_module,
        "create_openwebui_store",
        lambda: (called.append(1) or None),
    )
    module = _load_event()
    assert called == [1]
    assert hasattr(module, "Event")


# ── Core-missing guard ───────────────────────────────────────────────────────


def test_core_missing_both_plugins_noop():
    """With open_webui_blackhole blocked, both plugins load and no-op."""
    saved = {k: v for k, v in sys.modules.items() if k.startswith("open_webui_blackhole")}
    for key in saved:
        del sys.modules[key]
    sys.modules["open_webui_blackhole"] = None
    try:
        action_module = _load(ACTION_PATH, "blackhole_action_nocore")
        event_module = _load(EVENT_PATH, "blackhole_event_nocore")
        assert action_module._CORE is False
        assert event_module._CORE is False

        action = action_module.Action()
        assert asyncio.run(
            action.action(_body(), __id__="compact", __event_emitter__=RecordingEmitter())
        ) is None

        event = event_module.Event()
        asyncio.run(event.event({
            "event": "chat.deleted",
            "subject": {"id": CHAT_ID, "type": "chat"},
        }))
    finally:
        sys.modules.pop("open_webui_blackhole", None)
        sys.modules.update(saved)


# ── Fix round 2: the production seam and the confirmed-empty sweep ───────────


def test_event_production_seam_is_the_host_lookup():
    """Regression: a bare Event() must sweep through host.load_live_chat_ids.
    Every other sweep test injects ``_load_live``, so they could not see that
    the production default was never assigned (the sweep silently no-op'd)."""
    from open_webui_blackhole.host import load_live_chat_ids

    module = _load_event()
    event = module.Event()
    assert event._load_live is load_live_chat_ids


def test_event_bare_instance_sweeps_through_default_seam(tmp_path, monkeypatch):
    """End to end with no injected loader: the module-level default must run."""
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)
    seen: list[set[str]] = []

    async def fake_lookup(candidate_ids):
        seen.append(set(candidate_ids))
        return {"live1"}

    # Patch the global the plugin module bound at import; __init__ reads it.
    monkeypatch.setattr(module, "load_live_chat_ids", fake_lookup)
    event = module.Event()  # no _load_live injection
    event._store_factory = lambda: store
    asyncio.run(event.event({"event": "system.startup.completed"}))
    assert seen, "the default seam never ran"
    assert store.list_entries("orphan1") == []
    assert len(store.list_entries("live1")) == 2


def test_event_sweep_confirmed_empty_live_set_removes_everything(tmp_path):
    """Single-user install: every ledger chat was deleted (folder with all of
    them). A successful lookup returning an empty set must clean up; only a
    failed lookup (None) may skip."""
    module = _load_event()
    store = _sweep_seeded_store(tmp_path)

    async def none_left(candidate_ids):
        return set()

    event = _make_event(module, store)
    event._load_live = none_left
    asyncio.run(event.event({
        "event": "folder.deleted",
        "subject": {"id": "f1", "type": "folder"},
        "data": {"folder_ids": ["f1"], "delete_contents": True},
    }))
    assert store.chat_ids() == set()
