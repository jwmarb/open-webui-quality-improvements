"""
title: Blackhole Events
author: open-webui-blackhole
version: 0.1.0
required_open_webui_version: 0.12.3
description: Blackhole housekeeping — bootstraps the ledger tables at startup, cleans up when a chat, a user's chats, or a user is deleted, and sweeps ledger rows for chats the host no longer has (e.g. folder deletion with contents).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Mapping

try:
    from open_webui_blackhole.host import load_live_chat_ids
    from open_webui_blackhole.ledger import LedgerStore, create_openwebui_store

    _CORE = True
except Exception:  # missing OR broken core: the plugin still loads and is a no-op
    _CORE = False

log = logging.getLogger("blackhole_event")

#: The only event names this plugin acts on. Everything else is ignored
#: before a store is created, because every event in the system is
#: dispatched to every active event function.
_STARTUP = "system.startup.completed"
_CHAT_DELETED = "chat.deleted"
_CHAT_DELETED_ALL = "chat.deleted_all"
_USER_DELETED = "user.deleted"
_FOLDER_DELETED = "folder.deleted"
_KNOWN_EVENTS = {
    _STARTUP,
    _CHAT_DELETED,
    _CHAT_DELETED_ALL,
    _USER_DELETED,
    _FOLDER_DELETED,
}

async def _noop_load_live(candidate_ids: set[str]) -> set[str] | None:
    """No host importable: report no live set so the sweep is skipped.

    The ``None`` result — not an empty set — is what tells the sweep to
    stand down; the store's own empty-set guard is the second line.
    """
    return None


class Event:
    """Receives every Open WebUI event; acts only on the Blackhole-relevant ones.

    The host dispatches all events to every active event function and
    swallows handler exceptions, but this handler never raises anyway: a
    Blackhole problem must not fail a user request or a server lifecycle
    event.
    """

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        self._store: "LedgerStore | None" = None
        self._store_created = False
        self._load_live: Callable[[set[str]], Awaitable[set[str] | None]]

        # Injectable seam with the production default. Underscore-prefixed so
        # it is not mistaken for a plugin entry point.
        if _CORE:
            self._store_factory = create_openwebui_store
            self._load_live = load_live_chat_ids
        else:
            self._store_factory = lambda: None
            self._load_live = _noop_load_live

    def _get_store(self) -> "LedgerStore | None":
        """Lazily create and cache the store. A ``None`` result is cached too."""
        if not self._store_created:
            self._store = self._store_factory()
            self._store_created = True
        return self._store

    async def _sweep(self) -> None:
        """Delete ledger rows for chats the host no longer has.

        The live set comes from ``self._load_live`` (host-only knowledge),
        so the store stays host-agnostic. A ``None`` result means the host
        lookup failed and the sweep is skipped: an empty or failed lookup
        must never wipe the ledger.
        """
        store = self._get_store()
        if store is None:
            return
        known = await asyncio.to_thread(store.chat_ids)
        live = await self._load_live(known)
        if live is None:
            return
        # ``live`` is a set only when the host lookup succeeded, so an empty set
        # here really means every chat the ledger knows is gone (for example a
        # single-user install deleting the folder that held all its chats).
        await asyncio.to_thread(store.delete_orphans, live, True)

    async def event(
        self,
        event: Mapping[str, object] | None = None,
        __event_name__: str | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            name = __event_name__
            if not name and isinstance(event, Mapping):
                candidate = event.get("event")
                name = candidate if isinstance(candidate, str) else None
            if name is None or name not in _KNOWN_EVENTS:
                return

            if name == _STARTUP:
                # Table bootstrap (create_all + migration), then sweep the
                # rows left behind by deletions the host never announced
                # with a chat.deleted event.
                self._get_store()
                await self._sweep()
                return

            if name == _FOLDER_DELETED:
                # Deleting a folder with its contents removes those chats
                # with no chat.deleted event; the data carries folder ids,
                # not chat ids, so the sweep asks the host which ledger
                # chats are still alive. Anything other than
                # delete_contents is True stays a cheap early return.
                data = event.get("data") if isinstance(event, Mapping) else None
                if not isinstance(data, Mapping) or data.get("delete_contents") is not True:
                    return
                await self._sweep()
                return

            subject = event.get("subject") if isinstance(event, Mapping) else None
            if not isinstance(subject, Mapping):
                return
            subject_id = subject.get("id")
            if not isinstance(subject_id, str) or not subject_id:
                return
            subject_type = subject.get("type")
            if not isinstance(subject_type, str):
                return

            store = self._get_store()
            if store is None:
                return
            if name == _CHAT_DELETED and subject_type == "chat":
                await asyncio.to_thread(store.delete_chat, subject_id)
            elif name in (_CHAT_DELETED_ALL, _USER_DELETED) and subject_type == "user":
                await asyncio.to_thread(store.delete_user, subject_id)
                # delete_user only reaches the user's own rows; the sweep
                # picks up orphans it cannot, e.g. entries with a NULL
                # user_id that the host just lost.
                await self._sweep()
        except Exception as exc:
            log.debug("blackhole event %r failed: %s", __event_name__, exc)


if _CORE:
    # Attempt the table bootstrap once at module load, guarded, so the tables
    # exist even if the startup event is missed. create_openwebui_store()
    # returns None (and logs) when the host API is absent, so this is safe at
    # import time; any other failure is swallowed too.
    try:
        create_openwebui_store()
    except Exception as exc:
        log.debug("blackhole event load-time bootstrap failed: %s", exc)
