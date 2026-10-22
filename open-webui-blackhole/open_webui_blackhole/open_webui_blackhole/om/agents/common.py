"""Shared helpers for the worker agents (Tasks 6-8 of the pi-blackhole port).

The Observer, Reflector and Dropper all record, truncate and render
the same kinds of drafts, so the helpers they share live here:

- ``MAX_RECORD_CONTENT_CHARS`` / ``truncate_record_content`` — port of
  upstream ``serialize.ts`` (moved out of ``observer.py`` in Task 7,
  behavior unchanged).
- ``join_or_empty`` — port of upstream ``joinOrEmpty`` (moved out of
  ``observer.py`` in Task 7, behavior unchanged).
- ``observation_summary_line`` — port of upstream
  ``render-summary.ts::observationToSummaryLine``.
- ``reflection_summary_line`` — port of upstream
  ``render-summary.ts::reflectionToSummaryLine``.
- ``existing_reflections_summary`` — port of upstream
  ``buildExistingReflectionsSummary`` (moved out of ``reflector.py``
  in Task 8, behavior unchanged).
- ``existing_observations_summary`` — port of upstream
  ``buildExistingObservationsSummary`` (moved out of
  ``reflector.py`` in Task 8, behavior unchanged).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from open_webui_blackhole.compile import estimate_tokens

if TYPE_CHECKING:
    from open_webui_blackhole.om.agents.observer import ObservationDraft
    from open_webui_blackhole.om.agents.reflector import ReflectionDraft

__all__ = [
    "MAX_RECORD_CONTENT_CHARS",
    "existing_observations_summary",
    "existing_reflections_summary",
    "join_or_empty",
    "observation_summary_line",
    "reflection_summary_line",
    "truncate_record_content",
]

#: Upstream ``MAX_RECORD_CONTENT_CHARS`` (serialize.ts).
MAX_RECORD_CONTENT_CHARS = 10_000


def truncate_record_content(content: str) -> str:
    """Upstream ``truncateRecordContent``: cap at 10k chars with the
    `` … [truncated N chars]`` suffix.
    """
    if len(content) <= MAX_RECORD_CONTENT_CHARS:
        return content
    head = content[:MAX_RECORD_CONTENT_CHARS]
    dropped = len(content) - MAX_RECORD_CONTENT_CHARS
    return f"{head} … [truncated {dropped} chars]"


def join_or_empty(items: Sequence[str]) -> str:
    """Upstream ``joinOrEmpty``: joined lines, or ``(none yet)``."""
    return "\n".join(items) if items else "(none yet)"


def observation_summary_line(observation: ObservationDraft) -> str:
    """Upstream ``observationToSummaryLine``:
    ``[id] timestamp [relevance] content``.
    """
    return f"[{observation.id}] {observation.timestamp} [{observation.relevance}] {observation.content}"


def reflection_summary_line(reflection: ReflectionDraft) -> str:
    """Upstream ``reflectionToSummaryLine``: ``[id] content``."""
    return f"[{reflection.id}] {reflection.content}"


def existing_reflections_summary(reflections: Sequence[ReflectionDraft], max_tokens: int) -> str:
    """Upstream ``buildExistingReflectionsSummary``: summary lines
    joined with ``"\\n"``, capped at ``max_tokens`` (each line costs
    ``ceil(len/4)`` tokens), but the first line is always included.
    """
    lines: list[str] = []
    tokens = 0
    for reflection in reflections:
        line = reflection_summary_line(reflection)
        line_tokens = estimate_tokens(line)
        if tokens + line_tokens > max_tokens and lines:
            break
        lines.append(line)
        tokens += line_tokens
    return "\n".join(lines)


def existing_observations_summary(observations: Sequence[ObservationDraft], max_tokens: int) -> str:
    """Upstream ``buildExistingObservationsSummary``: summary lines
    joined with ``"\\n"``, capped at ``max_tokens`` (each line costs
    ``ceil(len/4)`` tokens), but the first line is always included.
    """
    lines: list[str] = []
    tokens = 0
    for observation in observations:
        line = observation_summary_line(observation)
        line_tokens = estimate_tokens(line)
        if tokens + line_tokens > max_tokens and lines:
            break
        lines.append(line)
        tokens += line_tokens
    return "\n".join(lines)
