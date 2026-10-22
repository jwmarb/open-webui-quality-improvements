"""Tests for the Open WebUI host ledger store (Task 9a, fix round 1).

Exercises the real ``create_openwebui_store`` factory through a fake
``open_webui.internal.db`` host module (a fresh declarative ``Base`` plus a
SQLite engine) so the host store runs under real SQLAlchemy. Each test gets a
fresh ``Base`` so table registrations never leak between tests.
"""

from __future__ import annotations

from dataclasses import replace

import logging
import sys
import types

import asyncio
import contextlib

import pytest

sqlalchemy = pytest.importorskip("sqlalchemy")
import sqlalchemy.orm  # noqa: E402

from open_webui_blackhole import ledger  # noqa: E402
from open_webui_blackhole.config import default_config  # noqa: E402
from open_webui_blackhole.ledger import (  # noqa: E402
    ChatState,
    LedgerEntry,
    create_openwebui_store,
    make_entry_id,
)


def _install_fake_host(tmp_path, monkeypatch) -> "sqlalchemy.engine.Engine":
    """A fresh declarative Base + SQLite engine behind the host import path."""
    base = sqlalchemy.orm.declarative_base()
    engine = sqlalchemy.create_engine(f"sqlite:///{tmp_path / 'host.db'}")
    db = types.ModuleType("open_webui.internal.db")
    db.Base = base
    db.engine = engine
    monkeypatch.setitem(sys.modules, "open_webui", types.ModuleType("open_webui"))
    monkeypatch.setitem(sys.modules, "open_webui.internal", types.ModuleType("open_webui.internal"))
    monkeypatch.setitem(sys.modules, "open_webui.internal.db", db)
    return engine


def _open_store(tmp_path, monkeypatch) -> ledger._OpenWebUILedgerStore:
    _install_fake_host(tmp_path, monkeypatch)
    store = create_openwebui_store()
    assert store is not None
    return store


# ── Regression: explicit column order in the host readers ────────────────────


def test_state_round_trip_regression(tmp_path, monkeypatch):
    """get_state must read cursors from the cursors column, not updated_at."""
    store = _open_store(tmp_path, monkeypatch)
    state = ChatState(
        chat_id="c1",
        last_observer_checkpoint=2,
        force_compact=True,
        cooldowns={"observer": {"m": 99.0}},
        cursors={"reflector": 12.0},
    )
    store.save_state(state)
    loaded = store.get_state("c1")
    assert loaded.cursors == {"reflector": 12.0}
    assert loaded.cooldowns == {"observer": {"m": 99.0}}
    assert loaded.force_compact is True
    assert loaded.last_observer_checkpoint == 2
    assert loaded.chat_id == "c1"


def test_get_state_unknown_chat_is_empty(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    assert store.get_state("nope") == ChatState.empty("nope")


def test_entries_round_trip_including_meta_source_and_tombstone(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    entry = LedgerEntry(
        id="a1b2c3d4e5f6",
        chat_id="c1",
        user_id="u1",
        kind="observation",
        text="the user chose Postgres",
        source_entries=("#1", "#2"),
        created_at=1000.0,
        meta={"relevance": "high", "timestamp": "2026-01-02 03:04", "token_count": 4},
    )
    store.append_entry(entry)
    tomb = replace(entry, tombstoned_at=2000.0)
    store.append_entry(tomb)
    loaded = store.list_entries("c1")
    assert len(loaded) == 1
    assert loaded[0] == tomb
    assert loaded[0].meta == entry.meta
    assert loaded[0].source_entries == ("#1", "#2")
    assert loaded[0].tombstoned_at == 2000.0


def test_composite_key_same_text_in_two_chats_and_reappend_replaces(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    text = "shared observation text"
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text=text, created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id="u2", kind="observation",
        text=text, created_at=2000.0,
    ))
    assert len(store.list_entries("c1")) == 1
    assert len(store.list_entries("c2")) == 1
    # A same-chat re-append replaces the row (latest wins).
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="reflection",
        text=text, created_at=3000.0,
    ))
    c1 = store.list_entries("c1")
    assert len(c1) == 1
    assert c1[0].kind == "reflection"
    assert c1[0].created_at == 3000.0
    assert len(store.list_entries("c2")) == 1


