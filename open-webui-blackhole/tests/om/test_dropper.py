"""Tests for the Dropper agent (Task 8).

Pins:
- The ported system prompt: no tool-mechanics wording (no tool name,
  no "call the tool", no "receipt", no "call again"), the JSON
  contract present, the hard-cap sentences surviving verbatim, and a
  pinned sha256 so any later edit is deliberate.
- The helper move: the existing-summaries now live in ``common.py``
  with the same capping behavior (every Observer and Reflector test,
  including both pinned hashes, passes unmodified — see the full
  suite).
- The selection math: fullness (zero / non-finite inputs), urgency at
  the 0.3 / 0.6 boundaries, and ``max_drop_count_for_pool`` (all
  critical, below skip, exactly at skip, at/over 100%, and the
  degenerate skip=1.0 branch).
- ``select_drop_candidates``: strong coverage before none, low before
  critical, older before newer, placeholder timestamps last, ties by
  proposal order, the hard cap slice, unknown ids filtered, and
  ``max_drops`` 0.
- ``normalize_drop_ids``: unknown, duplicate and non-string ids
  removed, proposal order kept.
- The user text: EXISTING block only when non-empty, coverage tiers on
  the evaluation lines, thousands separators in the pressure numbers,
  and the plural ``s`` dropped for exactly 1.
- ``parse_dropper_response``: malformed input ``None``, ids missing or
  not a list ``None``, empty ids ``()``, and the result never exceeds
  ``max_drops`` nor the caller's observation set.
- ``run_dropper`` with fake adapters: success, provider failure
  (``ok=False``), malformed JSON (``None``), an empty pool (``()`` with
  zero calls), and below-skip fullness (``()`` with zero calls).

Async tests are plain sync functions calling ``asyncio.run`` — no
pytest-asyncio dependency.
"""

from __future__ import annotations

import asyncio
import hashlib
import json

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import make_entry_id
from open_webui_blackhole.om import ModelCallResult
from open_webui_blackhole.om.agents.common import (
    existing_observations_summary,
    existing_reflections_summary,
)
from open_webui_blackhole.om.agents.dropper import (
    DROPPER_SYSTEM,
    DROP_LOW_URGENCY_FULLNESS,
    DROP_MAX_FULLNESS,
    DROP_MAX_RATIO,
    DROP_MEDIUM_URGENCY_FULLNESS,
    DROP_MIN_RATIO,
    DROP_SKIP_FULLNESS,
    build_dropper_request,
    drop_urgency_for_fullness,
    max_drop_count_for_pool,
    normalize_drop_ids,
    observation_pool_fullness,
    parse_dropper_response,
    run_dropper,
    select_drop_candidates,
)
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft


def _obs(
    content: str,
    relevance: str = "low",
    timestamp: str = "2026-10-19 08:00",
    token_count: int | None = None,
) -> ObservationDraft:
    return ObservationDraft(
        id=make_entry_id(content),
        content=content,
        relevance=relevance,
        source_entry_ids=("src-1",),
        timestamp=timestamp,
        token_count=token_count if token_count is not None else estimate_tokens(content),
    )


def _ref(content: str, *support: str) -> ReflectionDraft:
    return ReflectionDraft(
        id=make_entry_id(content),
        content=content,
        supporting_observation_ids=support,
        token_count=estimate_tokens(content),
    )


class _FakeAdapter:
    """Records calls; returns a result or raises an exception."""

    def __init__(self, result: str | None = None, exc: BaseException | None = None) -> None:
        self.calls: list[tuple[str, object, int, str]] = []
        self._result = result
        self._exc = exc

    async def complete(self, model_id: str, messages: object, max_tokens: int, task: str) -> str:
        self.calls.append((model_id, messages, max_tokens, task))
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


# ── Prompt port ──────────────────────────────────────────────────────────────


def test_dropper_system_prompt_drops_tool_mechanics():
    assert "drop_observations" not in DROPPER_SYSTEM
    assert "call the tool" not in DROPPER_SYSTEM
    assert "receipt" not in DROPPER_SYSTEM
    assert "call again" not in DROPPER_SYSTEM


