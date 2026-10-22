"""Reflection coverage tiers (port of pi-blackhole
``src/om/agents/dropper/coverage.ts``).

How much of an observation's durable meaning is already preserved by
current reflections, as the dropper (Task 8) and the reflector's
prompt lines need it:

- ``REFLECTION_COVERAGE_TIERS`` / ``REFLECTION_COVERAGE_DROP_RANK`` —
  the tier vocabulary and the dropper's drop priority.
- ``reflection_support_counts`` — per-observation support counts; a
  reflection counts once per unique id, even when it repeats one.
- ``reflection_coverage_tier_for_count`` — 0 → ``none``, 1 →
  ``partial``, 2+ → ``strong``.
- ``reflection_coverage_map`` — the tier for every observation id.
- ``coverage_tier_for_observation`` — missing ids are ``none``.
- ``observation_to_coverage_line`` — the exact line upstream's
  ``observationToReflectorLine`` and ``observationToDropperLine``
  both produce.

The debug-only ``summarize*`` helpers upstream are not needed by the
port.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Mapping, Sequence
if TYPE_CHECKING:
    from open_webui_blackhole.om.agents.observer import ObservationDraft
    from open_webui_blackhole.om.agents.reflector import ReflectionDraft

__all__ = [
    "REFLECTION_COVERAGE_DROP_RANK",
    "REFLECTION_COVERAGE_TIERS",
    "coverage_tier_for_observation",
    "observation_to_coverage_line",
    "reflection_coverage_map",
    "reflection_coverage_tier_for_count",
    "reflection_support_counts",
]

#: Upstream ``REFLECTION_COVERAGE_TIERS``.
REFLECTION_COVERAGE_TIERS: tuple[str, ...] = ("none", "partial", "strong")

#: Upstream ``REFLECTION_COVERAGE_DROP_RANK``: the order the dropper
#: considers when pruning, strongest support first.
REFLECTION_COVERAGE_DROP_RANK: dict[str, int] = {"strong": 0, "partial": 1, "none": 2}


def reflection_support_counts(reflections: Sequence[ReflectionDraft]) -> dict[str, int]:
    """Upstream ``reflectionSupportCounts``: how many reflections
    support each observation id — once per unique id per reflection,
    even when a reflection repeats an id.
    """
    counts: dict[str, int] = {}
    for reflection in reflections:
        for oid in set(reflection.supporting_observation_ids):
            counts[oid] = counts.get(oid, 0) + 1
    return counts


def reflection_coverage_tier_for_count(count: int) -> str:
    """Upstream ``reflectionCoverageTierForCount``."""
    if count <= 0:
        return "none"
    if count == 1:
        return "partial"
    return "strong"


def reflection_coverage_map(
    observations: Sequence[ObservationDraft], reflections: Sequence[ReflectionDraft]
) -> dict[str, str]:
    """Upstream ``reflectionCoverageMap``: the tier for every
    observation id; an observation no reflection supports is ``none``.
    """
    counts = reflection_support_counts(reflections)
    return {
        observation.id: reflection_coverage_tier_for_count(counts.get(observation.id, 0))
        for observation in observations
    }


def coverage_tier_for_observation(observation: ObservationDraft, coverage_by_id: Mapping[str, str]) -> str:
    """Upstream ``coverageTierForObservation``: missing ids are ``none``."""
    return coverage_by_id.get(observation.id, "none")


def observation_to_coverage_line(observation: ObservationDraft, coverage: str) -> str:
    """Upstream ``observationToReflectorLine`` /
    ``observationToDropperLine``:
    ``[id] timestamp [relevance] [coverage: tier] content``.
    """
    return (
        f"[{observation.id}] {observation.timestamp} [{observation.relevance}] "
        f"[coverage: {coverage}] {observation.content}"
    )
