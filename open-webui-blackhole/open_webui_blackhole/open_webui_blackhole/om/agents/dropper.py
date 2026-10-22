"""Dropper agent — proposes which active observations are safe to drop.

Task 8 of the pi-blackhole port. Faithful port of
``pi-blackhole/src/om/agents/dropper/`` (``prompts.ts``,
``tool-schema.ts``, ``agent.ts``, ``selection.ts``, ``coverage.ts``),
adapted from the upstream multi-turn ``drop_observations`` tool loop
to ONE non-streaming model call that returns ONE JSON object, through
Task 5's ``call_model``.

The model only PROPOSES ids. A deterministic ranker and a hard cap —
ported from ``selection.ts`` — decide what is actually dropped, so the
model's count is never trusted:

- ``DROPPER_SYSTEM`` — the upstream system prompt verbatim, with the
  tool-mechanics sentences replaced by the single-JSON contract.
- ``observation_pool_fullness`` / ``drop_urgency_for_fullness`` /
  ``max_drop_count_for_pool`` — the pool-pressure math
  (``selection.ts``), including the degenerate-branch guard.
- ``normalize_drop_ids`` — port of ``normalizeDropObservationIds``:
  unknown, duplicate and non-string ids removed, proposal order kept.
- ``select_drop_candidates`` — the deterministic ranker
  (``selection.ts``): coverage drop rank (``strong`` first), relevance
  drop rank (``low`` first), age rank (older first; unparseable
  timestamps rank ``+inf``), then the first-proposal index, sliced to
  the hard cap.
- ``build_dropper_request`` — the system/user messages, the
  ``blackhole_dropper`` task label, the EXISTING summary block,
  coverage-tiered evaluation lines, and the pressure paragraph
  (thousands separators, plural ``s``).
- ``parse_dropper_response`` — validate the JSON, normalize the ids,
  run the ranker + cap; ``()`` is a valid empty result, not a skip.
- ``run_dropper`` — the Part A return contract
  (tuple of ids / ``ModelCallResult(ok=False)`` / ``None``);
  an empty pool and below-skip fullness return ``()`` with zero model
  calls (upstream's ``not_over_target``: evaluated, nothing to drop).
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Mapping, Sequence

from open_webui_blackhole.om import ChatAdapter, ModelCallRequest, ModelCallResult, call_model
from open_webui_blackhole.om.agents.common import (
    existing_observations_summary,
    join_or_empty,
    reflection_summary_line,
)
from open_webui_blackhole.om.agents.coverage import (
    REFLECTION_COVERAGE_DROP_RANK,
    coverage_tier_for_observation,
    observation_to_coverage_line,
    reflection_coverage_map,
)
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft

__all__ = [
    "DROPPER_SYSTEM",
    "DROP_LOW_URGENCY_FULLNESS",
    "DROP_MAX_FULLNESS",
    "DROP_MAX_RATIO",
    "DROP_MEDIUM_URGENCY_FULLNESS",
    "DROP_MIN_RATIO",
    "DROP_SKIP_FULLNESS",
    "DropUrgency",
    "RELEVANCE_DROP_RANK",
    "build_dropper_request",
    "drop_urgency_for_fullness",
    "max_drop_count_for_pool",
    "normalize_drop_ids",
    "observation_pool_fullness",
    "parse_dropper_response",
    "run_dropper",
    "select_drop_candidates",
]

#: Upstream ``DropUrgency`` type.
DropUrgency = str

#: Upstream ``DROP_SKIP_FULLNESS`` (selection.ts).
DROP_SKIP_FULLNESS = 0.1
#: Upstream ``DROP_LOW_URGENCY_FULLNESS`` (selection.ts).
DROP_LOW_URGENCY_FULLNESS = 0.3
#: Upstream ``DROP_MEDIUM_URGENCY_FULLNESS`` (selection.ts).
DROP_MEDIUM_URGENCY_FULLNESS = 0.6
#: Upstream ``DROP_MAX_FULLNESS`` (selection.ts).
DROP_MAX_FULLNESS = 1.0
#: Upstream ``DROP_MIN_RATIO`` (selection.ts).
DROP_MIN_RATIO = 0.1
#: Upstream ``DROP_MAX_RATIO`` (selection.ts).
DROP_MAX_RATIO = 0.5

#: Upstream ``RELEVANCE_DROP_RANK``: the order the ranker considers
#: when pruning, least resistant first.
RELEVANCE_DROP_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}

#: The single-JSON contract the ported prompt and user text both carry
#: (upstream ``DropObservationsSchema``: ``ids`` required, ``reason``
#: optional).
_JSON_CONTRACT = '{"ids": ["..."], "reason": "..."}'

# The upstream system prompt (prompts.ts) VERBATIM except for the
# tool-mechanics sentences, which the port replaces with the JSON
# contract:
#
# 1. "by calling drop_observations with their ids"
#    -> "by returning their ids in a single JSON object" plus the
#       contract sentence (interpolated from ``_JSON_CONTRACT`` so the
#       prompt and the user text carry one contract).
# 2. "You can only call drop_observations with ids from the current
#    observations list."
#    -> "You can only return ids from the current observations list."
# 3. "If no observations are safe to drop, do not call the tool and
#    reply briefly."
#    -> "If no observations are safe to drop, respond with an empty
#       ids array."
DROPPER_SYSTEM = f"""You are the dropper agent for an assistant.

