"""Tests for the Reflector agent (Task 7).

Pins:
- The ported system prompt: no tool-mechanics wording (no tool name,
  no "call the tool", no "receipt", no "call again"), the JSON
  contract present, and a pinned sha256 so any later edit is
  deliberate.
- The shared coverage helpers: tiers for 0/1/2+ supports, one count
  per reflection even when it repeats an id, the drop rank, and the
  coverage line format.
- The user text: EXISTING blocks only when non-empty, summaries
  capped by tokens but always keeping the first line,
  NEW OBSERVATIONS lines carrying the right coverage tiers, and
  "(none yet)" for empty lists.
- ``parse_reflector_response``: content validation (trim, single
  line, 10k truncation with id derived from the truncated text),
  strict support-id validation (missing, empty, or any unknown id
  rejects the proposal), dedup + allowed-order sorting, content-
  derived ids (first wins, existing reflections skipped), and the
  empty/duplicate/rejected matrix.
- ``run_reflector`` with fake adapters: success, provider failure
  (``ok=False``), malformed JSON (``None``), and zero model calls
  when there are no observations.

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
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import (
    REFLECTOR_SYSTEM,
    ReflectionDraft,
    build_reflector_request,
    parse_reflector_response,
    run_reflector,
)


def _obs(content: str, *source_ids: str) -> ObservationDraft:
    return ObservationDraft(
        id=make_entry_id(content),
        content=content,
        relevance="high",
        source_entry_ids=source_ids,
        timestamp="2026-10-19 08:00",
        token_count=estimate_tokens(content),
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


def test_reflector_system_prompt_drops_tool_mechanics():
    assert "record_reflections" not in REFLECTOR_SYSTEM
    assert "call the tool" not in REFLECTOR_SYSTEM
    assert "receipt" not in REFLECTOR_SYSTEM
    assert "call again" not in REFLECTOR_SYSTEM
    assert "complete=false" not in REFLECTOR_SYSTEM


def test_reflector_system_prompt_keeps_guidance_and_contract():
    # Guidance sentences survive verbatim.
    assert "Decision procedure:" in REFLECTOR_SYSTEM
    assert "Abstraction gate:" in REFLECTOR_SYSTEM
    assert "Support ids and coverage stewardship:" in REFLECTOR_SYSTEM
    assert "Never invent observation ids." in REFLECTOR_SYSTEM
    assert 'no "key: value" fields, no JSON' in REFLECTOR_SYSTEM
    # The JSON contract replaces the tool instructions.
    assert '"reflections"' in REFLECTOR_SYSTEM
    assert '"supportingObservationIds"' in REFLECTOR_SYSTEM
    assert '"complete": true' in REFLECTOR_SYSTEM
    assert "Respond with the JSON object only" in REFLECTOR_SYSTEM


def test_reflector_system_prompt_hash_is_pinned():
    assert hashlib.sha256(REFLECTOR_SYSTEM.encode()).hexdigest() == "ee50e16946c4127b344fee10e305d024d2ce0f364289d25cfea6ebafee4910c8"


# ── Shared helpers (common.py / coverage.py) ─────────────────────────────────


def test_common_helpers_moved_to_common_module():
    assert join_or_empty(()) == "(none yet)"
    assert join_or_empty(("a", "b")) == "a\nb"
    assert truncate_record_content("abc") == "abc"
    assert truncate_record_content("a" * 10_002) == "a" * 10_000 + " … [truncated 2 chars]"


def test_summary_line_renderers():
    obs = _obs("observation a")
    assert observation_summary_line(obs) == f"[{obs.id}] 2026-10-19 08:00 [high] observation a"
    ref = _ref("a fact")
    assert reflection_summary_line(ref) == f"[{ref.id}] a fact"


def test_coverage_tier_for_count():
    assert reflection_coverage_tier_for_count(0) == "none"
    assert reflection_coverage_tier_for_count(1) == "partial"
    assert reflection_coverage_tier_for_count(2) == "strong"
    assert reflection_coverage_tier_for_count(5) == "strong"
    assert REFLECTION_COVERAGE_TIERS == ("none", "partial", "strong")
    assert REFLECTION_COVERAGE_DROP_RANK == {"strong": 0, "partial": 1, "none": 2}


def test_support_counts_once_per_reflection_even_with_repeated_ids():
    counts = reflection_support_counts((_ref("fact", "a", "b", "a"),))
    assert counts == {"a": 1, "b": 1}
    counts = reflection_support_counts((_ref("fact", "a"), _ref("other", "a", "b")))
    assert counts == {"a": 2, "b": 1}
    assert reflection_support_counts(()) == {}


def test_coverage_map_and_line_format():
    obs_a = _obs("observation a")
    obs_b = _obs("observation b")
    obs_c = _obs("observation c")
    reflections = (_ref("fact", obs_a.id, obs_b.id), _ref("fact two", obs_a.id))
    tiers = reflection_coverage_map((obs_a, obs_b, obs_c), reflections)
    assert tiers[obs_a.id] == "strong"
    assert tiers[obs_b.id] == "partial"
    assert tiers[obs_c.id] == "none"
    assert coverage_tier_for_observation(obs_c, tiers) == "none"
    line = observation_to_coverage_line(obs_a, "strong")
    assert line == f"[{obs_a.id}] 2026-10-19 08:00 [high] [coverage: strong] observation a"


# ── User text / request ──────────────────────────────────────────────────────


def test_user_text_shape_and_coverage_tiers():
    obs_a = _obs("observation a")
    obs_b = _obs("observation b")
    new_ref = _ref("existing fact", obs_a.id)
    request = build_reflector_request("provider/model", (obs_a, obs_b), (new_ref,), 100_000)
    assert request.task == "blackhole_reflector"
    assert request.model_id == "provider/model"
    assert request.context_window == 100_000
    assert request.max_tokens == 4096
    assert request.messages[0] == {"role": "system", "content": REFLECTOR_SYSTEM}
    user = request.messages[1]["content"]
    # No EXISTING blocks when the existing lists are empty.
    assert "EXISTING REFLECTIONS" not in user
    assert "EXISTING OBSERVATIONS" not in user
    assert user.startswith("NEW REFLECTIONS TO PROCESS:\n")
    assert f"[{new_ref.id}] existing fact\n\nNEW OBSERVATIONS TO PROCESS:\n" in user
    # obs_a is supported by the new reflection -> partial; obs_b -> none.
    assert f"[{obs_a.id}] 2026-10-19 08:00 [high] [coverage: partial] observation a" in user
    assert f"[{obs_b.id}] 2026-10-19 08:00 [high] [coverage: none] observation b" in user
    assert "Respond with a single JSON object:" in user
    assert '"reflections"' in user and '"complete": true' in user


def test_user_text_empty_lists_render_none_yet():
    request = build_reflector_request("provider/model", (), (), 100_000)
    user = request.messages[1]["content"]
    assert (
        "NEW REFLECTIONS TO PROCESS:\n(none yet)\n\nNEW OBSERVATIONS TO PROCESS:\n(none yet)\n\n" in user
    )


def test_user_text_existing_blocks_appear_only_when_non_empty():
    existing_ref = _ref("old fact")
    existing_obs = _obs("old observation")
    request = build_reflector_request(
        "provider/model",
        (_obs("observation a"),),
        (),
        100_000,
        existing_reflections=(existing_ref,),
        existing_observations=(existing_obs,),
    )
    user = request.messages[1]["content"]
    assert user.startswith(
        "EXISTING REFLECTIONS (for context only — do NOT re-process these):\n"
        f"[{existing_ref.id}] old fact\n\n"
    )
    assert (
        "EXISTING OBSERVATIONS (for context only — do NOT re-process these):\n"
        f"[{existing_obs.id}] 2026-10-19 08:00 [high] old observation\n\n"
    ) in user


def _existing_obs_block(user: str) -> str:
    return user.split("EXISTING OBSERVATIONS (for context only — do NOT re-process these):\n", 1)[1].split(
        "\n\n", 1
    )[0]


def test_existing_observations_summary_capped_but_keeps_first_line():
    # Each line is ~18 estimated tokens (ceil(len/4)); the cap of 40
    # admits exactly two lines, never the third.
    observations = tuple(_obs(f"observation number {i} padding padding") for i in range(20))
    request = build_reflector_request(
        "provider/model",
        (),
        (),
        100_000,
        existing_observations=observations,
        existing_summary_max_tokens=40,
    )
    block = _existing_obs_block(request.messages[1]["content"])
    lines = block.split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(f"[{observations[0].id}]")
    # A cap smaller than the first line still includes the first line.
    request_big = build_reflector_request(
        "provider/model",
        (),
        (),
        100_000,
        existing_observations=observations,
        existing_summary_max_tokens=10,
    )
    assert _existing_obs_block(request_big.messages[1]["content"]).split("\n")[0].startswith(
        f"[{observations[0].id}]"
    )


def test_existing_reflections_summary_capped_but_keeps_first_line():
    reflections = tuple(_ref(f"reflection number {i} padding padding padding padding") for i in range(20))
    request = build_reflector_request(
        "provider/model",
        (),
        (),
        100_000,
        existing_reflections=reflections,
        existing_summary_max_tokens=40,
    )
    block = request.messages[1]["content"].split(
        "EXISTING REFLECTIONS (for context only — do NOT re-process these):\n", 1
    )[1].split("\n\n", 1)[0]
    lines = block.split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(f"[{reflections[0].id}]")


def test_existing_reflections_count_toward_new_observations_coverage():
    obs_a = _obs("observation a")
    existing_ref = _ref("old fact", obs_a.id)
    new_ref = _ref("new fact", obs_a.id)
    request = build_reflector_request(
        "provider/model",
        (obs_a,),
        (new_ref,),
        100_000,
        existing_reflections=(existing_ref,),
    )
    user = request.messages[1]["content"]
    # Two reflections support obs_a -> strong.
    assert f"[{obs_a.id}] 2026-10-19 08:00 [high] [coverage: strong] observation a" in user


# ── parse_reflector_response ─────────────────────────────────────────────────


def test_parse_accepts_valid_proposal():
    value = {
        "reflections": [{"content": "user prefers short answers", "supportingObservationIds": ["a"]}],
        "complete": True,
    }
    result = parse_reflector_response(value, ("a", "b"))
    assert result is not None
    assert len(result) == 1
    assert result[0].id == make_entry_id("user prefers short answers")
    assert result[0].content == "user prefers short answers"
    assert result[0].supporting_observation_ids == ("a",)
    assert result[0].token_count == estimate_tokens("user prefers short answers")


def test_parse_requires_mapping_with_reflections_list():
    assert parse_reflector_response("nope", ("a",)) is None
    assert parse_reflector_response({"reflections": "x"}, ("a",)) is None
    assert parse_reflector_response({}, ("a",)) is None
    assert parse_reflector_response({"reflections": None}, ("a",)) is None


def test_parse_rejects_empty_support_ids():
    value = {"reflections": [{"content": "fact", "supportingObservationIds": []}]}
    assert parse_reflector_response(value, ("a",)) is None


def test_parse_rejects_missing_support_ids():
    value = {"reflections": [{"content": "fact"}]}
    assert parse_reflector_response(value, ("a",)) is None


def test_parse_unknown_id_rejects_that_proposal_only():
    value = {
        "reflections": [
            {"content": "fact", "supportingObservationIds": ["a", "nope"]},
            {"content": "other fact", "supportingObservationIds": ["b"]},
        ]
    }
    result = parse_reflector_response(value, ("a", "b"))
    assert result is not None
    assert len(result) == 1
    assert result[0].content == "other fact"


def test_parse_all_rejected_gives_none():
    value = {
        "reflections": [
            {"content": "fact", "supportingObservationIds": ["nope"]},
            {"content": "multi\nline", "supportingObservationIds": ["a"]},
        ]
    }
    assert parse_reflector_response(value, ("a",)) is None


def test_parse_dedupes_and_sorts_by_observation_order():
    value = {"reflections": [{"content": "fact", "supportingObservationIds": ["c", "a", "b", "a"]}]}
    result = parse_reflector_response(value, ("a", "b", "c"))
    assert result is not None
    assert result[0].supporting_observation_ids == ("a", "b", "c")


def test_parse_rejects_multiline_content():
    for content in ("a\nb", "a\rb"):
        value = {"reflections": [{"content": content, "supportingObservationIds": ["a"]}]}
        assert parse_reflector_response(value, ("a",)) is None


def test_parse_trims_content():
    value = {"reflections": [{"content": "  padded fact  ", "supportingObservationIds": ["a"]}]}
    result = parse_reflector_response(value, ("a",))
    assert result is not None
    assert result[0].content == "padded fact"
    assert result[0].id == make_entry_id("padded fact")


def test_parse_truncates_and_derives_id_from_truncated_content():
    long_content = "a" * 10_005
    value = {"reflections": [{"content": long_content, "supportingObservationIds": ["a"]}]}
    result = parse_reflector_response(value, ("a",))
    truncated = "a" * 10_000 + " … [truncated 5 chars]"
    assert result is not None
    assert result[0].content == truncated
    assert result[0].id == make_entry_id(truncated)
    assert result[0].token_count == estimate_tokens(truncated)


def test_parse_duplicate_within_response_first_wins():
    value = {
        "reflections": [
            {"content": "same fact", "supportingObservationIds": ["a"]},
            {"content": "  same fact ", "supportingObservationIds": ["b"]},
        ]
    }
    result = parse_reflector_response(value, ("a", "b"))
    assert result is not None
    assert len(result) == 1
    assert result[0].supporting_observation_ids == ("a",)


def test_parse_duplicate_of_existing_reflection_is_skipped():
    existing = _ref("existing fact")
    value = {"reflections": [{"content": "existing fact", "supportingObservationIds": ["a"]}]}
    assert parse_reflector_response(value, ("a",), (existing.id,)) == ()


def test_parse_all_duplicates_gives_empty_tuple():
    existing = _ref("existing fact")
    value = {
        "reflections": [
            {"content": "existing fact", "supportingObservationIds": ["a"]},
            {"content": "existing fact", "supportingObservationIds": ["b"]},
        ]
    }
    assert parse_reflector_response(value, ("a", "b"), (existing.id,)) == ()


def test_parse_empty_array_gives_empty_tuple():
    assert parse_reflector_response({"reflections": []}, ("a",)) == ()
    # complete is ignored entirely: an empty array is always an empty run.
    assert parse_reflector_response({"reflections": [], "complete": False}, ("a",)) == ()


# ── run_reflector (Part A return contract) ───────────────────────────────────


def test_run_reflector_success():
    obs = _obs("observation a")
    payload = {
        "reflections": [{"content": "user prefers short answers", "supportingObservationIds": [obs.id]}],
        "complete": True,
    }
    adapter = _FakeAdapter(result=json.dumps(payload))
    result = asyncio.run(run_reflector("provider/model", (obs,), (), (adapter,), 100_000))
    assert isinstance(result, tuple)
    assert len(result) == 1
    assert isinstance(result[0], ReflectionDraft)
    assert result[0].id == make_entry_id("user prefers short answers")
    assert result[0].supporting_observation_ids == (obs.id,)
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0] == "provider/model"
    assert adapter.calls[0][3] == "blackhole_reflector"


def test_run_reflector_provider_failure_returns_model_call_result():
    adapter = _FakeAdapter(exc=Exception("429 Too Many Requests"))
    result = asyncio.run(run_reflector("provider/model", (_obs("observation a"),), (), (adapter,), 100_000))
    assert isinstance(result, ModelCallResult)
    assert result.ok is False
    assert result.cooldown_worthy is True


def test_run_reflector_malformed_json_returns_none():
    adapter = _FakeAdapter(result="not json at all")
    result = asyncio.run(run_reflector("provider/model", (_obs("observation a"),), (), (adapter,), 100_000))
    assert result is None


def test_run_reflector_validation_failure_returns_none():
    adapter = _FakeAdapter(
        result=json.dumps({"reflections": [{"content": "fact", "supportingObservationIds": ["nope"]}]}),
    )
    result = asyncio.run(run_reflector("provider/model", (_obs("observation a"),), (), (adapter,), 100_000))
    assert result is None


def test_run_reflector_no_observations_makes_no_model_calls():
    adapter = _FakeAdapter(result="{}")
    result = asyncio.run(run_reflector("provider/model", (), (), (adapter,), 100_000))
    assert result is None
    assert adapter.calls == []
