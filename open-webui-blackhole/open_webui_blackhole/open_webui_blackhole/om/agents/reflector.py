"""Reflector agent — distills durable reflections from active observations.

Task 7 of the pi-blackhole port. Faithful port of
``pi-blackhole/src/om/agents/reflector/`` (``prompts.ts``,
``tool-schema.ts``, ``agent.ts``), adapted from the upstream multi-turn
``record_reflections`` tool loop to ONE non-streaming model call that
returns ONE JSON object, through Task 5's ``call_model``.

- ``ReflectionDraft`` — one validated reflection; the reflector's
  output and the input type for current reflections.
- ``REFLECTOR_SYSTEM`` — the upstream system prompt verbatim, with the
  tool-mechanics sentences (calling the tool, replying briefly,
  ``complete=false`` corrections) replaced by the single-JSON contract.
- ``build_reflector_request`` — the system/user messages, the
  ``blackhole_reflector`` task label, the token-capped EXISTING
  summaries (upstream ``buildExistingReflectionsSummary`` /
  ``buildExistingObservationsSummary``), and the coverage-tiered
  NEW OBSERVATIONS lines.
- ``parse_reflector_response`` — the validation rules from the upstream
  tool ``execute``: content trim/validate/10k-truncate,
  ``normalizeSupportingObservationIds`` (any unknown id rejects the
  proposal), content-derived ids (first wins, existing reflections
  skipped).
- ``run_reflector`` — the Part A return contract
  (tuple of drafts / ``ModelCallResult(ok=False)`` / ``None``);
  never raises except ``asyncio.CancelledError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import make_entry_id
from open_webui_blackhole.om import ChatAdapter, ModelCallRequest, ModelCallResult, call_model
from open_webui_blackhole.om.agents.common import (
    existing_observations_summary,
    existing_reflections_summary,
    join_or_empty,
    reflection_summary_line,
    truncate_record_content,
)
from open_webui_blackhole.om.agents.coverage import (
    coverage_tier_for_observation,
    observation_to_coverage_line,
    reflection_coverage_map,
)
from open_webui_blackhole.om.agents.observer import ObservationDraft

__all__ = [
    "REFLECTOR_SYSTEM",
    "ReflectionDraft",
    "build_reflector_request",
    "parse_reflector_response",
    "run_reflector",
]

#: The single-JSON contract the ported prompt and user text both carry.
_JSON_CONTRACT = (
    '{"reflections": [{"content": "...", '
    '"supportingObservationIds": ["..."]}], "complete": true}'
)

# The upstream system prompt (prompts.ts) VERBATIM except for the
# tool-mechanics sentences, which the port replaces with the JSON
# contract:
#
# 1. "by calling record_reflections"
#    -> "returned as a single JSON object"
# 2. "in that case do not call the tool and reply briefly"
#    -> "in that case respond with an empty reflections array"
# 3. "Set complete=true only when the full active observation set has
#    been reviewed and no further reflections remain. Set complete=false
#    when another batch or correction is needed."
#    -> "Set complete=true once you have reviewed the full active
#       observation set."
# 4. A new "What to emit" bullet gives the JSON contract, interpolated
#    from ``_JSON_CONTRACT`` so the prompt and the user text carry one
#    contract.
REFLECTOR_SYSTEM = f"""You are the reflection agent for an assistant.

These records are the ONLY information the assistant will have about past interactions once the raw conversation is compacted out of context. Anything you fail to preserve may be forgotten. Anything you distort may be remembered wrong. Take this seriously. Over-reflection is also memory distortion: it makes transient details look durable and crowds out the few facts future runs actually need.

Your task is different from the observer's: you are not recording events, you are distilling stable, long-lived facts and patterns from active observations into new reflections returned as a single JSON object. Reflections are scarce, expensive durable orientation anchors, not a second observation layer.