def test_dropper_system_prompt_keeps_guidance_and_contract():
    # Guidance survives verbatim, including the hard-cap sentences.
    assert "What to drop, in priority order:" in DROPPER_SYSTEM
    assert "Age-gradient rule." in DROPPER_SYSTEM
    assert "Reflection coverage guidance." in DROPPER_SYSTEM
    assert "Relevance guidance." in DROPPER_SYSTEM
    assert "Preservation floor." in DROPPER_SYSTEM
    assert "The maximum is a hard upper bound" in DROPPER_SYSTEM
    assert "It is not a target. Do not try to fill it." in DROPPER_SYSTEM
    assert "Do not force drops you do not believe in." in DROPPER_SYSTEM
    # The JSON contract replaces the tool instructions.
    assert '"ids"' in DROPPER_SYSTEM
    assert '"reason"' in DROPPER_SYSTEM
    assert "Respond with the JSON object only" in DROPPER_SYSTEM


def test_dropper_system_prompt_hash_is_pinned():
    assert hashlib.sha256(DROPPER_SYSTEM.encode()).hexdigest() == "823258beea931b59de83fbfe6fff4797c7ed99015482797ae9648f8008f9fe8b"


# ── Helper move (reflector.py -> common.py) ──────────────────────────────────


def test_summary_helpers_moved_to_common():
    # Same capping behavior as the Reflector tests pin: each line is
    # ~18-19 estimated tokens (ceil(len/4)); a cap of 40 admits exactly
    # two lines, never the third.
    observations = tuple(_obs(f"observation number {i} padding padding") for i in range(20))
    summary = existing_observations_summary(observations, 40)
    lines = summary.split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(f"[{observations[0].id}]")
    reflections = tuple(_ref(f"reflection number {i} padding padding padding padding") for i in range(20))
    summary = existing_reflections_summary(reflections, 40)
    lines = summary.split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(f"[{reflections[0].id}]")


# ── Selection math (port of selection.ts) ────────────────────────────────────


def test_selection_constants_match_upstream():
    assert DROP_SKIP_FULLNESS == 0.1
    assert DROP_LOW_URGENCY_FULLNESS == 0.3
    assert DROP_MEDIUM_URGENCY_FULLNESS == 0.6
    assert DROP_MAX_FULLNESS == 1.0
    assert DROP_MIN_RATIO == 0.1
    assert DROP_MAX_RATIO == 0.5


def test_observation_pool_fullness_zero_and_non_finite():
    assert observation_pool_fullness(0, 100) == 0
    assert observation_pool_fullness(100, 0) == 0
    assert observation_pool_fullness(-5, 100) == 0
    assert observation_pool_fullness(100, -5) == 0
    assert observation_pool_fullness(float("nan"), 100) == 0
    assert observation_pool_fullness(100, float("inf")) == 0
    assert observation_pool_fullness(100, 200) == 0.5


def test_drop_urgency_boundaries():
    assert drop_urgency_for_fullness(0.0) == "low"
    assert drop_urgency_for_fullness(0.29) == "low"
    assert drop_urgency_for_fullness(0.3) == "medium"
    assert drop_urgency_for_fullness(0.59) == "medium"
    assert drop_urgency_for_fullness(0.6) == "high"
    assert drop_urgency_for_fullness(2.0) == "high"


def test_max_drop_count_all_critical_gives_zero():
    observations = tuple(_obs(f"critical {i}", relevance="critical") for i in range(5))
    assert max_drop_count_for_pool(observations, 1000, 100) == 0


def test_max_drop_count_below_skip_gives_zero():
    observations = tuple(_obs(f"observation {i}") for i in range(10))
    # fullness 0.09 < 0.1
    assert max_drop_count_for_pool(observations, 9, 100) == 0


def test_max_drop_count_exactly_at_skip_gives_minimum_one():
    # fullness exactly 0.1 -> ratio 0.1; floor(10 * 0.1) = 1.
    observations = tuple(_obs(f"observation {i}") for i in range(10))
    assert max_drop_count_for_pool(observations, 10, 100) == 1
    # floor(3 * 0.1) = 0, floored up to the minimum of 1.
    observations = tuple(_obs(f"observation {i}") for i in range(3))
    assert max_drop_count_for_pool(observations, 10, 100) == 1


def test_max_drop_count_at_and_over_fullness_gives_fifty_percent():
    observations = tuple(_obs(f"observation {i}") for i in range(10))
    assert max_drop_count_for_pool(observations, 100, 100) == 5
    assert max_drop_count_for_pool(observations, 200, 100) == 5