def test_delete_chat_removes_only_that_chat(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    text = "shared observation text"
    for chat, user in (("c1", "u1"), ("c2", "u2")):
        store.append_entry(LedgerEntry(
            id="", chat_id=chat, user_id=user, kind="observation",
            text=text, created_at=1.0,
        ))
        store.save_state(ChatState(chat_id=chat, force_compact=True))
    store.delete_chat("c1")
    assert store.list_entries("c1") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert len(store.list_entries("c2")) == 1
    assert store.get_state("c2").force_compact is True


def test_consume_force_compact_is_one_shot(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    store.save_state(ChatState(chat_id="c1", force_compact=True))
    assert store.consume_force_compact("c1") is True
    assert store.consume_force_compact("c1") is False
    assert store.consume_force_compact("nope") is False
    assert store.get_state("c1").force_compact is False


def test_config_round_trips(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    store.write_config(default_config())
    assert store.read_config() == default_config()


# ── Migration of an old host schema ──────────────────────────────────────────

_OLD_SCHEMA_SQL = """
CREATE TABLE blackhole_ledger_entry (
    id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    user_id TEXT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    source_entries TEXT NOT NULL DEFAULT '[]',
    created_at FLOAT,
    tombstoned_at FLOAT,
    superseded_by TEXT,
    PRIMARY KEY (chat_id, id)
);
CREATE TABLE blackhole_state (
    chat_id TEXT PRIMARY KEY,
    last_observer_checkpoint INTEGER,
    force_compact INTEGER NOT NULL DEFAULT 0,
    cooldowns TEXT NOT NULL DEFAULT '{}',
    updated_at FLOAT
);
CREATE TABLE blackhole_config (
    id INTEGER PRIMARY KEY,
    config_json TEXT NOT NULL,
    updated_at FLOAT
);
"""


def _seed_old_host_schema(engine) -> None:
    with engine.begin() as conn:
        for statement in _OLD_SCHEMA_SQL.strip().split(";"):
            if statement.strip():
                conn.execute(sqlalchemy.text(statement))
        conn.execute(sqlalchemy.text(
            "INSERT INTO blackhole_ledger_entry "
            "(id, chat_id, user_id, kind, text, source_entries, created_at) "
            "VALUES ('aabbccddeeff', 'c1', 'u1', 'observation', 'old row', '[]', 100.0)"
        ))
        conn.execute(sqlalchemy.text(
            "INSERT INTO blackhole_state "
            "(chat_id, last_observer_checkpoint, force_compact, cooldowns, updated_at) "
            "VALUES ('c1', 1, 0, '{}', 200.0)"
        ))


def test_migration_from_old_host_schema(tmp_path, monkeypatch):
    engine = _install_fake_host(tmp_path, monkeypatch)
    _seed_old_host_schema(engine)
    store = create_openwebui_store()
    assert store is not None
    inspector = sqlalchemy.inspect(engine)
    entry_cols = {c["name"] for c in inspector.get_columns("blackhole_ledger_entry")}
    state_cols = {c["name"] for c in inspector.get_columns("blackhole_state")}
    assert "meta" in entry_cols
    assert "cursors" in state_cols
    # The old rows read back with the new columns defaulting to {}.
    entries = store.list_entries("c1")
    assert len(entries) == 1
    assert entries[0].id == "aabbccddeeff"
    assert entries[0].meta == {}
    state = store.get_state("c1")
    assert state.cursors == {}
    assert state.last_observer_checkpoint == 1
    # A second factory call on the migrated schema is harmless.
    again = create_openwebui_store()
    assert again is not None
    assert again.list_entries("c1")[0].meta == {}
    assert again.get_state("c1").cursors == {}


def test_migration_failure_degrades_to_none_and_logs(tmp_path, monkeypatch, caplog):
    engine = _install_fake_host(tmp_path, monkeypatch)
    _seed_old_host_schema(engine)
    monkeypatch.setattr(
        ledger._OpenWebUILedgerStore, "_migrate_columns", lambda self: None
    )
    with caplog.at_level(logging.WARNING, logger="open_webui_blackhole.ledger"):
        store = create_openwebui_store()
    assert store is None
    assert any("migration" in record.message.lower() for record in caplog.records)


# ── Task 13: delete_user / has_config ────────────────────────────────────────


def test_delete_user_removes_only_that_users_data(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    for chat, user in (("c1", "u1"), ("c2", "u1"), ("c3", "u2")):
        store.append_entry(LedgerEntry(
            id="", chat_id=chat, user_id=user, kind="observation",
            text=f"{user} {chat}", created_at=1.0,
        ))
        store.save_state(ChatState(chat_id=chat, last_observer_checkpoint=3))
    store.delete_user("u1")
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert store.get_state("c2") == ChatState.empty("c2")
    # u2's data is untouched.
    assert [e.text for e in store.list_entries("c3")] == ["u2 c3"]
    assert store.get_state("c3").last_observer_checkpoint == 3


def test_delete_user_empty_id_is_noop(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text="u1 c1", created_at=1.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id=None, kind="observation",
        text="null user", created_at=2.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c3", user_id="", kind="observation",
        text="empty user", created_at=3.0,
    ))
    store.delete_user("")
    assert [e.text for e in store.list_entries("c1")] == ["u1 c1"]
    assert [e.text for e in store.list_entries("c2")] == ["null user"]
    assert [e.text for e in store.list_entries("c3")] == ["empty user"]


def test_has_config_false_before_write_true_after(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    assert store.has_config() is False
    store.write_config(default_config())
    assert store.has_config() is True
    store.delete_user("u1")  # never touches blackhole_config
    assert store.has_config() is True


# ── Task 13 fix round 1: chat_ids / delete_orphans ──────────────────────────


def test_chat_ids_covers_both_tables(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text="entry only chat", created_at=1.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id="u1", kind="observation",
        text="both tables chat", created_at=2.0,
    ))
    store.save_state(ChatState(chat_id="c3", last_observer_checkpoint=1))
    assert store.chat_ids() == {"c1", "c2", "c3"}


def test_delete_orphans_removes_only_non_live_chats(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    for chat, user in (("c1", "u1"), ("c2", "u1"), ("c3", "u2")):
        store.append_entry(LedgerEntry(
            id="", chat_id=chat, user_id=user, kind="observation",
            text=f"{user} {chat}", created_at=1.0,
        ))
        store.save_state(ChatState(chat_id=chat, last_observer_checkpoint=3))
    store.write_config(default_config())
    removed = store.delete_orphans({"c3"})
    assert removed == 2
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert store.get_state("c2") == ChatState.empty("c2")
    # The live chat is intact, and blackhole_config survived.
    assert [e.text for e in store.list_entries("c3")] == ["u2 c3"]
    assert store.get_state("c3").last_observer_checkpoint == 3
    assert store.has_config() is True


def test_delete_orphans_empty_live_set_is_noop(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    for chat, user in (("c1", "u1"), ("c2", "u2")):
        store.append_entry(LedgerEntry(
            id="", chat_id=chat, user_id=user, kind="observation",
            text=f"{user} {chat}", created_at=1.0,
        ))
        store.save_state(ChatState(chat_id=chat, last_observer_checkpoint=3))
    store.write_config(default_config())
    assert store.delete_orphans(set()) == 0
    assert store.chat_ids() == {"c1", "c2"}
    assert store.has_config() is True


def test_delete_orphans_no_orphans_returns_zero(tmp_path, monkeypatch):
    store = _open_store(tmp_path, monkeypatch)
    for chat, user in (("c1", "u1"), ("c2", "u2")):
        store.append_entry(LedgerEntry(
            id="", chat_id=chat, user_id=user, kind="observation",
            text=f"{user} {chat}", created_at=1.0,
        ))
    assert store.delete_orphans({"c1", "c2"}) == 0
    assert store.chat_ids() == {"c1", "c2"}


def test_delete_orphans_chunks_over_500_orphan_chats(tmp_path, monkeypatch):
    """1,200 orphan chats are all removed in one chunked call."""
    store = _open_store(tmp_path, monkeypatch)
    total = 1200
    live = {f"live{i:03d}" for i in range(3)}
    with store._engine.begin() as conn:
        for i in range(total):
            chat_id = f"chat{i:04d}"
            conn.execute(store._entry.insert().values(
                id=make_entry_id(f"orphan text {i}"), chat_id=chat_id,
                user_id="u1", kind="observation", text=f"orphan text {i}",
            ))
            conn.execute(store._state.insert().values(
                chat_id=chat_id, last_observer_checkpoint=1,
            ))
        for chat_id in live:
            conn.execute(store._entry.insert().values(
                id=make_entry_id(f"live text {chat_id}"), chat_id=chat_id,
                user_id="u1", kind="observation", text=f"live text {chat_id}",
            ))
    removed = store.delete_orphans(live)
    assert removed == total
    for chat_id in live:
        assert len(store.list_entries(chat_id)) == 1
    assert store.list_entries("chat0000") == []
    assert store.get_state("chat0000") == ChatState.empty("chat0000")


# ── Task 13 fix round 1: host.load_live_chat_ids ─────────────────────────────


def _install_fake_chat_host(
    tmp_path, monkeypatch, live_ids, chunk_sizes: list[int]
) -> None:
    """Fake ``open_webui`` modules behind ``load_live_chat_ids``.

    ``aiosqlite`` is not installed in this environment, so the fake
    ``get_async_db_context`` bridges a real *synchronous* SQLAlchemy engine:
    the chunked ``IN`` queries still run real SQL against a seeded chats
    table, and every executed statement is recorded in ``chunk_sizes`` by
    reading the IN-list off the compiled statement.
    """
    base = sqlalchemy.orm.declarative_base()

    class Chat(base):
        __tablename__ = "chats"
        id = sqlalchemy.Column(sqlalchemy.String, primary_key=True)

    engine = sqlalchemy.create_engine(f"sqlite:///{tmp_path / 'host_chats.db'}")
    with engine.begin() as conn:
        base.metadata.create_all(conn)
        for chat_id in live_ids:
            conn.execute(sqlalchemy.insert(Chat.__table__).values(id=chat_id))

    class FakeResult:
        def __init__(self, values) -> None:
            self._values = values

        def scalars(self):
            return self

        def all(self):
            return list(self._values)

    class FakeSession:
        async def execute(self, stmt):
            chunk_sizes.append(len(stmt.whereclause.right.value))
            with engine.connect() as conn:
                rows = conn.execute(stmt).fetchall()
            return FakeResult([row[0] for row in rows])

    @contextlib.asynccontextmanager
    async def get_async_db_context():
        yield FakeSession()

    db = types.ModuleType("open_webui.internal.db")
    db.get_async_db_context = get_async_db_context
    chats_mod = types.ModuleType("open_webui.models.chats")
    chats_mod.Chat = Chat
    monkeypatch.setitem(sys.modules, "open_webui", types.ModuleType("open_webui"))
    monkeypatch.setitem(sys.modules, "open_webui.internal", types.ModuleType("open_webui.internal"))
    monkeypatch.setitem(sys.modules, "open_webui.internal.db", db)
    monkeypatch.setitem(sys.modules, "open_webui.models", types.ModuleType("open_webui.models"))
    monkeypatch.setitem(sys.modules, "open_webui.models.chats", chats_mod)


def test_load_live_chat_ids_returns_only_existing_and_chunks(tmp_path, monkeypatch):
    """1,200 candidates query the host in chunks of 500; only live ids come back."""
    from open_webui_blackhole.host import load_live_chat_ids

    live_ids = {f"existing{i:04d}" for i in range(1000)}
    chunk_sizes: list[int] = []
    _install_fake_chat_host(tmp_path, monkeypatch, live_ids, chunk_sizes)
    candidates = [f"existing{i:04d}" for i in range(1000)] + [f"gone{i:04d}" for i in range(200)]
    result = asyncio.run(load_live_chat_ids(candidates))
    assert result == live_ids
    assert chunk_sizes == [500, 500, 200]


def test_load_live_chat_ids_empty_candidates_is_empty_set(tmp_path, monkeypatch):
    from open_webui_blackhole.host import load_live_chat_ids

    chunk_sizes: list[int] = []
    _install_fake_chat_host(tmp_path, monkeypatch, {"c1"}, chunk_sizes)
    assert asyncio.run(load_live_chat_ids([])) == set()
    assert chunk_sizes == []  # no query at all


def test_load_live_chat_ids_none_without_host():
    """With the host absent the lookup degrades to None, not an empty set."""
    from open_webui_blackhole.host import load_live_chat_ids

    assert "open_webui.models.chats" not in sys.modules
    assert asyncio.run(load_live_chat_ids({"c1", "c2"})) is None


def test_load_live_chat_ids_none_on_session_error(tmp_path, monkeypatch):
    """A host that raises mid-query degrades to None (never an empty set)."""
    from open_webui_blackhole.host import load_live_chat_ids

    import sqlalchemy as sa

    base = sa.orm.declarative_base()

    class Chat(base):
        __tablename__ = "chats"
        id = sa.Column(sa.String, primary_key=True)

    @contextlib.asynccontextmanager
    async def get_async_db_context():
        raise RuntimeError("host db down")
        yield  # pragma: no cover

    db = types.ModuleType("open_webui.internal.db")
    db.get_async_db_context = get_async_db_context
    chats_mod = types.ModuleType("open_webui.models.chats")
    chats_mod.Chat = Chat
    monkeypatch.setitem(sys.modules, "open_webui", types.ModuleType("open_webui"))
    monkeypatch.setitem(sys.modules, "open_webui.internal", types.ModuleType("open_webui.internal"))
    monkeypatch.setitem(sys.modules, "open_webui.internal.db", db)
    monkeypatch.setitem(sys.modules, "open_webui.models", types.ModuleType("open_webui.models"))
    monkeypatch.setitem(sys.modules, "open_webui.models.chats", chats_mod)
    assert asyncio.run(load_live_chat_ids({"c1"})) is None



def test_host_delete_orphans_allow_empty(tmp_path, monkeypatch):
    _install_fake_host(tmp_path, monkeypatch)
    from open_webui_blackhole.ledger import LedgerEntry, create_openwebui_store
    store = create_openwebui_store()
    assert store is not None
    store.append_entry(LedgerEntry(id="", chat_id="gone", user_id=None, kind="observation",
                                   text="orphaned note", source_entries=("#1",)))
    assert store.delete_orphans(set()) == 0
    assert store.chat_ids() == {"gone"}
    assert store.delete_orphans(set(), allow_empty=True) == 1
    assert store.chat_ids() == set()
