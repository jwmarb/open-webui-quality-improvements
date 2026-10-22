"""Shared host adapter for Open WebUI plugin shims (Task 11 of the pi-blackhole port).

Provides the bridge between Open WebUI's message-replay machinery and the
blackhole runtime's ``TranscriptEntry`` list. Stdlib-only at module level;
``open_webui`` imports are deferred into ``load_host_replay`` so the module
is importable without a host runtime.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
import asyncio
from typing import Any, Callable, Collection, Mapping, Sequence

from open_webui_blackhole.om.runtime import TranscriptEntry

__all__ = [
    "BACKGROUND_TASKS",
    "HostReplay",
    "branch_chains",
    "build_transcript",
    "is_saved_chat_id",
    "load_accessible_messages_map",
    "load_host_replay",
    "load_live_chat_ids",
    "message_chain",
]

#: Strong references to the plugins' fire-and-forget background tasks. The
#: event loop keeps only weak references to tasks, and Open WebUI re-execs a
#: plugin file into a fresh module when its content changes, so the set lives
#: here in the installed package, which is imported once per process.
BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()

#: Keys that survive replay (mirrors ``open_webui.utils.middleware.MESSAGE_REPLAY_KEYS``).
MESSAGE_REPLAY_KEYS = (
    "id",
    "role",
    "content",
    "output",
    "files",
    "contextSummary",
    "usage",
    "model",
    "meta",
)

#: Non-saved chat ID prefixes (mirrors ``open_webui.utils.chat_id``).
_NON_SAVED_PREFIXES = ("temporary:", "local:", "channel:")

#: One host lookup query carries at most this many chat ids; larger
#: candidate sets are queried in successive chunks so no huge IN-list is
#: sent to the host database.
_LIVE_CHAT_ID_CHUNK_SIZE = 500

def is_saved_chat_id(chat_id: object) -> bool:
    """True when ``chat_id`` is a non-empty string not starting with a
    temporary, local, or channel prefix.

    Mirrors ``open_webui.utils.chat_id.is_saved_chat_id`` without importing it.
    """
    if not isinstance(chat_id, str) or not chat_id:
        return False
    return not chat_id.startswith(_NON_SAVED_PREFIXES)


@dataclass(frozen=True)
class HostReplay:
    """The three replay functions from ``open_webui.utils.middleware``."""

    process_messages_with_output: Callable[..., list[dict[str, Any]]]
    sanitize_tool_pairs: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
    get_reasoning_format: Callable[[Mapping[str, object]], str | None]


def load_host_replay() -> HostReplay | None:
    """Lazily import the replay functions from the host.

    Returns ``None`` on any import error so callers can degrade gracefully.
    """
    try:
        from open_webui.utils.middleware import (  # type: ignore[import-not-found]
            get_reasoning_format,
            process_messages_with_output,
            sanitize_tool_pairs,
        )
    except Exception:
        return None
    return HostReplay(
        process_messages_with_output=process_messages_with_output,
        sanitize_tool_pairs=sanitize_tool_pairs,
        get_reasoning_format=get_reasoning_format,
    )


def build_transcript(
    messages: Sequence[Mapping[str, object]],
    model: Mapping[str, object] | None,
    replay: HostReplay | None,
) -> list[TranscriptEntry] | None:
    """Turn the outlet's DB-chain messages into the runtime's ``TranscriptEntry``
    list, in the same ``#N`` index space the inlet sees.

    The index space is fixed by the ruling: Open WebUI's replayed branch
    chain, with leading system messages excluded.

    Returns ``None`` when ``replay`` is ``None``.

    Steps (mirroring ``middleware.py`` ``load_messages_from_db`` then
    ``process_chat_payload``):

    1. Drop an assistant message that has no ``content`` and no ``output``.
    2. For each remaining message, build a dict of only
       ``MESSAGE_REPLAY_KEYS``; keep ``timestamp`` aside. Call
       ``replay.process_messages_with_output`` one message at a time.
       Tag every returned dict with a private ``"_blackhole_ts"`` key.
    3. Run ``replay.sanitize_tool_pairs`` on the concatenated list.
    4. Drop the leading run of ``role == "system"`` messages.
    5. Enumerate the rest into ``TranscriptEntry``.
    """
    if replay is None:
        return None

    # Step 1: drop assistant messages with no content and no output.
    filtered = [
        m
        for m in messages
        if not (m.get("role") == "assistant" and not m.get("content") and not m.get("output"))
    ]

    # Step 2: replay each message individually.
    reasoning_format = replay.get_reasoning_format(model or {})
    replayed: list[dict[str, Any]] = []
    for msg in filtered:
        ts: object = msg.get("timestamp")
        replay_dict = {k: v for k, v in msg.items() if k in MESSAGE_REPLAY_KEYS}
        # Mirror process_chat_payload: reasoning_details are model-bound and are
        # stripped from output produced by a different model before replay.
        output = replay_dict.get("output")
        if replay_dict.get("role") == "assistant" and replay_dict.get("model") != (model or {}).get("id") and isinstance(output, list):
            replay_dict["output"] = [
                {key: value for key, value in item.items() if key != "reasoning_details"} if isinstance(item, Mapping) else item
                for item in output
            ]
        result = replay.process_messages_with_output(
            copy.deepcopy([replay_dict]), reasoning_format=reasoning_format
        )
        for d in result:
            d["_blackhole_ts"] = ts
        replayed.extend(result)

    # Step 3: sanitize tool pairs on the concatenated list.
    sanitized = replay.sanitize_tool_pairs(copy.deepcopy(replayed))

    # Step 4: drop the leading run of system messages.
    idx = 0
    while idx < len(sanitized) and sanitized[idx].get("role") == "system":
        idx += 1
    remaining = sanitized[idx:]

    # Step 5: enumerate into TranscriptEntry.
    entries: list[TranscriptEntry] = []
    for i, msg in enumerate(remaining):
        ts = msg.pop("_blackhole_ts", None)
        entries.append(TranscriptEntry(index=i, message=msg, timestamp=ts if isinstance(ts, (int, float)) else None))
    return entries


# ── Branch helpers (Task 12) ──────────────────────────────────────────────────


def message_chain(
    messages_map: Mapping[str, Mapping[str, object]], leaf_id: str | None
) -> list[Mapping[str, object]]:
    """Root-to-leaf chain following ``parentId`` links, in root-first order.

    Mirrors ``open_webui.utils.misc.get_message_list``:
    - an unknown or ``None`` leaf gives ``[]``;
    - a visited set stops cycles;
    - the result is reversed to root-first order.

    Pure; never mutates its input.
    """
    if leaf_id is None or leaf_id not in messages_map:
        return []
    chain: list[Mapping[str, object]] = []
    visited: set[str] = set()
    current: str | None = leaf_id
    while current is not None and current not in visited and current in messages_map:
        visited.add(current)
        chain.append(messages_map[current])
        parent = messages_map[current].get("parentId")
        current = parent if isinstance(parent, str) else None
    chain.reverse()
    return chain


def branch_chains(
    messages_map: Mapping[str, Mapping[str, object]], current_leaf_id: str | None
) -> tuple[list[Mapping[str, object]], list[tuple[str, list[Mapping[str, object]]]]]:
    """Returns ``(current_chain, others)``.

    ``current_chain`` is ``message_chain(messages_map, current_leaf_id)``.
    ``others`` is one ``(leaf_id, chain)`` per OTHER leaf, ordered by
    ``(timestamp or 0, leaf_id)``. A leaf is a message whose id is no other
    message's ``parentId``. The current leaf and any leaf on the current
    chain are excluded.
    """
    current_chain = message_chain(messages_map, current_leaf_id)
    current_ids = {m.get("id") for m in current_chain}

    # Find all leaves: messages whose id is not any other message's parentId.
    parent_ids: set[str] = set()
    for msg in messages_map.values():
        pid = msg.get("parentId")
        if isinstance(pid, str):
            parent_ids.add(pid)

    others: list[tuple[str, list[Mapping[str, object]], float]] = []
    for msg_id, msg in messages_map.items():
        if msg_id in parent_ids:
            continue  # not a leaf
        if msg_id in current_ids:
            continue  # on the current chain
        chain = message_chain(messages_map, msg_id)
        ts = msg.get("timestamp")
        ts_val = ts if isinstance(ts, (int, float)) else 0
        others.append((msg_id, chain, ts_val))

    # Sort by (timestamp, leaf_id).
    others.sort(key=lambda item: (item[2], item[0]))
    result_others = [(leaf_id, chain) for leaf_id, chain, _ in others]
    return current_chain, result_others


async def load_accessible_messages_map(
    chat_id: str, user: Mapping[str, object] | None
) -> Mapping[str, Mapping[str, object]] | None:
    """Load the messages map for ``chat_id`` after an access check.

    Uses lazy imports inside the function only. Returns ``None`` on any
    exception (including ``ImportError``) or when access is denied.
    """
    try:
        from open_webui.models.chats import Chats  # type: ignore[import-not-found]
        from open_webui.models.users import UserModel  # type: ignore[import-not-found]

        user_model = UserModel.model_validate(dict(user)) if user is not None else None
        chat = await Chats.get_accessible_chat_by_id(chat_id, user_model, permission="read")
        if chat is None:
            return None
        return await Chats.get_messages_map_by_chat_id(chat_id) or {}
    except Exception:
        return None


async def load_live_chat_ids(candidate_ids: Collection[str]) -> set[str] | None:
    """Ask the host which of ``candidate_ids`` still exist as chats.

    Returns the live subset, or ``None`` when the host lookup fails — any
    exception, including ``ImportError`` when the host is absent. Callers
    must treat ``None`` as "unknown" and skip the orphan sweep: an empty
    or failed lookup must never be read as "every chat is gone".

    Only the candidate ids the ledger actually holds are queried, in chunks
    of 500, so this never scans the whole host chat table.
    """
    try:
        from open_webui.internal.db import get_async_db_context  # type: ignore[import-not-found, unused-ignore]
        from open_webui.models.chats import Chat  # type: ignore[import-not-found, unused-ignore]
        from sqlalchemy import select  # type: ignore[import-not-found, unused-ignore]

        async def query_chunk(chunk: list[str]) -> set[str]:
            async with get_async_db_context() as session:
                result = await session.execute(select(Chat.id).where(Chat.id.in_(chunk)))
            return {str(value) for value in result.scalars().all()}

        live: set[str] = set()
        candidates = list(candidate_ids)
        for start in range(0, len(candidates), _LIVE_CHAT_ID_CHUNK_SIZE):
            live |= await query_chunk(candidates[start : start + _LIVE_CHAT_ID_CHUNK_SIZE])
        return live
    except Exception:
        return None