def test_max_drop_count_degenerate_branch_at_skip_one():
    # skip at/above the max fullness: the span is zero, so the maximum
    # ratio is granted instead of dividing by zero.
    observations = tuple(_obs(f"observation {i}") for i in range(10))
    assert max_drop_count_for_pool(observations, 100, 100, skip_fullness=1.0) == 5


# ── select_drop_candidates (the deterministic ranker + hard cap) ─────────────


def test_select_drop_candidates_strong_coverage_before_none():
    obs_a = _obs("fact a")
    obs_b = _obs("fact b")
    reflections = (_ref("supports a", obs_a.id), _ref("also supports a", obs_a.id))
    result = select_drop_candidates((obs_b.id, obs_a.id), (obs_a, obs_b), 1, reflections)
    assert result == (obs_a.id,)


def test_select_drop_candidates_low_before_critical_in_same_tier():
    obs_low = _obs("low fact")
    obs_critical = _obs("critical fact", relevance="critical")
    result = select_drop_candidates((obs_critical.id, obs_low.id), (obs_low, obs_critical), 2)
    assert result == (obs_low.id, obs_critical.id)


def test_select_drop_candidates_older_before_newer():
    older = _obs("older fact", timestamp="2026-01-01 08:00")
    newer = _obs("newer fact", timestamp="2026-10-19 08:00")
    result = select_drop_candidates((newer.id, older.id), (older, newer), 2)
    assert result == (older.id, newer.id)


def test_select_drop_candidates_placeholder_timestamp_last():
    known = _obs("known date fact", timestamp="2026-01-01 08:00")
    placeholder = _obs("placeholder fact", timestamp="????-??-?? ??:??")
    result = select_drop_candidates((placeholder.id, known.id), (known, placeholder), 2)
    assert result == (known.id, placeholder.id)


def test_select_drop_candidates_ties_broken_by_proposal_order():
    obs_a = _obs("fact a")
    obs_b = _obs("fact b")
    obs_c = _obs("fact c")
    result = select_drop_candidates((obs_c.id, obs_a.id, obs_b.id), (obs_a, obs_b, obs_c), 3)
    assert result == (obs_c.id, obs_a.id, obs_b.id)


def test_select_drop_candidates_full_ranking():
    # Strong coverage + low ranks first; a low none-critical beats a
    # fresh critical in the same (none) coverage tier.
    critical_fresh = _obs("critical fresh fact", relevance="critical")
    low_none = _obs("low fact none")
    low_strong = _obs("low fact strong")
    reflections = (_ref("support one", low_strong.id), _ref("support two", low_strong.id))
    observations = (critical_fresh, low_none, low_strong)
    result = select_drop_candidates((critical_fresh.id, low_none.id, low_strong.id), observations, 3, reflections)
    assert result == (low_strong.id, low_none.id, critical_fresh.id)


def test_select_drop_candidates_cap_is_hard_slice():
    observations = tuple(_obs(f"fact {i}") for i in range(5))
    ids = tuple(observation.id for observation in observations)
    result = select_drop_candidates(ids, observations, 2)
    assert result == (observations[0].id, observations[1].id)
    assert len(result) == 2


def test_select_drop_candidates_filters_unknown_ids():
    obs = _obs("fact a")
    result = select_drop_candidates((obs.id, "nope"), (obs,), 5)
    assert result == (obs.id,)


def test_select_drop_candidates_zero_max_gives_empty():
    obs = _obs("fact a")
    assert select_drop_candidates((obs.id,), (obs,), 0) == ()
    assert select_drop_candidates((), (obs,), 5) == ()


# ── normalize_drop_ids (port of normalizeDropObservationIds) ─────────────────


def test_normalize_drop_ids_filters_and_dedupes():
    obs_a = _obs("fact a")
    obs_b = _obs("fact b")
    ids = [obs_b.id, "nope", obs_a.id, obs_b.id, 123, None]
    result = normalize_drop_ids(ids, (obs_a, obs_b))
    # Unknown, duplicate and non-string ids removed; proposal order kept.
    assert result == (obs_b.id, obs_a.id)


