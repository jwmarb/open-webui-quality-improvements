"""
title: Blackhole Actions
author: open-webui-blackhole
version: 0.1.1
required_open_webui_version: 0.12.3
description: Four per-message buttons for Blackhole — queue compaction, view memory, export it as markdown, and inspect the effective configuration.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

try:
    from open_webui_blackhole.config import BlackholeConfig
    from open_webui_blackhole.host import is_saved_chat_id
    from open_webui_blackhole.ledger import ChatState, LedgerStore, create_openwebui_store
    from open_webui_blackhole.om.projection import project_ledger, render_export
    from open_webui_blackhole.om.runtime import _update_state
    from open_webui_blackhole.render_html import (
        render_export_html,
        render_memory_html,
        render_notice_html,
        render_settings_html,
    )

    _CORE = True
except Exception:  # missing OR broken core: the plugin still loads and is a no-op
    _CORE = False

log = logging.getLogger("blackhole_action")

#: Shown as a panel when there is no store or no config row yet.
_NO_CONFIG_NOTICE = "Settings appear after the Blackhole filter has run once in any chat."


class Action:
    """Per-message Blackhole buttons.

    Open WebUI surfaces ``module.actions`` as buttons under assistant
    messages and invokes ``action(body, __id__=<button id>, __user__=...,
    __model__=...)``. The return value goes back to the client, which only
    reads ``messages`` from it to overwrite chat content — so this method
    always returns ``None`` and communicates through the event emitter
    (toasts and embedded panels under the clicked message).
    """

    actions: list[dict[str, str]] = [
        {"id": "compact", "name": "Compact now"},
        {"id": "memory", "name": "Memory view"},
        {"id": "export", "name": "Export"},
        {"id": "settings", "name": "Settings"},
    ]

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        self._store: "LedgerStore | None" = None
        self._store_created = False

        # Injectable seam with the production default. Underscore-prefixed so
        # it is not mistaken for a plugin entry point.
        if _CORE:
            self._store_factory = create_openwebui_store
        else:
            self._store_factory = lambda: None

    def _get_store(self) -> "LedgerStore | None":
        """Lazily create and cache the store. A ``None`` result is cached too."""
        if not self._store_created:
            self._store = self._store_factory()
            self._store_created = True
        return self._store

    async def _emit(self, emitter: Any, event: dict[str, object]) -> None:
        if emitter is not None:
            await emitter(event)

    async def _toast(self, emitter: Any, kind: str, content: str) -> None:
        await self._emit(
            emitter, {"type": "notification", "data": {"type": kind, "content": content}}
        )

    async def _embed(self, emitter: Any, html_doc: str) -> None:
        await self._emit(emitter, {"type": "embeds", "data": {"embeds": [html_doc]}})

    async def action(
        self,
        body: Mapping[str, object],
        __id__: str | None = None,
        __user__: Mapping[str, object] | None = None,
        __model__: Mapping[str, object] | None = None,
        __event_emitter__: Any = None,
        **kwargs: Any,
    ) -> None:
        try:
            if not _CORE:
                log.warning("open_webui_blackhole core not available; action is a no-op")
                return
            chat_id = body.get("chat_id") if isinstance(body, Mapping) else None
            if not isinstance(chat_id, str):
                chat_id = ""
            if __id__ == "compact":
                await self._compact(chat_id, __event_emitter__)
            elif __id__ == "memory":
                await self._memory(chat_id, __event_emitter__)
            elif __id__ == "export":
                await self._export(chat_id, __event_emitter__)
            elif __id__ == "settings":
                await self._settings(__event_emitter__)
            else:
                await self._toast(__event_emitter__, "warning", "Unknown Blackhole action.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never fail the user's request because of Blackhole.
            log.debug("blackhole action %r failed: %s", __id__, exc)
            try:
                await self._toast(__event_emitter__, "error", "Blackhole action failed.")
            except Exception:
                pass
        return None

    async def _compact(self, chat_id: str, emitter: Any) -> None:
        """Queue compaction for the next request; never rewrites history."""
        if not is_saved_chat_id(chat_id):
            await self._toast(emitter, "warning", "Compaction requires a saved chat.")
            return
        store = self._get_store()
        if store is None:
            await self._toast(emitter, "warning", "Blackhole storage is unavailable.")
            return
        config: "BlackholeConfig" = await asyncio.to_thread(store.read_config)
        if not config.compaction.enabled:
            await self._toast(emitter, "warning", "Compaction is disabled in the Blackhole settings.")
            return
        was_set: list[bool] = []

        def change(s: ChatState) -> None:
            # Record the flag on the fresh row, then flip it: the read and
            # the decision share one thread hop, so two concurrent clicks
            # cannot both toast "will run".
            was_set.append(s.force_compact)
            s.force_compact = True

        # Re-read and flip in one thread hop (runtime._update_state
        # discipline), so a runtime cycle that saves between our read and
        # write is not clobbered by a stale copy.
        await _update_state(store, chat_id, change)
        if was_set and was_set[0]:
            await self._toast(emitter, "info", "Compaction is already queued for the next request.")
        else:
            await self._toast(emitter, "success", "Compaction will run on the next request.")

    async def _memory(self, chat_id: str, emitter: Any) -> None:
        """Show the visible projection as a panel under the message."""
        if not is_saved_chat_id(chat_id):
            await self._toast(emitter, "warning", "Memory view requires a saved chat.")
            return
        store = self._get_store()
        if store is None:
            await self._toast(emitter, "warning", "Blackhole storage is unavailable.")
            return
        entries = await asyncio.to_thread(store.list_entries, chat_id)
        projection = project_ledger(entries, "visible")
        await self._embed(emitter, render_memory_html(projection))

    async def _export(self, chat_id: str, emitter: Any) -> None:
        """Show the markdown export with a download link under the message."""
        if not is_saved_chat_id(chat_id):
            await self._toast(emitter, "warning", "Export requires a saved chat.")
            return
        store = self._get_store()
        if store is None:
            await self._toast(emitter, "warning", "Blackhole storage is unavailable.")
            return
        entries = await asyncio.to_thread(store.list_entries, chat_id)
        projection = project_ledger(entries, "visible")
        markdown = render_export(chat_id, projection)
        await self._embed(emitter, render_export_html(chat_id, projection, markdown))

    async def _settings(self, emitter: Any) -> None:
        """Show the effective configuration, or a notice if none exists yet."""
        store = self._get_store()
        if store is None or not await asyncio.to_thread(store.has_config):
            await self._embed(emitter, render_notice_html(_NO_CONFIG_NOTICE))
            return
        config: "BlackholeConfig" = await asyncio.to_thread(store.read_config)
        await self._embed(emitter, render_settings_html(config))