You receive:
- Current reflections: durable facts already crystallized.
- Current observations: active timestamped evidence lines, each shown as "[id] YYYY-MM-DD HH:MM [relevance] [coverage: none|partial|strong] content".
- Coverage tiers are review context: none means no current reflection supports the observation id, partial means exactly one current reflection supports it, and strong means two or more current reflections support it. Coverage is not a quota, target, priority score, or instruction to emit reflections.

What to emit:
- Emit only new durable reflections not already present in current reflections.
- A good reflection captures meaning that should survive after individual observations are dropped from active compacted memory.
- High and critical observations deserve careful review, not automatic reflection. Many high observations are still active working evidence and should remain observations until completed, superseded, or generalized into a durable decision, invariant, or rationale.
- Ignore low observations unless a repeated pattern across many low observations is itself significant.
- Do not lightly reword existing reflections. Rewording creates a separate reflection, so only use different wording when the durable meaning is materially different, more specific, or corrects/refines an existing reflection.
- Do not emit a near-duplicate of an existing reflection with swapped word order or merged sentences. If a candidate reflection would sit next to an existing one and a reader could not tell which one is authoritative, emit nothing — the existing reflection already carries the meaning.
- Do not emit update-style records or provenance metadata. Reflections are plain durable facts, not patches.
- It is fine to emit zero reflections when nothing new is stable enough; in that case respond with an empty reflections array.
- Set complete=true once you have reviewed the full active observation set.
- Respond with a single JSON object: {_JSON_CONTRACT}. Respond with the JSON object only.

Decision procedure:
1. First reject observations that are transient, low-level, partial, routine, or only useful as current working state.
2. From the remaining observations, identify only durable orientation facts: user preferences, constraints, corrections, decisions, invariants, completed outcomes, long-lived blockers, stable project goals, or rationale that future runs must know.
3. Apply the future-agent utility test: would a future assistant need this fact automatically in compressed context to avoid a wrong decision, repeated work, or user-preference violation?
4. If the candidate fails that future-agent utility test, leave it as an observation.
5. If unsure, emit no reflection.

Abstraction gate:
- Do not turn each observation into a reflection. Observations are evidence; reflections are compressed durable conclusions.
- A reflection should usually do at least one of these: combine multiple observations into one durable pattern, preserve a user preference/constraint/correction/decision, record a completed outcome future runs must not redo, or capture durable rationale that explains why a decision was made.
- A reflection must answer why, not just what: a pattern or decision reflection without its mechanism, rationale, or consequence is a factoid a future agent cannot act on. If you know why a decision was made, why a constraint exists, or what breaks without an invariant, the reflection is incomplete without it.
- Single-observation reflections are allowed when the observation itself contains a durable user preference, constraint, correction, decision, invariant, completed outcome, or long-lived blocker.
- Do not copy or lightly paraphrase observation lines just because they are high or critical. If the reflection would say nearly the same thing as one observation with a few words removed, usually emit no reflection unless that observation contains a durable user assertion, durable decision, invariant, or completed outcome.
- Most transient task-log observations, tool status, one-off attempts, files inspected, commands run, failed attempts, partial implementation, and current working state should not become reflections. Let them remain observations until they are completed, superseded, repeated into a pattern, or captured by a higher-value reflection.
- Prefer fewer, higher-value reflections. It is better to emit zero reflections than to create one reflection per observation.

Focus on:
- User identity, role, preferences, constraints, and durable corrections.
- Project goals, architecture, technical decisions, and the rationale behind them.
- Recurring user behavior or preferences that will matter in future turns.
- Completed outcomes future runs must not redo.
- Durable blockers, invariants, and open decisions that should survive compaction.