def test_normalize_drop_ids_empty_when_nothing_survives():
    obs = _obs("fact a")
    assert normalize_drop_ids(("nope",), (obs,)) == ()
    assert normalize_drop_ids((), (obs,)) == ()


# ── User text / request ──────────────────────────────────────────────────────


def test_user_text_shape_and_coverage_tiers():
    obs_a = _obs("observation a")
    obs_b = _obs("observation b")
    ref = _ref("existing fact", obs_a.id)
    request = build_dropper_request("provider/model", (obs_a, obs_b), (ref,), 1, 100_000, budget_tokens=100)
    assert request.task == "blackhole_dropper"
    assert request.model_id == "provider/model"
    assert request.context_window == 100_000
    assert request.max_tokens == 2048
    assert request.messages[0] == {"role": "system", "content": DROPPER_SYSTEM}
    user = request.messages[1]["content"]
    # No EXISTING block when the existing list is empty.
    assert "EXISTING ACTIVE OBSERVATIONS" not in user
    assert user.startswith("CURRENT REFLECTIONS:\n")
    assert f"[{ref.id}] existing fact\n\nNEW OBSERVATIONS TO EVALUATE FOR DROPPING:\n" in user
    # obs_a is supported by one reflection -> partial; obs_b -> none.
    assert f"[{obs_a.id}] 2026-10-19 08:00 [low] [coverage: partial] observation a" in user
    assert f"[{obs_b.id}] 2026-10-19 08:00 [low] [coverage: none] observation b" in user
    # The pressure paragraph, verbatim.
    assert "Observation pool pressure: ~8 tokens; target budget: ~100 tokens; fullness: ~8%." in user
    assert "Drop urgency: low." in user
    assert (
        "Pool-wide maximum drops: 1 observation (advisory for this batch — "
        "the run may evaluate the pool in several batches and re-applies the cap globally over the merged proposals)."
        in user
    )
    assert "This maximum is a hard upper bound, not a target." in user
    assert "Respond with a single JSON object:" in user
    assert '"ids"' in user and '"reason"' in user


def test_user_text_empty_lists_render_none_yet():
    request = build_dropper_request("provider/model", (), (), 1, 100_000, budget_tokens=100)
    user = request.messages[1]["content"]
    assert (
        "CURRENT REFLECTIONS:\n(none yet)\n\nNEW OBSERVATIONS TO EVALUATE FOR DROPPING:\n(none yet)\n\n" in user
    )


def test_user_text_existing_block_appears_only_when_non_empty():
    existing_obs = _obs("old observation")
    request = build_dropper_request(
        "provider/model",
        (_obs("observation a"),),
        (),
        1,
        100_000,
        existing_observations=(existing_obs,),
        budget_tokens=100,
    )
    user = request.messages[1]["content"]
    assert user.startswith(
        "EXISTING ACTIVE OBSERVATIONS (for context only — these are NOT candidates for dropping):\n"
        f"[{existing_obs.id}] 2026-10-19 08:00 [low] old observation\n\n"
        "CURRENT REFLECTIONS:\n"
    )


def test_user_text_pressure_numbers_use_thousands_separators():
    # 10.5x the budget -> fullness 10.5 -> ~1,050%; the token and
    # budget figures carry thousands separators too.
    observation = ObservationDraft(
        id="a" * 12,
        content="x",
        relevance="low",
        source_entry_ids=(),
        timestamp="2026-10-19 08:00",
        token_count=10_500,
    )
    request = build_dropper_request("provider/model", (observation,), (), 1, 100_000, budget_tokens=1_000)
    user = request.messages[1]["content"]
    assert "Observation pool pressure: ~10,500 tokens; target budget: ~1,000 tokens; fullness: ~1,050%." in user
    assert "Drop urgency: high." in user


def test_user_text_plural_dropped_for_single_max():
    observation = _obs("observation a", token_count=100)
    request_one = build_dropper_request("provider/model", (observation,), (), 1, 100_000, budget_tokens=100)
    assert "Pool-wide maximum drops: 1 observation (advisory" in request_one.messages[1]["content"]
    request_two = build_dropper_request("provider/model", (observation,), (), 2, 100_000, budget_tokens=100)
    assert "Pool-wide maximum drops: 2 observations (advisory" in request_two.messages[1]["content"]


# ── parse_dropper_response ───────────────────────────────────────────────────


