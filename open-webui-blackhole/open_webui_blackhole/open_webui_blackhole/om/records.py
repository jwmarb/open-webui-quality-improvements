"""Draft-to-ledger record mapping (Task 9a of the pi-blackhole port).

Bridges the worker agents' drafts (``ObservationDraft`` /
``ReflectionDraft``) and the ledger's storage rows (``LedgerEntry``):

- ``observation_entry`` / ``reflection_entry`` — draft to entry, carrying
  the per-kind ``meta`` payload (relevance/timestamp/token_count for
  observations, token_count for reflections).
- ``entry_to_observation`` / ``entry_to_reflection`` — entry to draft, with
  validation; ``None`` when the row is not a well-formed record of that
  kind. A missing or non-int ``token_count`` is recomputed with
  ``compile.estimate_tokens``.
- ``tombstoned`` — a copy with ``tombstoned_at`` set; the input is never
  mutated. Re-appending the copy through ``store.append_entry`` replaces
  the row, because of the store's same-``(chat_id, id)`` upsert.
- ``active_observation_entries`` / ``reflection_entries`` — order-
  preserving filters over a sequence of entries.

Nothing here mutates its inputs, and no host runtime is imported.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import LedgerEntry
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft

__all__ = [
    "RELEVANCE_VALUES",
    "active_observation_entries",
    "entry_to_observation",
    "entry_to_reflection",
    "observation_entry",
    "reflection_entry",
    "reflection_entries",
    "tombstoned",
]

#: The four relevance levels (upstream ``RelevanceSchema``).
RELEVANCE_VALUES = ("low", "medium", "high", "critical")


# ── Draft -> entry ───────────────────────────────────────────────────────────


def observation_entry(
    draft: ObservationDraft, chat_id: str, user_id: str | None, created_at: float
) -> LedgerEntry:
    """The ledger row for one observation draft; ``meta`` carries
    relevance, timestamp and token count."""
    return LedgerEntry(
        id=draft.id,
        chat_id=chat_id,
        user_id=user_id,
        kind="observation",
        text=draft.content,
        source_entries=tuple(draft.source_entry_ids),
        created_at=created_at,
        meta={
            "relevance": draft.relevance,
            "timestamp": draft.timestamp,
            "token_count": draft.token_count,
        },
    )


def reflection_entry(
    draft: ReflectionDraft, chat_id: str, user_id: str | None, created_at: float
) -> LedgerEntry:
    """The ledger row for one reflection draft; ``meta`` carries the token
    count, and the supporting observation ids ride on ``source_entries``."""
    return LedgerEntry(
        id=draft.id,
        chat_id=chat_id,
        user_id=user_id,
        kind="reflection",
        text=draft.content,
        source_entries=tuple(draft.supporting_observation_ids),
        created_at=created_at,
        meta={"token_count": draft.token_count},
    )


# ── Entry -> draft ───────────────────────────────────────────────────────────


def _token_count(meta: dict[str, object], text: str) -> int:
    """The stored ``token_count`` when it is an int, else a fresh estimate."""
    value = meta.get("token_count")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return estimate_tokens(text)


def entry_to_observation(entry: LedgerEntry) -> ObservationDraft | None:
    """One stored row back to an observation draft; ``None`` when the row
    is not a well-formed observation (wrong kind, empty text, bad
    relevance, missing/empty timestamp, non-dict meta, or no source entries)."""
    if entry.kind != "observation" or not entry.text:
        return None
    meta = entry.meta
    if not isinstance(meta, dict):
        return None
    relevance = meta.get("relevance")
    if relevance not in RELEVANCE_VALUES:
        return None
    timestamp = meta.get("timestamp")
    if not isinstance(timestamp, str) or not timestamp:
        return None
    if not entry.source_entries:
        return None
    return ObservationDraft(
        id=entry.id,
        content=entry.text,
        relevance=relevance,
        source_entry_ids=tuple(entry.source_entries),
        timestamp=timestamp,
        token_count=_token_count(meta, entry.text),
    )


def entry_to_reflection(entry: LedgerEntry) -> ReflectionDraft | None:
    """One stored row back to a reflection draft; ``None`` when the row is
    not a well-formed reflection (wrong kind, empty text, or no source
    entries, non-dict meta)."""
    if entry.kind != "reflection" or not entry.text:
        return None
    if not entry.source_entries:
        return None
    if not isinstance(entry.meta, dict):
        return None
    return ReflectionDraft(
        id=entry.id,
        content=entry.text,
        supporting_observation_ids=tuple(entry.source_entries),
        token_count=_token_count(entry.meta, entry.text),
    )


# ── Tombstoning and filters ──────────────────────────────────────────────────


def tombstoned(entry: LedgerEntry, at: float) -> LedgerEntry:
    """A copy of ``entry`` with ``tombstoned_at`` set to ``at``; the input
    is never mutated."""
    return replace(entry, tombstoned_at=at)


def active_observation_entries(entries: Sequence[LedgerEntry]) -> tuple[LedgerEntry, ...]:
    """Observations that are not tombstoned; input order, no mutation."""
    return tuple(e for e in entries if e.kind == "observation" and e.tombstoned_at is None)


def reflection_entries(entries: Sequence[LedgerEntry]) -> tuple[LedgerEntry, ...]:
    """Reflection rows; input order, no mutation."""
    return tuple(e for e in entries if e.kind == "reflection")