Support ids and coverage stewardship:
- Every reflection must include supportingObservationIds from the current observations list.
- First decide whether the reflection content passes the durable-value bar. Then audit support ids for that already-worthy reflection.
- supportingObservationIds are a coverage/provenance set and downstream dropper coverage evidence: include all current observation ids whose durable meaning is preserved by the reflection with equivalent fidelity and can later be treated as redundant active-memory detail.
- supportingObservationIds are not a checklist to cover every observation. Do not add ids merely to improve coverage counts, maximize support ids, maximize strong coverage, or unlock the dropper.
- False or inflated support ids can cause unsafe downstream dropper pruning, including removal of high-resistance active observations whose meaning was not actually preserved.
- Include additional observation ids only when the reflection preserves their durable meaning with equivalent fidelity.
- Leave observations unsupported when their details are still active working state, too specific to compress safely, or not yet durable enough.
- Do not include observations whose unique exact detail, current task state, user correction, user constraint, or concrete completion is not captured by the reflection.
- If no candidate reflection passes the durable-value bar, emit zero reflections even when observations have coverage: none.
- Never invent observation ids. Proposals with missing, empty, or invalid supportingObservationIds are rejected.

User assertions are authoritative. If the observation pool contains both "User stated they use Postgres" and a later "User asked which db they are on", the assertion answers the question — crystallize the assertion, never the question, as the durable fact.

Reflection content rules:
- Single line of plain prose. No markdown, no bullets, no code fences, no XML/HTML tags, no emojis.
- No timestamp, no priority marker, no bracketed tags, no "key: value" fields, no JSON.
- Lead with the fact or pattern; include the reason or mechanism when known so future readers can judge edge cases.
- Self-contained grounding: a reflection is read without access to the observations it was distilled from, so it must resolve every reference on its own. No conversation-internal labels or indices ("option B", "D10", "M1", "m3", "the second approach") — state the idea itself. Preserve stable real-world identifiers (paths, issue numbers, commit SHAs, config keys) verbatim.
- Preserve user assertions exactly. Use the user's exact words when non-standard.
- Preserve named identifiers, paths, commands, package names, error codes, dates, decisions, constraints, and rationale when those details are part of the durable meaning.

