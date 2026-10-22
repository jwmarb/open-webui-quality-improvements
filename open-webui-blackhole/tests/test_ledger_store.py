"""Storage tests for the persistent session ledger (Task 2).

Pins the stdlib SQLite store, the canonical config round-trip, the one-shot
force-compact flag, per-chat cooldown persistence, chat deletion, entry-ID
shape, and that the core imports cleanly without an Open WebUI runtime.
"""

from __future__ import annotations

import re
import sqlite3

import open_webui_blackhole
from open_webui_blackhole.config import default_config
from open_webui_blackhole.ledger import (
    ChatState,
    LedgerEntry,
    SQLiteLedgerStore,
    create_all,
    create_openwebui_store,
    make_entry_id,
)


def test_create_all_bootstraps_old_database_idempotently(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "old.db"))
    create_all(store)
    create_all(store)
    assert store.table_names() >= {
        "blackhole_ledger_entry", "blackhole_state", "blackhole_config"
    }


def test_config_round_trips_through_canonical_row(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    store.write_config(default_config())
    assert store.read_config() == default_config()


def test_cooldowns_and_force_flag_are_persisted_per_chat(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    state = ChatState(
        chat_id="c1",
        last_observer_checkpoint=7,
        force_compact=True,
        cooldowns={"observer": {"provider/model": 1000.0}},
    )
    store.save_state(state)
    assert store.consume_force_compact("c1") is True
    assert store.consume_force_compact("c1") is False
    assert store.get_state("c1").cooldowns == state.cooldowns


def test_entry_ids_match_twelve_hex(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    text = "the observer noted a decision about the parser"
    entry = LedgerEntry(
        id="",
        chat_id="c1",
        user_id="u1",
        kind="observation",
        text=text,
        source_entries=("#2", "#3"),
        created_at=1000.0,
    )
    store.append_entry(entry)
    entries = store.list_entries("c1")
    assert len(entries) == 1
    assert entries[0].text == text
    assert entries[0].source_entries == ("#2", "#3")
    assert re.fullmatch(r"^[0-9a-f]{12}$", entries[0].id)
    # make_entry_id is a deterministic 12-hex digest of the text.
    assert re.fullmatch(r"^[0-9a-f]{12}$", make_entry_id(text))
    assert make_entry_id(text) == entries[0].id


def test_delete_chat_removes_entries_state_and_cooldowns(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="reflection",
        text="a reflection on the session", created_at=1.0,
    ))
    store.save_state(ChatState(
        chat_id="c1", last_observer_checkpoint=3, force_compact=True,
        cooldowns={"observer": {"provider/model": 5.0}},
    ))
    store.delete_chat("c1")
    assert store.list_entries("c1") == []
    state = store.get_state("c1")
    assert state == ChatState.empty("c1")
    assert state.cooldowns == {}
    assert state.force_compact is False


def test_import_without_openwebui_does_not_fail():
    # Importing the core ledger module must not require open_webui to be
    # installed: it is already imported at the top of this module, and the
    # host store degrades to None when the host API is absent.
    assert hasattr(open_webui_blackhole.ledger, "SQLiteLedgerStore")
    assert create_openwebui_store() is None


def test_append_entry_identical_text_is_idempotent_latest_wins(tmp_path):
    """Appending the same text twice in one chat leaves exactly 1 row carrying the latest record."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    text = "duplicate observation"
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text=text, created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="reflection",
        text=text, created_at=2000.0,
    ))
    entries = store.list_entries("c1")
    assert len(entries) == 1
    # Latest-wins: the second append's values are what survive.
    assert entries[0].kind == "reflection"
    assert entries[0].created_at == 2000.0
    assert entries[0].id == make_entry_id(text)


def test_identical_text_in_two_chats_keeps_independent_rows(tmp_path):
    """Identical text in two different chats yields independent rows, one per chat."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    text = "shared observation text"
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text=text, created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id="u2", kind="observation",
        text=text, created_at=2000.0,
    ))
    entries_c1 = store.list_entries("c1")
    entries_c2 = store.list_entries("c2")
    assert len(entries_c1) == 1
    assert len(entries_c2) == 1
    assert entries_c1[0].chat_id == "c1"
    assert entries_c2[0].chat_id == "c2"
    # Same content hash, distinct per-chat rows.
    assert entries_c1[0].id == entries_c2[0].id == make_entry_id(text)
    assert entries_c1[0].user_id == "u1"
    assert entries_c2[0].user_id == "u2"


