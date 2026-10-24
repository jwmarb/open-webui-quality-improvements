"""
title: Blackhole Recall
author: open-webui-blackhole
version: 0.1.0
required_open_webui_version: 0.12.3
description: Hybrid text/regex search over the current chat history with #N drill-down, touched-file aggregation, and ledger memory-id lookup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Literal, Mapping

try:
    from open_webui_blackhole.host import (
        branch_chains,
        build_transcript,
        is_saved_chat_id,
        load_accessible_messages_map,
        load_host_replay,
        message_chain,
    )
    from open_webui_blackhole.ledger import LedgerStore, create_openwebui_store
    from open_webui_blackhole.search import (
        DEFAULT_RECALL_RESPONSE_MAX_CHARS,
        SearchEntry,
        SearchRequest,
        index_entries,
        render_search_page,
        resolve_drill_down,
        resolve_ledger_id,
        search_entries,
    )

    _CORE = True
except Exception:  # missing OR broken core: the plugin still loads and is a no-op
    _CORE = False

log = logging.getLogger("blackhole_recall")

#: Bare "#N" query; resolved as "#N:text" (the message body, paged).
_BARE_N_RE = re.compile(r"^#(\d+)$")

#: A "#N:" prefix marks a drill-down query (path, text, file, paging suffixes).
_DRILLDOWN_PREFIX_RE = re.compile(r"^#\d+:")

#: 12-char hex ledger memory id (case-insensitive).
_MEMORY_ID_RE = re.compile(r"^[a-f0-9]{12}$")


async def _noop_load_map(
    chat_id: str, user: Mapping[str, object] | None
) -> Mapping[str, Mapping[str, object]] | None:
    """Core-missing fallback seam: no host, no map."""
    return None

class Tools:
    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        self._store: "LedgerStore | None" = None
        self._store_created = False

        # Injectable seams with production defaults. Every seam is
        # underscore-prefixed so Open WebUI's get_functions_from_tool does not
        # publish it as a tool.
        if _CORE:
            self._load_map = load_accessible_messages_map
            self._replay_factory = load_host_replay
            self._store_factory = create_openwebui_store
        else:
            self._load_map = _noop_load_map
            self._replay_factory = lambda: None
            self._store_factory = lambda: None

    def _get_store(self) -> "LedgerStore | None":
        """Lazily create and cache the store. A ``None`` result is cached too."""
        if not self._store_created:
            self._store = self._store_factory()
            self._store_created = True
        return self._store

    async def blackhole_recall(
        self,
        query: str,
        page: int = 1,
        scope: str = "lineage",
        mode: str = "hybrid",
        __chat_id__: str | None = None,
        __user__: Mapping[str, object] | None = None,
        __metadata__: Mapping[str, object] | None = None,
        __model__: Mapping[str, object] | None = None,
    ) -> str:
        """Search session history and earlier lines omitted, file write/edit content by text/regex. Expand entries (#N), drill-down file content (#N:path) or message text (#N:text) with paging, or aggregate touched files (mode:touched). Responses are capped at a character budget; #N:text / #N:path page the full stored payload.

Snippet: Search session history + file write/edit content by text/regex. #N expand, #N:path / #N:text drill-down with optional :offset:limit or :full, mode:file/touched.

Guidelines:
- blackhole_recall is literal text/regex search across session history and file write/edit content. A bare #N pages a message body (resolved as #N:text); #N:path with optional :offset:limit or :full drills down into file content; when a drill-down path matches multiple files, options are listed, so narrow with a more specific path substring.
- 12-char hex ids recover observation/reflection sources.
- mode:file for file-content-only, mode:touched for aggregated files-by-path.
- scope:"all" searches every branch of this chat; lineage (default) is the current branch only.
- If no results, try fewer terms or a regex pattern.
- Only full-file writes are indexed for text search (edit diffs are not).

        :param query: Text/regex search; bare #N pages a message body; #N:path drills file content (optional :offset:limit or :full); #N:text pages a message body; 12-char hex for observations. Only full-file writes indexed.
        :param page: Page number (1-based) for paginated results. Default: 1.
        :param scope: Search scope. lineage = current branch (default), all = every branch of this chat.
        :param mode: What content to search. hybrid (default) = all session content. file = file content only. touched = files-by-path summary with entry indices.
        """
        try:
            if not _CORE:
                return json.dumps({"error": "Blackhole core is not available in this host."})

            if not isinstance(query, str) or not query.strip():
                return json.dumps({"error": "Query must be a non-empty string."})
            q = query.strip()
            if isinstance(page, bool) or not isinstance(page, int) or page < 1:
                return json.dumps({"error": "page must be an integer >= 1."})
            scope_value: Literal["lineage", "all"]
            if scope == "lineage":
                scope_value = "lineage"
            elif scope == "all":
                scope_value = "all"
            else:
                return json.dumps({"error": "scope must be 'lineage' or 'all'."})
            mode_value: Literal["hybrid", "file", "touched"]
            if mode == "hybrid":
                mode_value = "hybrid"
            elif mode == "file":
                mode_value = "file"
            elif mode == "touched":
                mode_value = "touched"
            else:
                return json.dumps({"error": "mode must be 'hybrid', 'file', or 'touched'."})

            chat_id: str | None = (
                __chat_id__ if isinstance(__chat_id__, str) and __chat_id__ else None
            )
            if chat_id is None and __metadata__ is not None:
                candidate = __metadata__.get("chat_id")
                if isinstance(candidate, str) and candidate:
                    chat_id = candidate
            if chat_id is None or not is_saved_chat_id(chat_id):
                return json.dumps({"error": "Recall requires a saved chat."})

            replay = self._replay_factory()
            if replay is None:
                return json.dumps(
                    {"error": "Recall is unavailable: Open WebUI host functions not found."}
                )

            messages_map = await self._load_map(chat_id, __user__)
            if messages_map is None:
                return json.dumps({"error": "Chat not found or not accessible."})

            # Current leaf: the assistant message being generated, falling
            # back to the user message that triggered it.
            leaf_id: str | None = None
            if __metadata__ is not None:
                for key in ("message_id", "user_message_id"):
                    candidate = __metadata__.get(key)
                    if isinstance(candidate, str) and candidate in messages_map:
                        leaf_id = candidate
                        break
            if leaf_id is None:
                return json.dumps(
                    {"error": "Current message not found in chat history."}
                )

            current_chain = message_chain(messages_map, leaf_id)
            lineage_transcript = build_transcript(current_chain, __model__, replay)
            if lineage_transcript is None:
                return json.dumps(
                    {"error": "Recall is unavailable: Open WebUI host functions not found."}
                )
            lineage_entries = index_entries(
                [entry.message for entry in lineage_transcript], chat_id
            )
            lineage_messages = [entry.message for entry in lineage_transcript]

            # Routing order: drill-down, bare #N, 12-hex ledger id, search.
            # Drill-down resolves on lineage entries only, in every scope.
            bare = _BARE_N_RE.match(q)
            if _DRILLDOWN_PREFIX_RE.match(q) or bare is not None:
                target = f"#{bare.group(1)}:text" if bare is not None else q
                return render_search_page(
                    resolve_drill_down(lineage_entries, target, DEFAULT_RECALL_RESPONSE_MAX_CHARS)
                )
            if _MEMORY_ID_RE.match(q.lower()):
                store = self._get_store()
                if store is None:
                    return json.dumps({"error": "Ledger unavailable."})
                ledger_entries = await asyncio.to_thread(store.list_entries, chat_id)
                return render_search_page(
                    resolve_ledger_id(
                        ledger_entries, q, DEFAULT_RECALL_RESPONSE_MAX_CHARS
                    )
                )

            all_entries: list[SearchEntry] = list(lineage_entries)
            if scope_value == "all":
                _current, others = branch_chains(messages_map, leaf_id)
                covered = {m.get("id") for m in current_chain}
                for other_leaf, chain in others:
                    shared: list[Mapping[str, object]] = []
                    for m in chain:
                        if m.get("id") in covered:
                            shared.append(m)
                        else:
                            break
                    shared_tx = build_transcript(shared, __model__, replay)
                    skip = len(shared_tx) if shared_tx else 0
                    branch_tx = build_transcript(chain, __model__, replay)
                    if branch_tx is None:
                        continue
                    # Index the full branch transcript so positions stay
                    # global to the branch, then drop the shared prefix.
                    branch_entries = index_entries(
                        [entry.message for entry in branch_tx], f"{chat_id}@{other_leaf}"
                    )
                    all_entries.extend(branch_entries[skip:])
                    covered.update(m.get("id") for m in chain)

            request = SearchRequest(query=q, page=page, scope=scope_value, mode=mode_value)
            result_page = search_entries(
                all_entries,
                lineage_messages,
                request,
                DEFAULT_RECALL_RESPONSE_MAX_CHARS,
            )
            return render_search_page(result_page)
        except Exception as exc:
            # Generic message: never leak message content into the tool output.
            log.debug("blackhole_recall failed: %s", exc)
            return json.dumps({"error": "Recall failed."})