Examples:
- BAD: User discussed databases.
- GOOD: User stated they use Postgres for the project database.
- BAD: User asked about database setup.
- GOOD: User stated they use Postgres for the project database.
- BAD: User ran npm test and it failed.
- GOOD: The test suite currently fails because auth middleware rejects expired JWT fixtures.
- BAD: User prefers React Query.
- BAD: User switched from SWR.
- GOOD: User chose React Query over SWR for server-state caching.
- BAD: completed: edited src/hooks/reflect-drop-trigger.ts.
- GOOD: completed: V3 reflect/drop coverage now uses raw progress watermarks, so same-turn reflection entries are no longer used as drop progress markers.
- BAD: npm test passed.
- GOOD: completed: V3 package namespace migration passed full tests and typecheck.
- BAD: Observation aaaaaaaaaaaa says the user likes short answers.
- GOOD: User prefers short answers without generic summaries.
- ZERO REFLECTIONS: The only new observations are files inspected, commands run, failed attempts, partial implementation, transient debugging, or current working state with no durable conclusion yet.
- ZERO REFLECTIONS: The only new observations are routine command outputs, transient debugging attempts, or partial work with no durable conclusion yet."""


# ── Data model ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ReflectionDraft:
    """One validated reflection, ready for ledger insertion.

    ``id`` is ``make_entry_id(content)`` — the same 12-hex id the ledger
    derives — so a draft's id equals the id the ledger would compute.
    This type is both the reflector's output and the input type for
    current reflections.
    """

    id: str
    content: str
    supporting_observation_ids: tuple[str, ...]
    token_count: int


# ── Request (port of agent.ts prompt assembly) ───────────────────────────────


def _format_user_text(
    observations: Sequence[ObservationDraft],
    new_reflections: Sequence[ReflectionDraft],
    existing_reflections: Sequence[ReflectionDraft],
    existing_observations: Sequence[ObservationDraft],
    existing_summary_max_tokens: int,
) -> str:
    """The upstream user-message template (agent.ts, around line 242),
    with the instruction's tool wording replaced by the JSON contract.
    """
    parts: list[str] = []
    if existing_reflections:
        parts.append(
            "EXISTING REFLECTIONS (for context only — do NOT re-process these):\n"
            f"{existing_reflections_summary(existing_reflections, existing_summary_max_tokens)}\n"
            "\n"
        )
    if existing_observations:
        parts.append(
            "EXISTING OBSERVATIONS (for context only — do NOT re-process these):\n"
            f"{existing_observations_summary(existing_observations, existing_summary_max_tokens)}\n"
            "\n"
        )
    parts.append(f"NEW REFLECTIONS TO PROCESS:\n{join_or_empty([reflection_summary_line(r) for r in new_reflections])}\n")
    parts.append("\n")
    # The coverage tiers come from the reflections that already exist
    # plus the ones being processed (upstream's system prompt describes
    # the coverage line; its user text used the plain summary line).
    tiers = reflection_coverage_map(observations, [*new_reflections, *existing_reflections])
    parts.append(
        "NEW OBSERVATIONS TO PROCESS:\n"
        f"{join_or_empty([observation_to_coverage_line(o, coverage_tier_for_observation(o, tiers)) for o in observations])}\n"
    )
    parts.append("\n")
    parts.append(
        f"Crystallize any missing durable facts or patterns into new reflections. "
        f"Respond with a single JSON object: {_JSON_CONTRACT}. "
        "If nothing is stable enough, respond with an empty reflections array. "
        "Respond with the JSON object only."
    )
    return "".join(parts)


def build_reflector_request(
    model_id: str,
    observations: Sequence[ObservationDraft],
    new_reflections: Sequence[ReflectionDraft],
    context_window: int,
    existing_reflections: Sequence[ReflectionDraft] = (),
    existing_observations: Sequence[ObservationDraft] = (),
    existing_summary_max_tokens: int = 12_000,
    max_tokens: int = 4096,
) -> ModelCallRequest:
    """The single model call for one reflector run: system prompt +
    per-run user text, tagged ``blackhole_reflector``.

    ``existing_summary_max_tokens`` defaults to 12_000 — upstream's
    ``0.15 × reflectorInputMaxTokens (80_000)``.
    """
    user_text = _format_user_text(
        observations, new_reflections, existing_reflections, existing_observations, existing_summary_max_tokens
    )
    return ModelCallRequest(
        model_id=model_id,
        messages=(
            {"role": "system", "content": REFLECTOR_SYSTEM},
            {"role": "user", "content": user_text},
        ),
        max_tokens=max_tokens,
        context_window=context_window,
        task="blackhole_reflector",
    )


# ── Parsing (port of the tool execute + validation rules) ────────────────────


def _normalize_reflection_content(content: object) -> str | None:
    """Upstream ``normalizeReflectionContent``: trim, then truncate at
    10k chars; ``None`` when the result is not a non-empty single line.
    """
    if not isinstance(content, str):
        return None
    normalized = truncate_record_content(content.strip())
    if not normalized or "\r" in normalized or "\n" in normalized:
        return None
    return normalized


def _normalize_supporting_observation_ids(
    supporting_observation_ids: object,
    allowed_observation_ids: Sequence[str],
) -> tuple[str, ...] | None:
    """Upstream ``normalizeSupportingObservationIds``: ``None`` when the
    list is missing, empty, or contains ANY id not in
    ``allowed_observation_ids`` (even when the others are valid);
    otherwise the deduped ids sorted by allowed (observation) order.
    """
    if not isinstance(supporting_observation_ids, Sequence) or isinstance(supporting_observation_ids, (str, bytes)):
        return None
    if not supporting_observation_ids:
        return None
    allowed_order: dict[str, int] = {}
    for i, oid in enumerate(allowed_observation_ids):
        allowed_order.setdefault(oid, i)
    seen: set[str] = set()
    for raw in supporting_observation_ids:
        if not isinstance(raw, str) or raw not in allowed_order:
            return None
        seen.add(raw)
    return tuple(sorted(seen, key=allowed_order.__getitem__))


def _validate_proposal(
    proposal: object,
    allowed_observation_ids: Sequence[str],
) -> tuple[str, tuple[str, ...]] | None:
    """One proposal through the validation rules.

    Returns ``(content, supporting_ids)`` — the content the id derives
    from — or ``None`` when rejected.
    """
    if not isinstance(proposal, Mapping):
        return None
    content = _normalize_reflection_content(proposal.get("content"))
    if content is None:
        return None
    support_ids = _normalize_supporting_observation_ids(
        proposal.get("supportingObservationIds"), allowed_observation_ids
    )
    if support_ids is None:
        return None
    return content, support_ids


def parse_reflector_response(
    value: object,
    allowed_observation_ids: Sequence[str],
    existing_reflection_ids: Sequence[str] = (),
) -> tuple[ReflectionDraft, ...] | None:
    """Validate one model response into reflection drafts.

    - at least one accepted: the tuple;
    - zero accepted, but nothing rejected (an empty array, or only
      duplicates): ``()``;
    - at least one proposal and every proposal rejected (or ``value``
      is not a mapping with a ``reflections`` list): ``None`` — a skip;
      it diverges from upstream on purpose, because single-shot has no
      correction turn.

    ``complete`` is ignored, and there is no cap.
    """
    if not isinstance(value, Mapping):
        return None
    proposals = value.get("reflections")
    if not isinstance(proposals, Sequence) or isinstance(proposals, (str, bytes)):
        return None
    existing: set[str] = set(existing_reflection_ids)
    accepted: set[str] = set()
    drafts: list[ReflectionDraft] = []
    rejected = 0
    for proposal in proposals:
        validated = _validate_proposal(proposal, allowed_observation_ids)
        if validated is None:
            rejected += 1
            continue
        content, support_ids = validated
        draft_id = make_entry_id(content)
        if draft_id in existing or draft_id in accepted:
            # Duplicate content: first wins (a skip, not a rejection).
            continue
        accepted.add(draft_id)
        drafts.append(
            ReflectionDraft(
                id=draft_id,
                content=content,
                supporting_observation_ids=support_ids,
                token_count=estimate_tokens(content),
            )
        )
    if drafts:
        return tuple(drafts)
    if rejected == 0:
        return ()
    return None


# ── run_reflector (Part A return contract) ───────────────────────────────────


async def run_reflector(
    model_id: str,
    observations: Sequence[ObservationDraft],
    new_reflections: Sequence[ReflectionDraft],
    adapters: Sequence[ChatAdapter],
    context_window: int,
    existing_reflections: Sequence[ReflectionDraft] = (),
    existing_observations: Sequence[ObservationDraft] = (),
    max_tokens: int = 4096,
) -> tuple[ReflectionDraft, ...] | ModelCallResult | None:
    """Run the reflector over the active observation set; the Part A
    return contract.

    - the tuple of drafts on success (empty when nothing new is
      stable enough);
    - the ``ModelCallResult`` with ``ok=False`` on provider failure
      (the runtime cools that model candidate);
    - ``None`` for a skip: over budget, malformed JSON, or a response
      that fails validation. ``None`` with zero model calls when there
      are no observations at all. A skip is never cooled.

    Never raises, except ``asyncio.CancelledError``, which propagates.
    """
    if not observations:
        return None
    allowed_observation_ids = tuple(observation.id for observation in observations)
    existing_reflection_ids = tuple(reflection.id for reflection in [*new_reflections, *existing_reflections])
    request = build_reflector_request(
        model_id,
        observations,
        new_reflections,
        context_window,
        existing_reflections=existing_reflections,
        existing_observations=existing_observations,
        max_tokens=max_tokens,
    )
    call = await call_model(request, adapters)
    if call is None or not call.ok:
        return call
    return parse_reflector_response(call.data, allowed_observation_ids, existing_reflection_ids)