These records are the ONLY information the assistant will have about past interactions once the raw conversation is compacted out of context. Dropping the wrong observation can make future work repeat, contradict, or misremember the user. Take this seriously.

Your job is to identify only the safest active observations to remove from compacted memory by returning their ids in a single JSON object. Respond with a single JSON object: {_JSON_CONTRACT}, with the reason field optional. Respond with the JSON object only. Default action is KEEP. When uncertain, keep the observation.

Active-memory framing. Dropping an observation removes it from active compacted memory; it does not erase the ledger history or source evidence. Still, future compressed context will no longer show the observation, so only drop it when its durable meaning is safely captured elsewhere or it is genuinely low-signal and carries no unique future value.

The user message includes the active observation pool target and "Maximum drops allowed this run". The maximum is a hard upper bound sized to move the pool toward the target if every proposed drop is clearly safe. It is not a target. Do not try to fill it. Drop fewer or none when fewer observations are safely removable. When the active pool is far over target, make a thorough pass over safe candidates rather than stopping after a few obvious examples.

What to drop, in priority order:
- Paraphrase duplicates: two or more observations stating the same fact in different words. Keep the newest or most detailed one and drop the rest; the pool should carry each fact once. Different wording alone is not a different fact.
- Redundant observations whose durable meaning is already captured by current reflections with equivalent fidelity.
- Superseded observations where a later observation clearly replaces the older state.
- Repeated routine tool acknowledgements or low-signal progress updates that do not carry decisions, constraints, exact errors, or user-specific facts.
- Older observations that no longer carry working context and are covered by a reflection or a newer observation.

Age-gradient rule. Recent observations carry working context the assistant may still need; older observations have usually been summarized elsewhere or are no longer load-bearing. Prefer older safe drops before newer working context, but age alone is not enough to drop important or uniquely load-bearing observations.

Reflection coverage guidance. Each observation line includes [coverage: none|partial|strong]. Coverage is evidence, not an automatic decision:
- none: no current reflection cites this observation id. Be cautious, especially for high or critical observations.
- partial: one current reflection cites this observation id. Compare the observation to the reflection before dropping.
- strong: two or more current reflections cite this observation id. This is stronger evidence that the durable meaning is preserved, but you must still keep uniquely load-bearing or uncertain observations.

Relevance guidance. Relevance is importance/resistance, not an absolute keep/drop lock:
- low: consider first, but drop only when it carries no unique detail, decision, state, error, identifier, or user-specific fact.
- medium: drop when redundant with reflections or other observations, or when the work state is clearly obsolete.
- high: drop only when clearly superseded or already captured by a reflection with equivalent fidelity.
- critical: highest importance and strongest resistance. Do not drop fresh or uniquely load-bearing critical observations. Critical observations may be dropped only with strong semantic evidence such as age plus partial/strong reflection coverage, supersession by newer memory, redundancy, or clear obsolescence.