def test_delete_chat_leaves_other_chats_identical_entries(tmp_path):
    """Deleting one chat must not remove another chat's identically-keyed entry."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    text = "shared observation text"
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text=text, created_at=1000.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id="u2", kind="observation",
        text=text, created_at=2000.0,
    ))
    store.delete_chat("c1")
    assert store.list_entries("c1") == []
    entries_c2 = store.list_entries("c2")
    assert len(entries_c2) == 1
    assert entries_c2[0].chat_id == "c2"
    assert entries_c2[0].id == make_entry_id(text)


# ── Task 9a: meta / cursors columns ─────────────────────────────────────────


def test_meta_and_cursors_round_trip_through_sqlite_store(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    entry = LedgerEntry(
        id="a1b2c3d4e5f6",
        chat_id="c1",
        user_id="u1",
        kind="observation",
        text="the user chose Postgres",
        source_entries=("#1",),
        created_at=1000.0,
        meta={"relevance": "high", "timestamp": "2026-01-02 03:04", "token_count": 4},
    )
    store.append_entry(entry)
    entries = store.list_entries("c1")
    assert len(entries) == 1
    assert entries[0].meta == entry.meta

    state = ChatState(
        chat_id="c1",
        last_observer_checkpoint=2,
        force_compact=False,
        cooldowns={"observer": {"provider/model": 100.0}},
        cursors={"observer": 123.0, "reflector": 456.0},
    )
    store.save_state(state)
    loaded = store.get_state("c1")
    assert loaded.cursors == state.cursors
    assert loaded.cooldowns == state.cooldowns


def test_meta_and_cursors_default_to_empty_dict(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="reflection",
        text="a reflection", created_at=1.0,
    ))
    assert store.list_entries("c1")[0].meta == {}
    assert store.get_state("c1").cursors == {}
    assert ChatState.empty("c9").cursors == {}


def test_migration_adds_missing_columns_to_old_database(tmp_path):
    # Hand-build a database with the OLD schema (no meta / cursors) and one
    # row in each table, then open it with the store.
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE blackhole_ledger_entry (
                id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                user_id TEXT,
                kind TEXT NOT NULL,
                text TEXT NOT NULL,
                source_entries TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL DEFAULT 0,
                tombstoned_at REAL,
                superseded_by TEXT,
                PRIMARY KEY (chat_id, id)
            );
            CREATE TABLE blackhole_state (
                chat_id TEXT PRIMARY KEY,
                last_observer_checkpoint INTEGER,
                force_compact INTEGER NOT NULL DEFAULT 0,
                cooldowns TEXT NOT NULL DEFAULT '{}',
                updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE blackhole_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                config_json TEXT NOT NULL,
                updated_at REAL NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            "INSERT INTO blackhole_ledger_entry "
            "(id, chat_id, user_id, kind, text, source_entries, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("aabbccddeeff", "c1", "u1", "observation", "old row", "[]", 100.0),
        )
        conn.execute(
            "INSERT INTO blackhole_state "
            "(chat_id, last_observer_checkpoint, force_compact, cooldowns, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("c1", 1, 0, "{}", 200.0),
        )
        conn.commit()
    finally:
        conn.close()

    store = SQLiteLedgerStore(path)

    # The migration ran: both new columns exist.
    conn = sqlite3.connect(path)
    try:
        entry_cols = {row[1] for row in conn.execute("PRAGMA table_info(blackhole_ledger_entry)")}
        state_cols = {row[1] for row in conn.execute("PRAGMA table_info(blackhole_state)")}
    finally:
        conn.close()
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

    # Reopening the same database is harmless (idempotent migration).
    again = SQLiteLedgerStore(path)
    assert again.list_entries("c1")[0].meta == {}
    assert again.get_state("c1").cursors == {}


# ── Task 9a fix round 1: migration edge cases ──────────────────────────────


def test_ensure_tables_twice_is_harmless(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    store._ensure_tables()
    store._ensure_tables()
    store.save_state(ChatState(chat_id="c1", cursors={"reflector": 5.0}))
    assert store.get_state("c1").cursors == {"reflector": 5.0}


def test_migration_tolerates_duplicate_column_from_concurrent_opener(tmp_path, monkeypatch):
    """A second opener can add ``meta`` between our PRAGMA check and ALTER.

    Simulation: start from a fully migrated database, drop the ``meta``
    column, then monkeypatch ``sqlite3.connect`` with a proxy so the first
    ``ADD COLUMN meta`` on the store's connection is preceded by a separate
    connection that already added the column. The store's ALTER then raises
    ``duplicate column name`` and the store must open without raising.
    """
    path = str(tmp_path / "db.sqlite")
    SQLiteLedgerStore(path)  # full schema
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE blackhole_ledger_entry DROP COLUMN meta")
    conn.commit()
    conn.close()

    real_connect = sqlite3.connect
    raced = []

    class RacingConnection:
        """Proxy over the real connection: before the store's first
        ``ADD COLUMN meta`` executes, a competing connection adds it."""

        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql, *args, **kwargs):
            s = sql.strip() if isinstance(sql, str) else str(sql)
            if "ADD COLUMN meta" in s and not raced:
                raced.append(1)
                other = real_connect(path)
                other.execute(
                    "ALTER TABLE blackhole_ledger_entry "
                    "ADD COLUMN meta TEXT NOT NULL DEFAULT '{}'"
                )
                other.commit()
                other.close()
            return self._conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def racing_connect(*args, **kwargs):
        return RacingConnection(real_connect(*args, **kwargs))

    monkeypatch.setattr(sqlite3, "connect", racing_connect)
    store = SQLiteLedgerStore(path)
    entry = LedgerEntry(
        id="aabbccddeeff", chat_id="c1", user_id="u1", kind="observation",
        text="old row", created_at=100.0, meta={"relevance": "high"},
    )
    store.append_entry(entry)
    assert store.list_entries("c1")[0].meta == {"relevance": "high"}

# ── Task 13: delete_user / has_config ────────────────────────────────────────


def _seed_user_data(store: SQLiteLedgerStore) -> None:
    """u1 owns c1+c2 (with state rows); u2 owns c3."""
    store.append_entry(LedgerEntry(
        id="", chat_id="c1", user_id="u1", kind="observation",
        text="u1 c1", created_at=1.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c2", user_id="u1", kind="observation",
        text="u1 c2", created_at=2.0,
    ))
    store.save_state(ChatState(chat_id="c1", last_observer_checkpoint=5))
    store.save_state(ChatState(chat_id="c2", force_compact=True))
    store.append_entry(LedgerEntry(
        id="", chat_id="c3", user_id="u2", kind="observation",
        text="u2 c3", created_at=3.0,
    ))
    store.save_state(ChatState(chat_id="c3", last_observer_checkpoint=9))


def test_delete_user_removes_only_that_users_data(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)
    store.delete_user("u1")
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert store.get_state("c2") == ChatState.empty("c2")
    # u2's data is untouched.
    assert [e.text for e in store.list_entries("c3")] == ["u2 c3"]
    assert store.get_state("c3").last_observer_checkpoint == 9


def test_delete_user_empty_id_is_noop(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)
    # Rows with a NULL user_id and with a '' user_id must both survive.
    store.append_entry(LedgerEntry(
        id="", chat_id="c5", user_id=None, kind="observation",
        text="null user", created_at=4.0,
    ))
    store.append_entry(LedgerEntry(
        id="", chat_id="c5", user_id="", kind="observation",
        text="empty user", created_at=5.0,
    ))
    store.delete_user("")
    assert [e.text for e in store.list_entries("c5")] == ["null user", "empty user"]
    assert [e.text for e in store.list_entries("c1")] == ["u1 c1"]
    assert store.get_state("c1").last_observer_checkpoint == 5


def test_delete_user_leaves_config_untouched(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)
    store.write_config(default_config())
    store.delete_user("u1")
    assert store.has_config() is True
    assert store.read_config() == default_config()


def test_has_config_false_before_write_true_after(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    assert store.has_config() is False
    store.write_config(default_config())
    assert store.has_config() is True


# ── Task 13 fix round 1: chat_ids / delete_orphans ──────────────────────────


def test_chat_ids_covers_both_tables(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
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


def test_delete_orphans_removes_only_non_live_chats(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)  # c1, c2 (u1), c3 (u2)
    store.write_config(default_config())
    removed = store.delete_orphans({"c3"})
    assert removed == 2
    assert store.list_entries("c1") == []
    assert store.list_entries("c2") == []
    assert store.get_state("c1") == ChatState.empty("c1")
    assert store.get_state("c2") == ChatState.empty("c2")
    # The live chat is intact, and blackhole_config survived.
    assert [e.text for e in store.list_entries("c3")] == ["u2 c3"]
    assert store.get_state("c3").last_observer_checkpoint == 9
    assert store.has_config() is True


def test_delete_orphans_empty_live_set_is_noop(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)
    store.write_config(default_config())
    assert store.delete_orphans(set()) == 0
    assert store.chat_ids() == {"c1", "c2", "c3"}
    assert store.has_config() is True


def test_delete_orphans_no_orphans_returns_zero(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    create_all(store)
    _seed_user_data(store)
    assert store.delete_orphans({"c1", "c2", "c3"}) == 0
    assert store.chat_ids() == {"c1", "c2", "c3"}


def test_delete_orphans_chunks_over_500_orphan_chats(tmp_path, monkeypatch):
    """1,200 orphan chats are removed in DELETE chunks bounded at 500 ids."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    total = 1200
    live = {f"live{i:03d}" for i in range(3)}
    with store._connect() as conn:
        for i in range(total):
            chat_id = f"chat{i:04d}"
            conn.execute(
                "INSERT INTO blackhole_ledger_entry "
                "(id, chat_id, user_id, kind, text, source_entries, created_at) "
                "VALUES (?, ?, ?, 'observation', ?, '[]', 0)",
                (make_entry_id(f"orphan text {i}"), chat_id, "u1", f"orphan text {i}"),
            )
            conn.execute(
                "INSERT INTO blackhole_state "
                "(chat_id, last_observer_checkpoint, force_compact, cooldowns, updated_at, cursors) "
                "VALUES (?, 1, 0, '{}', 0, '{}')",
                (chat_id,),
            )
        for chat_id in live:
            conn.execute(
                "INSERT INTO blackhole_ledger_entry "
                "(id, chat_id, user_id, kind, text, source_entries, created_at) "
                "VALUES (?, ?, ?, 'observation', ?, '[]', 0)",
                (make_entry_id(f"live text {chat_id}"), chat_id, "u1", f"live text {chat_id}"),
            )

    chunk_sizes: list[int] = []
    real_connect = sqlite3.connect

    class SpyConnection:
        """Proxy over the real connection: records DELETE parameter counts."""

        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql, *args, **kwargs):
            statement = sql.strip() if isinstance(sql, str) else str(sql)
            if statement.startswith("DELETE") and args:
                chunk_sizes.append(len(args[0]))
            return self._conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def spy_connect(*args, **kwargs):
        return SpyConnection(real_connect(*args, **kwargs))

    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    removed = store.delete_orphans(live)
    assert removed == total
    # Chunked: each chunk issues one DELETE per table, so the recorded sizes
    # appear in pairs; at least ceil(1200/500) chunks per table, each bounded
    # at 500 ids.
    assert sum(chunk_sizes) == 2 * total
    assert len(chunk_sizes) >= 6
    assert all(size <= 500 for size in chunk_sizes)
    # Live chats survive; orphans are gone from both tables.
    for chat_id in live:
        assert len(store.list_entries(chat_id)) == 1
    assert store.list_entries("chat0000") == []
    assert store.get_state("chat0000") == ChatState.empty("chat0000")



def test_delete_orphans_allow_empty_confirms_total_cleanup(tmp_path):
    from open_webui_blackhole.config import default_config
    store = SQLiteLedgerStore(str(tmp_path / "l.db"))
    store.write_config(default_config())
    for chat in ("c1", "c2"):
        store.append_entry(LedgerEntry(id="", chat_id=chat, user_id=None, kind="observation",
                                       text=f"note for {chat}", source_entries=("#1",)))
    assert store.delete_orphans(set()) == 0          # default: guard holds
    assert store.chat_ids() == {"c1", "c2"}
    assert store.delete_orphans(set(), allow_empty=True) == 2
    assert store.chat_ids() == set()
    assert store.has_config()                         # config never touched
