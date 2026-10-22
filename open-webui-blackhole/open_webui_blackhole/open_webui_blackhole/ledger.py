"""Persistent session ledger and canonical configuration storage.

Host-neutral storage for the blackhole port. The production path is a stdlib
``sqlite3`` implementation (``SQLiteLedgerStore``); when running inside Open
WebUI the host-provided SQLAlchemy engine is used instead via
``create_openwebui_store``. Nothing here imports ``open_webui`` or
``sqlalchemy`` at module top level — those imports are guarded inside
``create_openwebui_store`` so unit tests run without an OWUI runtime.

The three tables match the spec exactly::

    blackhole_ledger_entry  id(12-hex), chat_id, user_id, kind, text,
                            source_entries(JSON), created_at, tombstoned_at,
                            superseded_by
    blackhole_state         chat_id, last_observer_checkpoint, force_compact,
                            cooldowns(JSON worker -> model_id -> epoch),
                            updated_at
    blackhole_config        single-row canonical merged Valves JSON
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Collection, Iterator, Protocol, runtime_checkable

from .config import (
    BlackholeConfig,
    config_to_json,
    default_config,
    parse_config,
)

__all__ = [
    "ChatState",
    "LedgerEntry",
    "LedgerStore",
    "SQLiteLedgerStore",
    "create_all",
    "create_openwebui_store",
    "make_entry_id",
]

# A deterministic entry id is the first 12 hex chars of a sha256 digest.
_ENTRY_ID_LENGTH = 12

#: One DELETE statement carries at most this many chat ids; larger orphan
#: sets are removed in successive chunks so no huge IN-list is built.
_ORPHAN_CHUNK_SIZE = 500

# ── Data model ────────────────────────────────────────────────────────────────


@dataclass
class LedgerEntry:
    """A single ledger record — an observation or a reflection.

    ``id`` may be left empty when the entry is created; ``append_entry`` then
    derives it deterministically from ``text`` via :func:`make_entry_id`.
    """

    id: str
    chat_id: str
    user_id: str | None
    kind: str
    text: str
    source_entries: tuple[str, ...] = ()
    created_at: float = 0.0
    tombstoned_at: float | None = None
    superseded_by: str | None = None
    meta: dict[str, object] = field(default_factory=dict)


@dataclass
class ChatState:
    """Per-chat worker state: checkpoint, one-shot force flag, cooldowns.

    ``cooldowns`` is keyed ``worker -> model_id -> epoch``.
    """

    chat_id: str
    last_observer_checkpoint: int | None = None
    force_compact: bool = False
    cooldowns: dict[str, dict[str, float]] = field(default_factory=dict)
    cursors: dict[str, float] = field(default_factory=dict)

    @classmethod
    def empty(cls, chat_id: str) -> "ChatState":
        """A fresh empty state: no checkpoint, no force flag, no cooldowns."""
        return cls(chat_id=chat_id)


# ── Store protocol ────────────────────────────────────────────────────────────


@runtime_checkable
class LedgerStore(Protocol):
    """The storage interface shared by the SQLite and Open WebUI stores."""

    def append_entry(self, entry: LedgerEntry) -> None: ...

    def list_entries(self, chat_id: str) -> list[LedgerEntry]: ...

    def get_state(self, chat_id: str) -> ChatState: ...

    def save_state(self, state: ChatState) -> None: ...

    def consume_force_compact(self, chat_id: str) -> bool: ...

    def write_config(self, config: BlackholeConfig) -> None: ...

    def read_config(self) -> BlackholeConfig: ...

    def delete_chat(self, chat_id: str) -> None: ...

    def delete_user(self, user_id: str) -> None: ...

    def has_config(self) -> bool: ...

    def chat_ids(self) -> set[str]: ...

    def delete_orphans(self, live_chat_ids: Collection[str], allow_empty: bool = False) -> int: ...

    def table_names(self) -> set[str]: ...

# ── Shared serialization helpers ──────────────────────────────────────────────


def make_entry_id(text: str) -> str:
    """A deterministic 12-hex-char entry id derived from the entry text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_ENTRY_ID_LENGTH]


def _dump_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _load_json(value: Any) -> Any:
    """Parse a stored JSON text value; non-text values load as ``None``.

    Total over whatever a row may hold (both stores feed positional rows),
    so a NULL, a float, or any other non-text value degrades to ``None``
    instead of raising ``TypeError`` out of ``json.loads``.
    """
    if not isinstance(value, (str, bytes, bytearray)):
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, ValueError):
        return None