def test_parse_requires_mapping_with_ids_list():
    obs = _obs("fact a")
    assert parse_dropper_response("nope", (obs,), (), 1) is None
    assert parse_dropper_response({}, (obs,), (), 1) is None
    assert parse_dropper_response({"ids": "a"}, (obs,), (), 1) is None
    assert parse_dropper_response({"ids": None}, (obs,), (), 1) is None
    assert parse_dropper_response(None, (obs,), (), 1) is None


def test_parse_empty_ids_gives_empty_tuple():
    obs = _obs("fact a")
    assert parse_dropper_response({"ids": []}, (obs,), (), 5) == ()


def test_parse_filters_unknown_and_duplicate_ids():
    obs_a = _obs("fact a")
    obs_b = _obs("fact b")
    value = {"ids": [obs_b.id, "nope", obs_a.id, obs_b.id]}
    result = parse_dropper_response(value, (obs_a, obs_b), (), 5)
    assert result == (obs_b.id, obs_a.id)


def test_parse_selected_never_exceed_max_nor_observation_set():
    observations = tuple(_obs(f"fact {i}") for i in range(10))
    ids = [o.id for o in observations] + ["nope"] + [observations[0].id]
    result = parse_dropper_response({"ids": ids}, observations, (), 3)
    assert result is not None
    assert len(result) == 3
    assert set(result) <= {o.id for o in observations}


def test_parse_ignores_reason():
    obs = _obs("fact a", token_count=100)
    value = {"ids": [obs.id], "reason": "redundant with a reflection"}
    result = parse_dropper_response(value, (obs,), (), 5)
    assert result == (obs.id,)


# ── run_dropper (Part A return contract) ─────────────────────────────────────


def test_run_dropper_success_caps_at_max_drops():
    obs_a = _obs("fact a", token_count=100)
    obs_b = _obs("fact b", token_count=100)
    # fullness 200/100 = 2.0 -> max_drops = max(1, floor(2 * 0.5)) = 1:
    # the cap is a hard slice, not a target.
    payload = {"ids": [obs_b.id, obs_a.id]}
    adapter = _FakeAdapter(result=json.dumps(payload))
    result = asyncio.run(
        run_dropper("provider/model", (obs_a, obs_b), (), (adapter,), 100_000, budget_tokens=100)
    )
    assert result == (obs_b.id,)
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0] == "provider/model"
    assert adapter.calls[0][3] == "blackhole_dropper"


def test_run_dropper_empty_ids_gives_empty_tuple():
    obs = _obs("fact a", token_count=100)
    adapter = _FakeAdapter(result='{"ids": []}')
    result = asyncio.run(run_dropper("provider/model", (obs,), (), (adapter,), 100_000, budget_tokens=100))
    assert result == ()
    assert len(adapter.calls) == 1


def test_run_dropper_provider_failure_returns_model_call_result():
    adapter = _FakeAdapter(exc=Exception("429 Too Many Requests"))
    result = asyncio.run(
        run_dropper("provider/model", (_obs("fact a", token_count=100),), (), (adapter,), 100_000, budget_tokens=100)
    )
    assert isinstance(result, ModelCallResult)
    assert result.ok is False
    assert result.cooldown_worthy is True


def test_run_dropper_malformed_json_returns_none():
    adapter = _FakeAdapter(result="not json at all")
    result = asyncio.run(
        run_dropper("provider/model", (_obs("fact a", token_count=100),), (), (adapter,), 100_000, budget_tokens=100)
    )
    assert result is None


def test_run_dropper_empty_pool_makes_no_model_calls():
    adapter = _FakeAdapter(result="{}")
    result = asyncio.run(run_dropper("provider/model", (), (), (adapter,), 100_000))
    assert result == ()
    assert adapter.calls == []


def test_run_dropper_below_skip_fullness_makes_no_model_calls():
    # fullness 5/100 = 0.05 < 0.1: evaluated, nothing to drop — not a
    # skip, so the result is (), not None, and no model call is spent.
    obs = _obs("fact a", token_count=5)
    adapter = _FakeAdapter(result="{}")
    result = asyncio.run(run_dropper("provider/model", (obs,), (), (adapter,), 100_000, budget_tokens=100))
    assert result == ()
    assert adapter.calls == []
