"""Ledger folding, projections, preamble and export (Task 10 of the pi-blackhole port).

Turns the stored ledger rows into what the user and the model see:

- ``fold_entries`` — port of upstream ``fold.ts::foldLedger`` onto
  ``LedgerEntry`` rows: first-valid-record-wins dedup, persistent
  tombstones, processed in ``(created_at, id)`` order.
- ``project_ledger`` — the ``visible`` / ``full`` / ``compaction`` views
  (upstream ``projection.ts``): ``visible`` and ``full`` are the uncapped
  projection, ``compaction`` caps the pools with
  ``select_prior_observations`` / ``select_prior_reflections``.
- ``render_summary`` / ``render_preamble`` — exact port of
  ``render-summary.ts`` (summary lines, token-budgeted selection,
  footers with ``recall`` renamed ``blackhole_recall``), plus the
  bounded preamble for the inlet.
- ``render_export`` — the one-chat markdown export (port of the shape of
  upstream ``project-recall/format-export.ts``).

Nothing here mutates its inputs, and no host runtime is imported.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Mapping, Sequence, cast

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import LedgerEntry
from open_webui_blackhole.om.agents.common import observation_summary_line, reflection_summary_line
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.om.records import entry_to_observation, entry_to_reflection

__all__ = [
    "FoldedLedger",
    "LedgerProjection",
    "OM_FOOTER_BASIC",
    "OM_FOOTER_FULL",
    "fold_entries",
    "project_ledger",
    "render_export",
    "render_preamble",
    "render_summary",
    "score_observation",
    "select_prior_observations",
    "select_prior_reflections",
]

# ── Fold (port of fold.ts) ───────────────────────────────────────────────────


@dataclass(frozen=True)
class FoldedLedger:
    """The folded ledger (upstream ``FoldedLedger``).

    ``observations`` includes dropped observations (first-valid, in
    ``(created_at, id)`` order); ``active_observations`` is
    ``observations`` minus the dropped ids, in the same order.
    """

    observations: tuple[ObservationDraft, ...]
    active_observations: tuple[ObservationDraft, ...]
    dropped_observation_ids: frozenset[str]
    reflections: tuple[ReflectionDraft, ...]
    observations_by_id: Mapping[str, ObservationDraft]
    reflections_by_id: Mapping[str, ReflectionDraft]


def fold_entries(entries: Sequence[LedgerEntry]) -> FoldedLedger:
    """Fold ledger rows: first-valid-record-wins, persistent tombstones.

    Rows are processed sorted by ``(created_at, id)`` — the store's
    order — and the input is never mutated. A row converts through
    ``entry_to_observation`` or ``entry_to_reflection`` (chosen by
    ``kind``); a ``None`` result, or an unknown ``kind``, means the row
    is ignored. An observation row with ``tombstoned_at`` set adds its
    id to ``dropped_observation_ids`` and still counts as a first-valid
    observation when it is the first one seen. Drops persist: a later
    non-tombstoned row for a dropped id does not revive it.
    """
    observations_by_id: dict[str, ObservationDraft] = {}
    reflections_by_id: dict[str, ReflectionDraft] = {}
    dropped_observation_ids: set[str] = set()

    for entry in sorted(entries, key=lambda e: (e.created_at, e.id)):
        if entry.kind == "observation":
            observation = entry_to_observation(entry)
            if observation is None:
                continue
            if entry.tombstoned_at is not None:
                dropped_observation_ids.add(observation.id)
            observations_by_id.setdefault(observation.id, observation)
        elif entry.kind == "reflection":
            reflection = entry_to_reflection(entry)
            if reflection is None:
                continue
            reflections_by_id.setdefault(reflection.id, reflection)
        # Unknown kinds are ignored (upstream ignores unknown custom entries).

    observations = tuple(observations_by_id.values())
    active_observations = tuple(
        observation for observation in observations if observation.id not in dropped_observation_ids
    )
    return FoldedLedger(
        observations=observations,
        active_observations=active_observations,
        dropped_observation_ids=frozenset(dropped_observation_ids),
        reflections=tuple(reflections_by_id.values()),
        observations_by_id=observations_by_id,
        reflections_by_id=reflections_by_id,
    )


# ── Selection (port of render-summary.ts) ────────────────────────────────────


def score_observation(observation: ObservationDraft, index: int, total: int) -> float:
    """Upstream ``scoreObservation``: the relevance tier dominates (10
    for high/critical, 5 for medium, 1 for low) plus recency — position
    in the list (0 = oldest, total-1 = newest) — which is 1 for a
    single-item list.
    """
    if observation.relevance in ("high", "critical"):
        base = 10.0
    elif observation.relevance == "medium":
        base = 5.0
    else:
        base = 1.0
    recency = index / (total - 1) if total > 1 else 1.0
    return base + recency


def select_prior_observations(
    observations: Sequence[ObservationDraft], max_tokens: int
) -> tuple[ObservationDraft, ...]:
    """Upstream ``selectPriorObservations``: rank by score, descending
    (ties kept stable by original index), then walk the ranked list
    building the rendered text and SKIP an item — continuing — when
    adding it would exceed ``max_tokens``. Returns the selected items in
    their ORIGINAL order; whole records only, never truncated.
    """
    ranked: list[tuple[float, int, ObservationDraft]] = [
        (score_observation(observation, index, len(observations)), index, observation)
        for index, observation in enumerate(observations)
    ]
    # Stable sort: equal scores keep their original (index) order.
    ranked.sort(key=lambda item: -item[0])
    selected: list[tuple[int, ObservationDraft]] = []
    rendered = ""
    for _score, index, observation in ranked:
        next_rendered = rendered + ("\n" if selected else "") + observation_summary_line(observation)
        if estimate_tokens(next_rendered) > max_tokens:
            continue
        selected.append((index, observation))
        rendered = next_rendered
    selected.sort(key=lambda item: item[0])
    return tuple(observation for _index, observation in selected)


def select_prior_reflections(
    reflections: Sequence[ReflectionDraft], max_tokens: int
) -> tuple[ReflectionDraft, ...]:
    """Upstream ``selectPriorReflections``: walk newest-first with the
    same accumulate-and-skip rule, then return the selection in
    chronological order."""
    selected: list[ReflectionDraft] = []
    rendered = ""
    for i in range(len(reflections) - 1, -1, -1):
        reflection = reflections[i]
        next_rendered = rendered + ("\n" if selected else "") + reflection_summary_line(reflection)
        if estimate_tokens(next_rendered) > max_tokens:
            continue
        selected.append(reflection)
        rendered = next_rendered
    selected.reverse()
    return tuple(selected)


# ── Views (port of projection.ts) ────────────────────────────────────────────


@dataclass(frozen=True)
class LedgerProjection:
    """A projection of the folded ledger: the observation and
    reflection sets one view renders."""

    observations: tuple[ObservationDraft, ...]
    reflections: tuple[ReflectionDraft, ...]


def project_ledger(
    entries: Sequence[LedgerEntry],
    view: Literal["visible", "full", "compaction"],
    pool_max_tokens: float = 20_000,
    reflections_max_tokens: float = 8_000,
) -> LedgerProjection:
    """Project the stored rows for one view.

    - ``full`` / ``visible`` — every active observation and every
      reflection, uncapped. Upstream ties these to compaction events
      (its "no compaction has run yet" branch returns the full
      projection); Open WebUI has no compaction entries, so both are
      the full projection.
    - ``compaction`` — active observations through
      ``select_prior_observations(pool_max_tokens)`` and reflections
      through ``select_prior_reflections(reflections_max_tokens)``
      (upstream's ``observationsPoolMaxTokens`` /
      ``reflectionsPoolMaxTokens``). As in upstream's
      ``config.observationsPoolMaxTokens > 0 && Number.isFinite(...)``
      guard, a cap that is not positive and finite leaves that pool
      uncapped.

    An unknown view raises ``ValueError``.
    """
    folded = fold_entries(entries)
    if view in ("full", "visible"):
        return LedgerProjection(observations=folded.active_observations, reflections=folded.reflections)
    if view == "compaction":
        observations = folded.active_observations
        if pool_max_tokens > 0 and math.isfinite(pool_max_tokens):
            observations = select_prior_observations(folded.active_observations, int(pool_max_tokens))
        reflections = folded.reflections
        if reflections_max_tokens > 0 and math.isfinite(reflections_max_tokens):
            reflections = select_prior_reflections(folded.reflections, int(reflections_max_tokens))
        return LedgerProjection(observations=observations, reflections=reflections)
    raise ValueError(f"Unknown ledger view: {view!r}")


# ── Rendering (port of render-summary.ts) ────────────────────────────────────

#: Upstream ``OM_INSTRUCTIONS_FULL``, with each backticked ``recall``
#: renamed ``blackhole_recall`` (the `#N:path` drill-down text is kept).
OM_INSTRUCTIONS_FULL = """Bracketed ids in reflections and observations connect to their source session entries. These are condensed memories from earlier in this session.
When entries conflict, the most recent observation reflects the latest known state.
Use `blackhole_recall` with an id to retrieve original context, or `#N:path` drill-down to explore file content from referenced entries.
When exact source context is needed for precision or traceability, use the `blackhole_recall` tool with the relevant observation or reflection id. This is especially useful when a reflection materially affects a decision or is too compressed to continue confidently."""

#: Upstream ``OM_INSTRUCTIONS_BASIC``, with each backticked ``recall``
#: renamed ``blackhole_recall``.
OM_INSTRUCTIONS_BASIC = """Use `blackhole_recall` with an id to retrieve original context, or `#N:path` drill-down to explore file content from referenced entries.
When entries conflict, the most recent entry reflects the latest known state."""

OM_FOOTER_FULL = f"----\n{OM_INSTRUCTIONS_FULL}\n----"
OM_FOOTER_BASIC = f"----\n{OM_INSTRUCTIONS_BASIC}\n----"


def render_summary(
    reflections: Sequence[ReflectionDraft], observations: Sequence[ObservationDraft]
) -> str:
    """Upstream ``renderSummary``: ``## Reflections`` + lines,
    ``## Observations`` + lines, joined by ``"\\n\\n"``, then the FULL
    footer when there is any content, otherwise the BASIC footer alone."""
    parts: list[str] = []
    if reflections:
        parts.append("## Reflections\n" + "\n".join(reflection_summary_line(r) for r in reflections))
    if observations:
        parts.append("## Observations\n" + "\n".join(observation_summary_line(o) for o in observations))
    footer = OM_FOOTER_FULL if (reflections or observations) else OM_FOOTER_BASIC
    if parts:
        parts.append(footer)
        return "\n\n".join(parts)
    return footer


def _lines_tokens(records: Sequence[ObservationDraft | ReflectionDraft]) -> int:
    """Estimated tokens of the records' summary lines joined with
    ``"\\n"`` — the same lines ``render_summary`` renders — or 0 for no
    records."""
    if not records:
        return 0
    # The sequences this helper sees are homogeneous (one draft type).
    if isinstance(records[0], ReflectionDraft):
        lines = (reflection_summary_line(cast(ReflectionDraft, r)) for r in records)
    else:
        lines = (observation_summary_line(cast(ObservationDraft, o)) for o in records)
    return estimate_tokens("\n".join(lines))


def render_preamble(projection: LedgerProjection, token_budget: int) -> str:
    """The bounded preamble added to the model's context.

    - an empty projection renders ``""`` (the port runs on every
      request, and a footer-only system message in every new chat is
      noise);
    - the FULL footer plus every header and separator
      ``render_summary`` adds around a non-empty section is reserved
      up front (ceil(chars/4) is not additive, so the final rendered
      string is checked against the budget);
    - reflections get ``available // 2``; observations get the rest
      after the selected reflection lines; then reflections are
      re-selected against everything the observations left unused,
      which never uses fewer tokens than the half-split alone (see the
      comment in the body);

    Records are whole, never truncated mid-record, and in
    chronological order; the result never exceeds
    ``max(token_budget, estimate_tokens(OM_FOOTER_FULL))``.
    """
    if not projection.observations and not projection.reflections:
        return ""

    has_reflections = bool(projection.reflections)
    has_observations = bool(projection.observations)
    # Everything render_summary adds around the record lines, reserved
    # for the sections that will be non-empty.
    overhead = ""
    if has_reflections:
        overhead += "## Reflections\n"
        if has_observations:
            overhead += "\n\n"
    if has_observations:
        overhead += "## Observations\n"
    overhead += "\n\n"

    available = token_budget - estimate_tokens(OM_FOOTER_FULL + overhead)
    if available <= 0:
        return OM_FOOTER_FULL

    # Reflections first get half; observations take what that leaves;
    # then reflections are re-selected against everything the
    # observations left unused. The re-selection never uses fewer tokens
    # than the first pass, although it can hold fewer records:
    # - its budget is at least _lines_tokens(first), because the
    #   observations fit in available - _lines_tokens(first);
    # - skip-and-continue at budget _lines_tokens(first) reproduces
    #   `first` exactly, since every partial render it accepted was
    #   within that total;
    # - its token total never decreases as the budget grows: where two
    #   budgets' walks first diverge, the larger takes a record that
    #   would have put the smaller over its budget, so the larger ends
    #   above the smaller's entire total.
    first = select_prior_reflections(projection.reflections, available // 2)
    observations = select_prior_observations(projection.observations, available - _lines_tokens(first))
    reflections = select_prior_reflections(projection.reflections, available - _lines_tokens(observations))

    result = render_summary(reflections, observations)
    # The budget is structurally guaranteed: every header, separator
    # and the full footer are reserved exactly above, and
    # ceil(a/4) + ceil(b/4) >= ceil((a+b)/4), so
    # estimate_tokens(result) <= estimate_tokens(footer + overhead) +
    # _lines_tokens(reflections) + _lines_tokens(observations) <=
    # token_budget. A section that selects nothing leaves its header
    # out, which only adds slack; the reflection lines fit in
    # available - _lines_tokens(observations) by construction.
    if not observations and not reflections:
        return OM_FOOTER_FULL
    return result


# ── Export (shape port of project-recall/format-export.ts) ───────────────────


def _one_line(content: str) -> str:
    """Content on one line: any newline collapses to a space
    defensively (content is already single-line by agent validation)."""
    return content.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def render_export(chat_id: str, projection: LedgerProjection, generated_at: float | None = None) -> str:
    """The one-chat markdown export.

    Shape only of the upstream export (Open WebUI exports a single chat,
    not a cross-session cluster): a title, a generated/meta line, then
    the ``## Reflections`` and ``## Observations`` sections, records
    chronological and uncapped. An empty section shows ``- (none)``;
    ``generated_at=None`` means now.
    """
    stamp = datetime.fromtimestamp(
        generated_at if generated_at is not None else time.time(), tz=timezone.utc
    ).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# Blackhole Memory Export — {chat_id}",
        "",
        f"_Generated {stamp} UTC · {len(projection.reflections)} reflections · {len(projection.observations)} observations_",
        "",
        "## Reflections",
        "",
    ]
    if projection.reflections:
        lines.extend(f"- {_one_line(reflection.content)}" for reflection in projection.reflections)
    else:
        lines.append("- (none)")
    lines.extend(["", "## Observations", ""])
    if projection.observations:
        lines.extend(
            f"- [{observation.relevance}] {observation.timestamp} {_one_line(observation.content)}"
            for observation in projection.observations
        )
    else:
        lines.append("- (none)")
    return "\n".join(lines)
