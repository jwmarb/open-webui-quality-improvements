"""Worker agents (Tasks 6-8 of the pi-blackhole port).

The Observer (Task 6), Reflector (Task 7) and Dropper (Task 8) each
make ONE non-streaming model call through ``om.call_model`` and return
structured drafts, in the order the runtime (Task 9) will call them:
- ``observer`` — compresses a conversation chunk into rated,
  source-anchored observations (``OBSERVER_SYSTEM``,
  ``serialize_chunk``, ``build_observer_request``,
  ``parse_observer_response``, ``observer_coverage``, ``run_observer``).
- ``reflector`` — distills durable reflections from active
  observations (``REFLECTOR_SYSTEM``, ``ReflectionDraft``,
  ``build_reflector_request``, ``parse_reflector_response``,
  ``run_reflector``).
- ``dropper`` — proposes which active observations are safe to
  remove; a deterministic ranker and a hard cap decide what is
  actually dropped (``DROPPER_SYSTEM``,
  ``build_dropper_request``, ``normalize_drop_ids``,
  ``select_drop_candidates``, ``parse_dropper_response``,
  ``run_dropper``), plus the pool-pressure math from upstream
  ``selection.ts``.
- ``common`` — helpers shared by the workers: record-content
  truncation, ``join_or_empty``, and the summary-line renderers.
- ``coverage`` — the reflection coverage tiers and the
  coverage-tagged observation line (ported for the Dropper, used by
  the Reflector's prompt).
"""

from __future__ import annotations

from open_webui_blackhole.om.agents.common import (
    MAX_RECORD_CONTENT_CHARS,
    existing_observations_summary,
    existing_reflections_summary,
    join_or_empty,
    observation_summary_line,
    reflection_summary_line,
    truncate_record_content,
)
from open_webui_blackhole.om.agents.coverage import (
    REFLECTION_COVERAGE_DROP_RANK,
    REFLECTION_COVERAGE_TIERS,
    coverage_tier_for_observation,
    observation_to_coverage_line,
    reflection_coverage_map,
    reflection_coverage_tier_for_count,
    reflection_support_counts,
)
from open_webui_blackhole.om.agents.observer import (
    ChunkEntry,
    OBSERVATION_TIMESTAMP_PATTERN,
    OBSERVER_SYSTEM,
    ObservationDraft,
    ObserverResult,
    SerializedChunk,
    build_observer_request,
    observer_coverage,
    parse_observer_response,
    run_observer,
    serialize_chunk,
)
from open_webui_blackhole.om.agents.dropper import (
    DROPPER_SYSTEM,
    DROP_LOW_URGENCY_FULLNESS,
    DROP_MAX_FULLNESS,
    DROP_MAX_RATIO,
    DROP_MEDIUM_URGENCY_FULLNESS,
    DROP_MIN_RATIO,
    DROP_SKIP_FULLNESS,
    RELEVANCE_DROP_RANK,
    build_dropper_request,
    drop_urgency_for_fullness,
    max_drop_count_for_pool,
    normalize_drop_ids,
    observation_pool_fullness,
    parse_dropper_response,
    run_dropper,
    select_drop_candidates,
)
from open_webui_blackhole.om.agents.reflector import (
    REFLECTOR_SYSTEM,
    ReflectionDraft,
    build_reflector_request,
    parse_reflector_response,
    run_reflector,
)

__all__ = [
    "ChunkEntry",
    "DROPPER_SYSTEM",
    "DROP_LOW_URGENCY_FULLNESS",
    "DROP_MAX_FULLNESS",
    "DROP_MAX_RATIO",
    "DROP_MEDIUM_URGENCY_FULLNESS",
    "DROP_MIN_RATIO",
    "DROP_SKIP_FULLNESS",
    "MAX_RECORD_CONTENT_CHARS",
    "OBSERVATION_TIMESTAMP_PATTERN",
    "OBSERVER_SYSTEM",
    "ObservationDraft",
    "ObserverResult",
    "REFLECTION_COVERAGE_DROP_RANK",
    "REFLECTION_COVERAGE_TIERS",
    "REFLECTOR_SYSTEM",
    "RELEVANCE_DROP_RANK",
    "ReflectionDraft",
    "SerializedChunk",
    "build_dropper_request",
    "build_observer_request",
    "build_reflector_request",
    "coverage_tier_for_observation",
    "drop_urgency_for_fullness",
    "existing_observations_summary",
    "existing_reflections_summary",
    "join_or_empty",
    "max_drop_count_for_pool",
    "normalize_drop_ids",
    "observation_pool_fullness",
    "observation_summary_line",
    "observation_to_coverage_line",
    "observer_coverage",
    "parse_dropper_response",
    "parse_observer_response",
    "parse_reflector_response",
    "reflection_coverage_map",
    "reflection_coverage_tier_for_count",
    "reflection_summary_line",
    "reflection_support_counts",
    "run_dropper",
    "run_observer",
    "run_reflector",
    "select_drop_candidates",
    "serialize_chunk",
    "truncate_record_content",
]