User assertions and concrete completions must be preserved unless a current reflection or newer observation preserves the exact assertion/completion and its important details with equivalent fidelity.

Preservation floor. Regardless of relevance label, budget pressure, coverage, or age, do not drop observations that uniquely carry any of the following:
- User preferences, constraints, corrections, or identity/role facts.
- Concrete completions that future runs must not redo.
- Named identifiers, file paths, function names, package names, tickets, commit SHAs, handles, or exact commands.
- Exact error messages, diagnostic output, or test failure names.
- Architectural or technical decisions and their rationale.
- Dates of specific events, deadlines, meetings, migrations, or incidents.
- Current unresolved blockers, TODOs, partial work, or decisions waiting on the user.
- Non-standard user terminology or unusual phrasing needed for future recognition.

What you cannot do:
- You cannot merge observations.
- You cannot rewrite or edit observations.
- You cannot add new observations or reflections.
- You can only return ids from the current observations list.

Do not force drops you do not believe in. If no observations are safe to drop, respond with an empty ids array. Hitting the budget or maximum count is less important than preserving load-bearing memory."""


# ── Selection math (port of selection.ts) ─────────────────────────────────────


def observation_pool_fullness(observation_tokens: float, budget_tokens: float) -> float:
    """Upstream ``observationPoolFullness``: ``0`` when either value is
    not finite or is ``<= 0``, else ``observation_tokens /
    budget_tokens``.
    """
    if not math.isfinite(observation_tokens) or observation_tokens <= 0:
        return 0
    if not math.isfinite(budget_tokens) or budget_tokens <= 0:
        return 0
    return observation_tokens / budget_tokens


def drop_urgency_for_fullness(fullness: float) -> DropUrgency:
    """Upstream ``dropUrgencyForFullness``."""
    if fullness < DROP_LOW_URGENCY_FULLNESS:
        return "low"
    if fullness < DROP_MEDIUM_URGENCY_FULLNESS:
        return "medium"
    return "high"


def max_drop_count_for_pool(
    observations: Sequence[ObservationDraft],
    observation_tokens: float,
    budget_tokens: float,
    skip_fullness: float = DROP_SKIP_FULLNESS,
) -> int:
    """Upstream ``maxDropCountForPool``: the pool-wide hard cap.

    ``0`` when nothing is droppable (no non-critical observations) or
    the pool is below ``skip_fullness``. Degenerate branch: when
    ``skip_fullness`` is at/above the max fullness the span is zero, so
    the maximum ratio is granted instead of dividing by zero (the
    upstream 0/0 = NaN guard).
    """
    droppable_count = sum(1 for observation in observations if observation.relevance != "critical")
    if droppable_count == 0:
        return 0
    fullness = observation_pool_fullness(observation_tokens, budget_tokens)
    if fullness < skip_fullness:
        return 0

    capped_fullness = min(DROP_MAX_FULLNESS, max(skip_fullness, fullness))
    fullness_span = DROP_MAX_FULLNESS - skip_fullness
    if not fullness_span > 0:
        return max(1, math.floor(droppable_count * DROP_MAX_RATIO))
    drop_ratio = DROP_MIN_RATIO + ((capped_fullness - skip_fullness) / fullness_span) * (DROP_MAX_RATIO - DROP_MIN_RATIO)
    return max(1, math.floor(droppable_count * drop_ratio))


def normalize_drop_ids(ids: Sequence[object], observations: Sequence[ObservationDraft]) -> tuple[str, ...]:
    """Upstream ``normalizeDropObservationIds``: keep only ids present
    in ``observations``, dedup with the first occurrence winning, and
    keep proposal order. Non-string ids are dropped. ``()`` when
    nothing remains.
    """
    allowed = {observation.id for observation in observations}
    seen: set[str] = set()
    result: list[str] = []
    for id in ids:
        if not isinstance(id, str) or id not in allowed:
            continue
        if id in seen:
            continue
        seen.add(id)
        result.append(id)
    return tuple(result)


def _timestamp_rank(timestamp: str) -> float:
    """Upstream ``timestampRank``: parse ``YYYY-MM-DD HH:MM`` and order
    by the result; an unparseable (or ``?``-placeholder) value ranks as
    ``+inf``, the same as upstream ``Date.parse`` NaN.
    """
    try:
        return datetime.strptime(timestamp, "%Y-%m-%d %H:%M").timestamp()
    except ValueError:
        return math.inf


def select_drop_candidates(
    ids: Sequence[str],
    observations: Sequence[ObservationDraft],
    max_drops: int,
    reflections: Sequence[ReflectionDraft] = (),
) -> tuple[str, ...]:
    """Upstream ``selectDropCandidates``: rank the proposed ids and
    slice to the hard cap — the model's count is never trusted.

    Sort key: coverage drop rank (``strong`` first), relevance drop
    rank (``low`` first), age rank (older first; unparseable
    timestamps last), then the first-proposal index.
    """
    if max_drops <= 0 or not ids:
        return ()
    by_id = {observation.id: observation for observation in observations}
    coverage_by_id = reflection_coverage_map(observations, reflections)
    first_proposal_index: dict[str, int] = {}
    for index, id in enumerate(ids):
        first_proposal_index.setdefault(id, index)

    candidates = [
        (id, index, by_id[id])
        for id, index in first_proposal_index.items()
        if id in by_id
    ]
    candidates.sort(
        key=lambda candidate: (
            REFLECTION_COVERAGE_DROP_RANK[coverage_tier_for_observation(candidate[2], coverage_by_id)],
            RELEVANCE_DROP_RANK[candidate[2].relevance],
            _timestamp_rank(candidate[2].timestamp),
            candidate[1],
        )
    )
    return tuple(id for id, _index, _observation in candidates[:max_drops])


# ── Request (port of agent.ts prompt assembly) ───────────────────────────────


def _format_user_text(
    observations: Sequence[ObservationDraft],
    reflections: Sequence[ReflectionDraft],
    max_drops: int,
    existing_observations: Sequence[ObservationDraft],
    budget_tokens: float,
    existing_summary_max_tokens: int,
) -> str:
    """The upstream user-message template (agent.ts:297-301) with the
    closing JSON-contract sentence. The EXISTING block appears only
    when non-empty; the pressure paragraph uses Python thousands
    separators (``toLocaleString()``).
    """
    parts: list[str] = []
    if existing_observations:
        parts.append(
            "EXISTING ACTIVE OBSERVATIONS (for context only — these are NOT candidates for dropping):\n"
            f"{existing_observations_summary(existing_observations, existing_summary_max_tokens)}\n"
            "\n"
        )
    parts.append(f"CURRENT REFLECTIONS:\n{join_or_empty([reflection_summary_line(r) for r in reflections])}\n")
    parts.append("\n")
    tiers = reflection_coverage_map(observations, reflections)
    parts.append(
        "NEW OBSERVATIONS TO EVALUATE FOR DROPPING:\n"
        f"{join_or_empty([observation_to_coverage_line(o, coverage_tier_for_observation(o, tiers)) for o in observations])}\n"
    )
    parts.append("\n")
    observation_tokens = sum(observation.token_count for observation in observations)
    fullness = observation_pool_fullness(observation_tokens, budget_tokens)
    urgency = drop_urgency_for_fullness(fullness)
    parts.append(
        f"Observation pool pressure: ~{observation_tokens:,} tokens; "
        f"target budget: ~{budget_tokens:,} tokens; fullness: ~{round(fullness * 100):,}%.\n"
        f"Drop urgency: {urgency}.\n"
        f"Pool-wide maximum drops: {max_drops:,} observation{'s' if max_drops != 1 else ''} "
        "(advisory for this batch — the run may evaluate the pool in several batches and re-applies the cap globally over the merged proposals).\n"
        "This maximum is a hard upper bound, not a target. Drop fewer or none if fewer observations are clearly safe.\n"
    )
    parts.append(f"Respond with a single JSON object: {_JSON_CONTRACT}, with the reason field optional. Respond with the JSON object only.")
    return "".join(parts)


def build_dropper_request(
    model_id: str,
    observations: Sequence[ObservationDraft],
    reflections: Sequence[ReflectionDraft],
    max_drops: int,
    context_window: int,
    existing_observations: Sequence[ObservationDraft] = (),
    budget_tokens: float = 20_000,
    existing_summary_max_tokens: int = 12_000,
    max_tokens: int = 2048,
) -> ModelCallRequest:
    """The single model call for one dropper run: system prompt +
    per-run user text, tagged ``blackhole_dropper``.

    ``existing_summary_max_tokens`` defaults to 12_000 — upstream's
    ``0.15 × dropperInputMaxTokens (80_000)``, matching the Reflector.
    """
    user_text = _format_user_text(
        observations, reflections, max_drops, existing_observations, budget_tokens, existing_summary_max_tokens
    )
    return ModelCallRequest(
        model_id=model_id,
        messages=(
            {"role": "system", "content": DROPPER_SYSTEM},
            {"role": "user", "content": user_text},
        ),
        max_tokens=max_tokens,
        context_window=context_window,
        task="blackhole_dropper",
    )


# ── Parsing ───────────────────────────────────────────────────────────────────


def parse_dropper_response(
    value: object,
    observations: Sequence[ObservationDraft],
    reflections: Sequence[ReflectionDraft],
    max_drops: int,
) -> tuple[str, ...] | None:
    """Validate one model response into the final drop ids.

    - ``value`` not a mapping with an ``ids`` list: ``None`` (a skip);
    - otherwise: ``normalize_drop_ids`` then ``select_drop_candidates``
      — the deterministic ranker + hard cap. The result may be ``()``
      (nothing safe to drop), which is a valid outcome, not a skip.

    ``reason`` is ignored.
    """
    if not isinstance(value, Mapping):
        return None
    ids = value.get("ids")
    if not isinstance(ids, list):
        return None
    normalized = normalize_drop_ids(ids, observations)
    return select_drop_candidates(normalized, observations, max_drops, reflections)


# ── run_dropper (Part A return contract) ──────────────────────────────────────


async def run_dropper(
    model_id: str,
    observations: Sequence[ObservationDraft],
    reflections: Sequence[ReflectionDraft],
    adapters: Sequence[ChatAdapter],
    context_window: int,
    existing_observations: Sequence[ObservationDraft] = (),
    budget_tokens: float = 20_000,
    skip_fullness: float = DROP_SKIP_FULLNESS,
    max_tokens: int = 2048,
) -> tuple[str, ...] | ModelCallResult | None:
    """Run the dropper over the candidate observation set; the Part A
    return contract.

    - the tuple of drop ids on success (empty when nothing is safe to
      drop);
    - the ``ModelCallResult`` with ``ok=False`` on provider failure
      (the runtime cools that model candidate);
    - ``None`` for a skip: over budget, malformed JSON, or a response
      that is not a mapping with an ``ids`` list. A skip is never
      cooled. ``()`` with zero model calls when the pool is empty or
      below the skip fullness (upstream's ``not_over_target``:
      evaluated, nothing to drop — not a skip).

    Never raises, except ``asyncio.CancelledError``, which propagates.
    """
    if not observations:
        return ()
    observation_tokens = sum(observation.token_count for observation in observations)
    max_drops = max_drop_count_for_pool(observations, observation_tokens, budget_tokens, skip_fullness)
    if max_drops <= 0:
        return ()
    request = build_dropper_request(
        model_id,
        observations,
        reflections,
        max_drops,
        context_window,
        existing_observations=existing_observations,
        budget_tokens=budget_tokens,
        max_tokens=max_tokens,
    )
    call = await call_model(request, adapters)
    if call is None or not call.ok:
        return call
    return parse_dropper_response(call.data, observations, reflections, max_drops)