def _row_to_entry(row: Any) -> LedgerEntry:
    source = _load_json(row[5])
    meta = _load_json(row[9])
    return LedgerEntry(
        id=row[0],
        chat_id=row[1],
        user_id=row[2],
        kind=row[3],
        text=row[4],
        source_entries=tuple(source) if isinstance(source, list) else (),
        created_at=row[6],
        tombstoned_at=row[7],
        superseded_by=row[8],
        meta=meta if isinstance(meta, dict) else {},
    )


def _row_to_state(row: Any) -> ChatState:
    cooldowns = _load_json(row[3])
    cursors = _load_json(row[4])
    return ChatState(
        chat_id=row[0],
        last_observer_checkpoint=row[1],
        force_compact=bool(row[2]),
        cooldowns=cooldowns if isinstance(cooldowns, dict) else {},
        cursors=cursors if isinstance(cursors, dict) else {},
    )


# ── stdlib SQLite store ───────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS blackhole_ledger_entry (
    id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    user_id TEXT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    source_entries TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL DEFAULT 0,
    tombstoned_at REAL,
    superseded_by TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (chat_id, id)
);
CREATE TABLE IF NOT EXISTS blackhole_state (
    chat_id TEXT PRIMARY KEY,
    last_observer_checkpoint INTEGER,
    force_compact INTEGER NOT NULL DEFAULT 0,
    cooldowns TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0,
    cursors TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS blackhole_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    config_json TEXT NOT NULL,
    updated_at REAL NOT NULL DEFAULT 0
);
"""


class SQLiteLedgerStore:
    """A stdlib ``sqlite3``-backed ledger store."""

    def __init__(self, path: str) -> None:
        self._path = path
        # An old database lacking the blackhole tables must bootstrap before the
        # first read or write; CREATE TABLE IF NOT EXISTS makes this idempotent.
        self._ensure_tables()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path)
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _ensure_tables(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            # CREATE TABLE IF NOT EXISTS does not add columns to an existing
            # table; add the JSON columns to databases that predate them.
            self._migrate_columns(conn)

    @staticmethod
    def _migrate_columns(conn: sqlite3.Connection) -> None:
        """Add the ``meta`` / ``cursors`` columns to old tables; idempotent.

        A concurrent opener can add the same column between the PRAGMA check
        and the ALTER; ``duplicate column name`` is then re-checked against
        ``PRAGMA table_info`` and treated as success, anything else re-raises.
        """
        for table, column in (("blackhole_ledger_entry", "meta"), ("blackhole_state", "cursors")):
            names = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column in names:
                continue
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise
                names = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in names:
                    raise

    def append_entry(self, entry: LedgerEntry) -> None:
        """Insert or upsert a ledger entry.

        The entry id is a content hash (the first 12 hex chars of ``sha256(text)``)
        and is unique per ``(chat_id, id)`` — identical text in different chats
        yields independent rows.  Re-appending identical text within the same
        chat is an idempotent latest-wins upsert (``INSERT OR REPLACE`` keyed on
        ``(chat_id, id)``).
        """
        entry_id = entry.id or make_entry_id(entry.text)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO blackhole_ledger_entry
                    (id, chat_id, user_id, kind, text, source_entries,
                     created_at, tombstoned_at, superseded_by, meta)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    entry.chat_id,
                    entry.user_id,
                    entry.kind,
                    entry.text,
                    _dump_json(list(entry.source_entries)),
                    entry.created_at,
                    entry.tombstoned_at,
                    entry.superseded_by,
                    _dump_json(entry.meta),
                ),
            )

    def list_entries(self, chat_id: str) -> list[LedgerEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, chat_id, user_id, kind, text, source_entries,
                       created_at, tombstoned_at, superseded_by, meta
                FROM blackhole_ledger_entry
                WHERE chat_id = ?
                ORDER BY created_at, id
                """,
                (chat_id,),
            ).fetchall()
        return [_row_to_entry(row) for row in rows]

    def get_state(self, chat_id: str) -> ChatState:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT chat_id, last_observer_checkpoint, force_compact,
                       cooldowns, cursors
                FROM blackhole_state
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()
        if row is None:
            return ChatState.empty(chat_id)
        return _row_to_state(row)

    def save_state(self, state: ChatState) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO blackhole_state
                    (chat_id, last_observer_checkpoint, force_compact,
                     cooldowns, cursors, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    last_observer_checkpoint = excluded.last_observer_checkpoint,
                    force_compact = excluded.force_compact,
                    cooldowns = excluded.cooldowns,
                    cursors = excluded.cursors,
                    updated_at = excluded.updated_at
                """,
                (
                    state.chat_id,
                    state.last_observer_checkpoint,
                    1 if state.force_compact else 0,
                    _dump_json(state.cooldowns),
                    _dump_json(state.cursors),
                    time.time(),
                ),
            )

    def consume_force_compact(self, chat_id: str) -> bool:
        # One-shot: the first call returns True and clears the flag; the second
        # call (and any for a chat with no state) returns False.
        with self._connect() as conn:
            row = conn.execute(
                "SELECT force_compact FROM blackhole_state WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            if row is None or not row[0]:
                return False
            conn.execute(
                "UPDATE blackhole_state SET force_compact = 0 WHERE chat_id = ?",
                (chat_id,),
            )
            return True

    def write_config(self, config: BlackholeConfig) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO blackhole_config (id, config_json, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (config_to_json(config), time.time()),
            )

    def read_config(self) -> BlackholeConfig:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT config_json FROM blackhole_config WHERE id = 1"
            ).fetchone()
        if row is None:
            return default_config()
        return parse_config(row[0])

    def delete_chat(self, chat_id: str) -> None:
        # Removes the chat's entries, its state row, and (with it) its cooldowns.
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM blackhole_ledger_entry WHERE chat_id = ?",
                (chat_id,),
            )
            conn.execute(
                "DELETE FROM blackhole_state WHERE chat_id = ?",
                (chat_id,),
            )

    def delete_user(self, user_id: str) -> None:
        """Remove all ledger data owned by ``user_id`` in one transaction.

        Deletes the user's entries and the state rows of the chats those
        entries belonged to. ``blackhole_config`` is never touched. An
        empty ``user_id`` is a no-op so a malformed event can't wipe rows.
        """
        if not user_id:
            return
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT chat_id FROM blackhole_ledger_entry WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            chat_ids = [row[0] for row in rows]
            conn.execute(
                "DELETE FROM blackhole_ledger_entry WHERE user_id = ?",
                (user_id,),
            )
            if chat_ids:
                placeholders = ",".join("?" * len(chat_ids))
                conn.execute(
                    f"DELETE FROM blackhole_state WHERE chat_id IN ({placeholders})",
                    chat_ids,
                )

    def chat_ids(self) -> set[str]:
        """Distinct chat ids across the entry and state tables."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT chat_id FROM blackhole_ledger_entry"
            ).fetchall()
            rows.extend(
                conn.execute("SELECT DISTINCT chat_id FROM blackhole_state").fetchall()
            )
        return {row[0] for row in rows}

    def delete_orphans(self, live_chat_ids: Collection[str], allow_empty: bool = False) -> int:
        """Delete every entry and state row whose chat is not in ``live_chat_ids``.

        The caller supplies the live set, so the store stays host-agnostic;
        ``blackhole_config`` is never touched. An empty ``live_chat_ids`` is
        a no-op that returns 0: an empty or failed host lookup must never
        wipe the whole ledger. A caller that has *confirmed* the empty set
        (a successful host lookup that found none of the ledger's chats)
        passes ``allow_empty=True`` to delete every row. Returns the number of distinct chat ids removed,
        deleting in chunks of ``_ORPHAN_CHUNK_SIZE`` ids.
        """
        if not live_chat_ids and not allow_empty:
            return 0
        with self._connect() as conn:
            live = set(live_chat_ids)
            known = {
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT chat_id FROM blackhole_ledger_entry"
                ).fetchall()
            }
            known.update(
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT chat_id FROM blackhole_state"
                ).fetchall()
            )
            orphans = sorted(known - live)
            if not orphans:
                return 0
            for start in range(0, len(orphans), _ORPHAN_CHUNK_SIZE):
                chunk = orphans[start : start + _ORPHAN_CHUNK_SIZE]
                placeholders = ",".join("?" * len(chunk))
                conn.execute(
                    f"DELETE FROM blackhole_ledger_entry WHERE chat_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM blackhole_state WHERE chat_id IN ({placeholders})",
                    chunk,
                )
        return len(orphans)

    def has_config(self) -> bool:
        """True when a ``blackhole_config`` row with id 1 exists."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM blackhole_config WHERE id = 1"
            ).fetchone()
        return row is not None

    def table_names(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        return {row[0] for row in rows}


# ── Bootstrap ─────────────────────────────────────────────────────────────────


def create_all(store: LedgerStore) -> None:
    """Ensure the ledger tables exist; idempotent and safe to repeat."""
    if isinstance(store, SQLiteLedgerStore):
        store._ensure_tables()
    elif isinstance(store, _OpenWebUILedgerStore):
        store._create_all()
    else:
        raise TypeError(f"Unknown ledger store type: {type(store)!r}")


# ── Open WebUI (host-provided SQLAlchemy) store ───────────────────────────────


def _register_openwebui_tables(Base: Any) -> dict[str, Any]:
    """Register the three ``blackhole_*`` tables on the host ``Base.metadata``."""
    from sqlalchemy import Column, Float, Integer, Text  # type: ignore[import-not-found, unused-ignore]
    from sqlalchemy import Table as _Table  # type: ignore[import-not-found, unused-ignore]

    entry = _Table(
        "blackhole_ledger_entry",
        Base.metadata,
        Column("id", Text, primary_key=True),
        Column("chat_id", Text, nullable=False, primary_key=True),
        Column("user_id", Text),
        Column("kind", Text, nullable=False),
        Column("text", Text, nullable=False),
        Column("source_entries", Text, nullable=False, server_default="[]"),
        Column("created_at", Float),
        Column("tombstoned_at", Float),
        Column("superseded_by", Text),
        Column("meta", Text, nullable=False, server_default="{}"),
        extend_existing=True,
    )
    state = _Table(
        "blackhole_state",
        Base.metadata,
        Column("chat_id", Text, primary_key=True),
        Column("last_observer_checkpoint", Integer),
        Column("force_compact", Integer, nullable=False, server_default="0"),
        Column("cooldowns", Text, nullable=False, server_default="{}"),
        Column("updated_at", Float),
        Column("cursors", Text, nullable=False, server_default="{}"),
        extend_existing=True,
    )
    config = _Table(
        "blackhole_config",
        Base.metadata,
        Column("id", Integer, primary_key=True),
        Column("config_json", Text, nullable=False),
        Column("updated_at", Float),
        extend_existing=True,
    )
    return {
        "blackhole_ledger_entry": entry,
        "blackhole_state": state,
        "blackhole_config": config,
    }


class _OpenWebUILedgerStore:
    """Ledger store backed by the host Open WebUI SQLAlchemy engine."""

    def __init__(self, engine: Any, tables: dict[str, Any]) -> None:
        self._engine = engine
        self._entry = tables["blackhole_ledger_entry"]
        self._state = tables["blackhole_state"]
        self._config = tables["blackhole_config"]

    def _create_all(self) -> None:
        for table in (self._entry, self._state, self._config):
            table.create(self._engine, checkfirst=True)
        self._migrate_columns()

    def _migrate_columns(self) -> None:
        """Add the ``meta`` / ``cursors`` columns to pre-existing tables.

        ``create_all`` does not add columns to a table that already exists.
        After a failed ALTER the columns are re-inspected: a concurrent
        opener may have added the same column in the meantime, which counts
        as success. If a column is still missing a warning is logged; this
        must never raise into the host.
        """
        try:
            import sqlalchemy  # type: ignore[import-not-found, unused-ignore]
            from sqlalchemy import text  # type: ignore[import-not-found, unused-ignore]

            inspector = sqlalchemy.inspect(self._engine)
            for table_name, column in (
                ("blackhole_ledger_entry", "meta"),
                ("blackhole_state", "cursors"),
            ):
                if column in {c["name"] for c in inspector.get_columns(table_name)}:
                    continue
                with self._engine.begin() as conn:
                    conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
                    )
        except Exception as exc:
            missing = [
                f"{table_name}.{column}"
                for table_name, column in (
                    ("blackhole_ledger_entry", "meta"),
                    ("blackhole_state", "cursors"),
                )
                if not self._column_exists(table_name, column)
            ]
            if missing:
                logging.getLogger(__name__).warning(
                    "ledger migration left columns missing %s: %s", missing, exc
                )

    def _column_exists(self, table_name: str, column: str) -> bool:
        """Whether the host table has ``column``; inspection failure is False."""
        try:
            import sqlalchemy  # type: ignore[import-not-found, unused-ignore]

            names = {c["name"] for c in sqlalchemy.inspect(self._engine).get_columns(table_name)}
        except Exception:
            return False
        return column in names
    def append_entry(self, entry: LedgerEntry) -> None:
        from sqlalchemy import delete, insert  # type: ignore[import-not-found, unused-ignore]

        entry_id = entry.id or make_entry_id(entry.text)
        with self._engine.begin() as conn:
            conn.execute(
                delete(self._entry).where(
                    self._entry.c.chat_id == entry.chat_id,
                    self._entry.c.id == entry_id,
                )
            )
            conn.execute(
                insert(self._entry).values(
                    id=entry_id,
                    chat_id=entry.chat_id,
                    user_id=entry.user_id,
                    kind=entry.kind,
                    text=entry.text,
                    source_entries=_dump_json(list(entry.source_entries)),
                    created_at=entry.created_at,
                    tombstoned_at=entry.tombstoned_at,
                    superseded_by=entry.superseded_by,
                    meta=_dump_json(entry.meta),
                )
            )

    def list_entries(self, chat_id: str) -> list[LedgerEntry]:
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        stmt = (
            select(
                self._entry.c.id,
                self._entry.c.chat_id,
                self._entry.c.user_id,
                self._entry.c.kind,
                self._entry.c.text,
                self._entry.c.source_entries,
                self._entry.c.created_at,
                self._entry.c.tombstoned_at,
                self._entry.c.superseded_by,
                self._entry.c.meta,
            )
            .where(self._entry.c.chat_id == chat_id)
            .order_by(self._entry.c.created_at, self._entry.c.id)
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        return [_row_to_entry(row) for row in rows]

    def get_state(self, chat_id: str) -> ChatState:
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        stmt = (
            select(
                self._state.c.chat_id,
                self._state.c.last_observer_checkpoint,
                self._state.c.force_compact,
                self._state.c.cooldowns,
                self._state.c.cursors,
            )
            .where(self._state.c.chat_id == chat_id)
        )
        with self._engine.connect() as conn:
            row = conn.execute(stmt).fetchone()
        if row is None:
            return ChatState.empty(chat_id)
        return _row_to_state(row)

    def save_state(self, state: ChatState) -> None:
        from sqlalchemy import insert, update  # type: ignore[import-not-found, unused-ignore]

        values = {
            "last_observer_checkpoint": state.last_observer_checkpoint,
            "force_compact": 1 if state.force_compact else 0,
            "cooldowns": _dump_json(state.cooldowns),
            "cursors": _dump_json(state.cursors),
            "updated_at": time.time(),
        }
        with self._engine.begin() as conn:
            result = conn.execute(
                update(self._state)
                .where(self._state.c.chat_id == state.chat_id)
                .values(**values)
            )
            if result.rowcount == 0:
                conn.execute(
                    insert(self._state).values(chat_id=state.chat_id, **values)
                )

    def consume_force_compact(self, chat_id: str) -> bool:
        from sqlalchemy import select, update  # type: ignore[import-not-found, unused-ignore]

        with self._engine.begin() as conn:
            row = conn.execute(
                select(self._state.c.force_compact)
                .where(self._state.c.chat_id == chat_id)
            ).fetchone()
            if row is None or not row[0]:
                return False
            conn.execute(
                update(self._state)
                .where(self._state.c.chat_id == chat_id)
                .values(force_compact=0)
            )
            return True

    def write_config(self, config: BlackholeConfig) -> None:
        from sqlalchemy import insert, update  # type: ignore[import-not-found, unused-ignore]

        values = {"config_json": config_to_json(config), "updated_at": time.time()}
        with self._engine.begin() as conn:
            result = conn.execute(
                update(self._config).where(self._config.c.id == 1).values(**values)
            )
            if result.rowcount == 0:
                conn.execute(insert(self._config).values(id=1, **values))

    def read_config(self) -> BlackholeConfig:
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        with self._engine.connect() as conn:
            row = conn.execute(
                select(self._config.c.config_json)
                .where(self._config.c.id == 1)
            ).fetchone()
        if row is None:
            return default_config()
        return parse_config(row[0])

    def delete_chat(self, chat_id: str) -> None:
        from sqlalchemy import delete  # type: ignore[import-not-found, unused-ignore]

        with self._engine.begin() as conn:
            conn.execute(
                delete(self._entry).where(self._entry.c.chat_id == chat_id)
            )
            conn.execute(
                delete(self._state).where(self._state.c.chat_id == chat_id)
            )

    def delete_user(self, user_id: str) -> None:
        """Remove all ledger data owned by ``user_id`` in one transaction.

        Deletes the user's entries and the state rows of the chats those
        entries belonged to. ``blackhole_config`` is never touched. An
        empty ``user_id`` is a no-op so a malformed event can't wipe rows.
        """
        from sqlalchemy import delete, select  # type: ignore[import-not-found, unused-ignore]

        if not user_id:
            return
        with self._engine.begin() as conn:
            rows = conn.execute(
                select(self._entry.c.chat_id)
                .where(self._entry.c.user_id == user_id)
                .distinct()
            ).fetchall()
            chat_ids = [row[0] for row in rows]
            conn.execute(
                delete(self._entry).where(self._entry.c.user_id == user_id)
            )
            if chat_ids:
                conn.execute(
                    delete(self._state).where(self._state.c.chat_id.in_(chat_ids))
                )

    def chat_ids(self) -> set[str]:
        """Distinct chat ids across the entry and state tables."""
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        with self._engine.connect() as conn:
            rows = conn.execute(select(self._entry.c.chat_id).distinct()).fetchall()
            rows.extend(conn.execute(select(self._state.c.chat_id).distinct()).fetchall())
        return {row[0] for row in rows}

    def delete_orphans(self, live_chat_ids: Collection[str], allow_empty: bool = False) -> int:
        """Delete every entry and state row whose chat is not in ``live_chat_ids``.

        The caller supplies the live set, so the store stays host-agnostic;
        ``blackhole_config`` is never touched. An empty ``live_chat_ids`` is
        a no-op that returns 0: an empty or failed host lookup must never
        wipe the whole ledger. A caller that has *confirmed* the empty set
        (a successful host lookup that found none of the ledger's chats)
        passes ``allow_empty=True`` to delete every row. Returns the number of distinct chat ids removed,
        deleting in chunks of ``_ORPHAN_CHUNK_SIZE`` ids.
        """
        from sqlalchemy import delete, select  # type: ignore[import-not-found, unused-ignore]

        if not live_chat_ids and not allow_empty:
            return 0
        with self._engine.begin() as conn:
            live = set(live_chat_ids)
            known = {
                row[0]
                for row in conn.execute(
                    select(self._entry.c.chat_id).distinct()
                ).fetchall()
            }
            known.update(
                row[0]
                for row in conn.execute(
                    select(self._state.c.chat_id).distinct()
                ).fetchall()
            )
            orphans = sorted(known - live)
            if not orphans:
                return 0
            for start in range(0, len(orphans), _ORPHAN_CHUNK_SIZE):
                chunk = orphans[start : start + _ORPHAN_CHUNK_SIZE]
                conn.execute(delete(self._entry).where(self._entry.c.chat_id.in_(chunk)))
                conn.execute(delete(self._state).where(self._state.c.chat_id.in_(chunk)))
        return len(orphans)

    def has_config(self) -> bool:
        """True when a ``blackhole_config`` row with id 1 exists."""
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        with self._engine.connect() as conn:
            row = conn.execute(
                select(self._config.c.id).where(self._config.c.id == 1)
            ).fetchone()
        return row is not None

    def table_names(self) -> set[str]:
        import sqlalchemy  # type: ignore[import-not-found, unused-ignore]

        return set(sqlalchemy.inspect(self._engine).get_table_names())


def create_openwebui_store() -> LedgerStore | None:
    """Create a store bound to the host Open WebUI engine, if available.

    Registers the three ``blackhole_*`` tables on the host declarative
    ``Base.metadata`` and calls ``Base.metadata.create_all(bind=engine)``,
    then runs the column migration itself and re-inspects the two tables.
    Returns ``None`` (rather than raising) when the host API is absent or
    incompatible, or when the migration left ``meta`` / ``cursors`` missing
    (a warning is logged) — in either case callers degrade to no store.
    """
    try:
        from open_webui.internal.db import Base, engine  # type: ignore[import-not-found]
    except Exception as exc:
        logging.getLogger(__name__).warning("ledger: Open WebUI DB unavailable (%s); degrading to no store", type(exc).__name__)
        return None
    try:
        tables = _register_openwebui_tables(Base)
        Base.metadata.create_all(bind=engine)
    except Exception as exc:
        logging.getLogger(__name__).warning("ledger: table setup failed (%s); degrading to no store", type(exc).__name__)
        return None
    store = _OpenWebUILedgerStore(engine, tables)
    store._migrate_columns()
    for table_name, column in (("blackhole_ledger_entry", "meta"), ("blackhole_state", "cursors")):
        if not store._column_exists(table_name, column):
            logging.getLogger(__name__).warning(
                "ledger migration incomplete: %s.%s still missing; degrading to no store",
                table_name,
                column,
            )
            return None
    return store
