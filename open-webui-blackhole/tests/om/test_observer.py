"""Tests for the Observer agent (Task 6).

Pins:
- The ported system prompt: no tool-mechanics wording (no tool name,
  no "receipt", no "call again"), the JSON contract present, and a
  pinned sha256 so any later edit is deliberate.
- ``serialize_chunk`` on Open WebUI-shaped chunks: a user message, an
  assistant message with ``content: ""`` and a top-level ``tool_calls``
  call, its paired ``role: "tool"`` result (rendered with the tool's
  name), an empty assistant that is skipped, thinking/redaction, and
  the placeholder time for a missing timestamp.
- ``parse_observer_response``: content validation (trim, single line,
  10k truncation), the relevance whitelist, source-id normalization
  (unknown ids dropped, duplicates first-wins, chunk order), the 40
  cap, deterministic 12-hex ids, latest-timestamp derivation, and the
  empty/complete matrix.
- ``observer_coverage``: complete-and-clean covers to the last id,
  contiguous cited prefix, unanchored → None.
- ``run_observer`` with fake adapters: success, provider failure
  (``ok=False``), malformed JSON (``None``), validation failure
  (``None``), and zero model calls when the chunk has no source ids.

Async tests are plain sync functions calling ``asyncio.run`` — no
pytest-asyncio dependency.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import make_entry_id
from open_webui_blackhole.om import ModelCallResult
from open_webui_blackhole.om.agents.observer import (
    OBSERVER_SYSTEM,
    ChunkEntry,
    ObservationDraft,
    ObserverResult,
    build_observer_request,
    observer_coverage,
    parse_observer_response,
    run_observer,
    serialize_chunk,
)

# The brief's BAD_RESPONSE: every record fails validation (one
# multi-line, one unanchored), so the whole response is rejected.
BAD_RESPONSE = {
    "observations": [
        {"content": "first line\nsecond line", "relevance": "low", "sourceEntryIds": ["m1"]},
        {"content": "unanchored fact", "relevance": "low", "sourceEntryIds": ["nope"]},
    ],
    "complete": True,
}

_TIME_RE = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}"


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


def test_observer_system_prompt_drops_tool_mechanics():
    assert "record_observations" not in OBSERVER_SYSTEM
    assert "receipt" not in OBSERVER_SYSTEM
    assert "call again" not in OBSERVER_SYSTEM
    assert "complete=false" not in OBSERVER_SYSTEM


def test_observer_system_prompt_keeps_guidance_and_contract():
    # Guidance sentences survive verbatim.
    assert "Survival test." in OBSERVER_SYSTEM
    assert "Grounding rules:" in OBSERVER_SYSTEM
    assert 'Do NOT default to "critical" or "high".' in OBSERVER_SYSTEM
    # The JSON contract replaces the tool instructions.
    assert '"observations"' in OBSERVER_SYSTEM
    assert '"complete": true' in OBSERVER_SYSTEM
    assert "low|medium|high|critical" in OBSERVER_SYSTEM
    assert "Respond with the JSON object only" in OBSERVER_SYSTEM


def test_observer_system_prompt_hash_is_pinned():
    assert hashlib.sha256(OBSERVER_SYSTEM.encode()).hexdigest() == "b59a6ebaa5f72ebf58847fde998bdf8842b15ddd7be433231ba90bf62c5cf32c"


def test_observer_user_text_ports_the_upstream_template():
    chunk = serialize_chunk([ChunkEntry("m1", {"role": "user", "content": "hi"}, 1_700_000_000.0)])
    request = build_observer_request("provider/model", chunk, ("obs line",), ("ref line",), 100_000)
    assert request.task == "blackhole_observer"
    assert request.model_id == "provider/model"
    assert request.context_window == 100_000
    assert request.max_tokens == 4096
    assert request.messages[0] == {"role": "system", "content": OBSERVER_SYSTEM}
    user = request.messages[1]["content"]
    assert user.startswith("CURRENT REFLECTIONS:\nref line\n\nCURRENT OBSERVATIONS:\nobs line\n")
    assert "NEW CONVERSATION CHUNK:\n[Source entry id: m1]" in user
    assert '"observations"' in user and '"complete": true' in user
    # joinOrEmpty: empty prior lists render as "(none yet)".
    request_empty = build_observer_request("provider/model", chunk, (), (), 100_000)
    user_empty = request_empty.messages[1]["content"]
    assert "CURRENT REFLECTIONS:\n(none yet)\n\nCURRENT OBSERVATIONS:\n(none yet)\n" in user_empty


# ── serialize_chunk (port of serialize.ts) ───────────────────────────────────


def test_serialize_chunk_open_webui_shape():
    entries = [
        ChunkEntry("m1", {"role": "user", "content": "Fix the login bug."}, 1_700_000_000.0),
        ChunkEntry(
            "m2",
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "src/auth.ts"}'},
                    }
                ],
            },
            1_700_000_060.0,
        ),
        ChunkEntry("m3", {"role": "tool", "tool_call_id": "tc1", "content": "export function login() {}"}, 1_700_000_120.0),
        # An empty assistant renders nothing and is skipped.
        ChunkEntry("m4", {"role": "assistant", "content": ""}, 1_700_000_180.0),
    ]
    chunk = serialize_chunk(entries)
    assert chunk.source_ids == ("m1", "m2", "m3")
    assert set(chunk.source_timestamps) == {"m1", "m2", "m3"}
    for ts in chunk.source_timestamps.values():
        assert re.fullmatch(_TIME_RE, ts) is not None
    parts = chunk.text.split("\n\n")
    assert len(parts) == 3
    assert parts[0] == f"[Source entry id: m1]\n[User @ {chunk.source_timestamps['m1']}]: Fix the login bug."
    assert parts[1] == (
        f"[Source entry id: m2]\n[Assistant @ {chunk.source_timestamps['m2']}]: "
        "[read_file({\"path\":\"src/auth.ts\"})]"
    )
    assert parts[2] == (
        f"[Source entry id: m3]\n[Tool result for read_file @ {chunk.source_timestamps['m3']}]: "
        "export function login() {}"
    )


def test_serialize_chunk_thinking_and_redaction():
    entries = [
        ChunkEntry(
            "m1",
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Let me check."},
                    {"type": "thinking", "thinking": "checking auth", "redacted": False},
                    {"type": "thinking", "thinking": "hidden", "redacted": True},
                ],
            },
            1_700_000_000.0,
        ),
    ]
    chunk = serialize_chunk(entries)
    assert chunk.source_ids == ("m1",)
    assert "[thinking: checking auth]" in chunk.text
    assert "hidden" not in chunk.text
    assert "Let me check." in chunk.text


def test_serialize_chunk_placeholder_time_for_missing_timestamp():
    chunk = serialize_chunk([ChunkEntry("m1", {"role": "user", "content": "hi"}, None)])
    assert chunk.source_ids == ("m1",)
    assert chunk.source_timestamps == {"m1": "????-??-?? ??:??"}
    assert "[User @ ????-??-?? ??:??]: hi" in chunk.text


def test_serialize_chunk_unpaired_tool_result_uses_name_tool():
    chunk = serialize_chunk(
        [ChunkEntry("m1", {"role": "tool", "tool_call_id": "tcX", "content": "42"}, 1_700_000_000.0)]
    )
    assert chunk.source_ids == ("m1",)
    assert "[Tool result for tool @" in chunk.text
    assert ": 42" in chunk.text


def test_serialize_chunk_empty_entries():
    chunk = serialize_chunk([])
    assert chunk.text == ""
    assert chunk.source_ids == ()
    assert chunk.source_timestamps == {}


# ── parse_observer_response (port of the tool execute + validation) ──────────


def test_observer_parses_and_filters_source_ids():
    result = parse_observer_response(
        {
            "observations": [
                {
                    "content": "completed: implemented auth.",
                    "relevance": "critical",
                    "sourceEntryIds": ["m2", "invented", "m2"],
                }
            ],
            "complete": True,
        },
        ("m1", "m2"),
    )
    assert result[0].source_entry_ids == ("m2",)
    assert result[0].relevance == "critical"


def test_observer_rejects_unanchored_or_multiline_records():
    assert parse_observer_response(BAD_RESPONSE, ("m1",)) is None


def test_parse_ids_are_deterministic_and_tokens_counted():
    result = parse_observer_response(
        {
            "observations": [{"content": "completed: implemented auth.", "relevance": "low", "sourceEntryIds": ["m1"]}],
            "complete": True,
        },
        ("m1",),
    )
    assert result[0].id == make_entry_id("completed: implemented auth.")
    assert len(result[0].id) == 12
    assert result[0].token_count == estimate_tokens("completed: implemented auth.")


def test_parse_trims_content():
    result = parse_observer_response(
        {"observations": [{"content": "  padded fact  ", "relevance": "low", "sourceEntryIds": ["m1"]}], "complete": True},
        ("m1",),
    )
    assert result[0].content == "padded fact"


def test_parse_rejects_multiline_content():
    for content in ("a\nb", "a\rb"):
        value = {"observations": [{"content": content, "relevance": "low", "sourceEntryIds": ["m1"]}], "complete": True}
        assert parse_observer_response(value, ("m1",)) is None


def test_parse_rejects_bad_relevance():
    value = {"observations": [{"content": "fact", "relevance": "urgent", "sourceEntryIds": ["m1"]}], "complete": True}
    assert parse_observer_response(value, ("m1",)) is None


def test_parse_rejects_record_without_valid_ids():
    value = {"observations": [{"content": "fact", "relevance": "low", "sourceEntryIds": ["nope"]}], "complete": True}
    assert parse_observer_response(value, ("m1",)) is None


def test_parse_rejects_non_string_or_empty_content():
    for content in (None, 5, ""):
        value = {"observations": [{"content": content, "relevance": "low", "sourceEntryIds": ["m1"]}], "complete": True}
        assert parse_observer_response(value, ("m1",)) is None


def test_parse_truncates_content_at_10000_chars():
    long_content = "a" * 10_005
    result = parse_observer_response(
        {"observations": [{"content": long_content, "relevance": "low", "sourceEntryIds": ["m1"]}], "complete": True},
        ("m1",),
    )
    assert result[0].content == "a" * 10_000 + " … [truncated 5 chars]"
    # The id derives from the truncated content (what the ledger stores).
    assert result[0].id == make_entry_id("a" * 10_000 + " … [truncated 5 chars]")


def test_parse_duplicate_content_first_wins():
    value = {
        "observations": [
            {"content": "same fact", "relevance": "low", "sourceEntryIds": ["m1"]},
            {"content": "  same fact ", "relevance": "high", "sourceEntryIds": ["m2"]},
        ],
        "complete": True,
    }
    result = parse_observer_response(value, ("m1", "m2"))
    assert len(result) == 1
    assert result[0].relevance == "low"
    assert result[0].source_entry_ids == ("m1",)


def test_parse_caps_at_40_observations():
    records = [{"content": f"fact {i}", "relevance": "low", "sourceEntryIds": ["m1"]} for i in range(50)]
    result = parse_observer_response({"observations": records, "complete": True}, ("m1",))
    assert len(result) == 40


def test_parse_empty_complete_gives_empty_tuple():
    assert parse_observer_response({"observations": [], "complete": True}, ("m1",)) == ()


def test_parse_empty_without_complete_is_none():
    assert parse_observer_response({"observations": []}, ("m1",)) is None
    assert parse_observer_response({"observations": [], "complete": False}, ("m1",)) is None


def test_parse_requires_mapping_with_observations_list():
    assert parse_observer_response("nope", ("m1",)) is None
    assert parse_observer_response({"observations": "x"}, ("m1",)) is None
    assert parse_observer_response({"complete": True}, ("m1",)) is None


def test_parse_source_ids_sorted_by_chunk_order():
    value = {
        "observations": [{"content": "fact", "relevance": "low", "sourceEntryIds": ["m3", "m1", "m2"]}],
        "complete": True,
    }
    result = parse_observer_response(value, ("m1", "m2", "m3"))
    assert result[0].source_entry_ids == ("m1", "m2", "m3")


def test_parse_derives_latest_timestamp_ignoring_placeholders():
    value = {
        "observations": [{"content": "fact", "relevance": "low", "sourceEntryIds": ["m1", "m2"]}],
        "complete": True,
    }
    result = parse_observer_response(
        value,
        ("m1", "m2"),
        source_timestamps={"m1": "????-??-?? ??:??", "m2": "2026-10-19 08:30"},
        fallback_timestamp="",
    )
    assert result[0].timestamp == "2026-10-19 08:30"


def test_parse_falls_back_to_fallback_timestamp():
    value = {"observations": [{"content": "fact", "relevance": "low", "sourceEntryIds": ["m1"]}], "complete": True}
    result = parse_observer_response(
        value,
        ("m1",),
        source_timestamps={"m1": "????-??-?? ??:??"},
        fallback_timestamp="2026-01-02 03:04",
    )
    assert result[0].timestamp == "2026-01-02 03:04"


# ── observer_coverage (port of contiguousCitedPrefixEnd) ─────────────────────


def _draft(content: str, *source_ids: str) -> ObservationDraft:
    return ObservationDraft(
        id=make_entry_id(content),
        content=content,
        relevance="low",
        source_entry_ids=source_ids,
        timestamp="2026-01-01 00:00",
        token_count=estimate_tokens(content),
    )


def test_coverage_complete_and_clean_is_last_allowed_id():
    drafts = (_draft("fact", "m2"),)
    assert observer_coverage({"complete": True}, ("m1", "m2", "m3"), drafts, 0) == "m3"
    # The empty-and-complete case covers to the last id as well.
    assert observer_coverage({"observations": [], "complete": True}, ("m1", "m2"), (), 0) == "m2"


def test_coverage_walks_contiguous_cited_prefix():
    drafts = (_draft("fact", "m1", "m3"),)
    # m2 is uncited, so the prefix stops at m1 even though m3 is cited.
    assert observer_coverage({"complete": False}, ("m1", "m2", "m3"), drafts, 0) == "m1"


def test_coverage_unanchored_is_none():
    drafts = (_draft("fact", "m2"),)
    assert observer_coverage({"complete": False}, ("m1", "m2"), drafts, 0) is None
    assert observer_coverage({"complete": False}, (), drafts, 0) is None


def test_coverage_rejections_prevent_full_coverage():
    drafts = (_draft("fact", "m1"),)
    # complete=true with a rejection drops to the prefix path: m2 is
    # uncited, so coverage stops at m1.
    assert observer_coverage({"complete": True}, ("m1", "m2"), drafts, 1) == "m1"


# ── run_observer (Part A return contract) ────────────────────────────────────


def _one_entry_chunk() -> object:
    return serialize_chunk([ChunkEntry("m1", {"role": "user", "content": "hi"}, 1_700_000_000.0)])


def test_run_observer_success():
    chunk = serialize_chunk(
        [
            ChunkEntry("m1", {"role": "user", "content": "Fix login."}, 1_700_000_000.0),
            ChunkEntry("m2", {"role": "assistant", "content": "Fixed."}, 1_700_000_060.0),
        ]
    )
    payload = {
        "observations": [{"content": "completed: fixed login.", "relevance": "high", "sourceEntryIds": ["m1", "m2"]}],
        "complete": True,
    }
    adapter = _FakeAdapter(result=json.dumps(payload))
    result = asyncio.run(run_observer("provider/model", chunk, ("obs",), ("ref",), (adapter,), 100_000))
    assert isinstance(result, ObserverResult)
    assert len(result.observations) == 1
    assert result.observations[0].id == make_entry_id("completed: fixed login.")
    assert result.observations[0].source_entry_ids == ("m1", "m2")
    assert result.covers_up_to_id == "m2"
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0] == "provider/model"
    assert adapter.calls[0][3] == "blackhole_observer"


def test_run_observer_provider_failure_returns_model_call_result():
    chunk = _one_entry_chunk()
    adapter = _FakeAdapter(exc=Exception("429 Too Many Requests"))
    result = asyncio.run(run_observer("provider/model", chunk, (), (), (adapter,), 100_000))
    assert isinstance(result, ModelCallResult)
    assert result.ok is False
    assert result.cooldown_worthy is True


def test_run_observer_malformed_json_returns_none():
    chunk = _one_entry_chunk()
    adapter = _FakeAdapter(result="not json at all")
    result = asyncio.run(run_observer("provider/model", chunk, (), (), (adapter,), 100_000))
    assert result is None


def test_run_observer_validation_failure_returns_none():
    chunk = _one_entry_chunk()
    payload = {
        "observations": [{"content": "no anchor", "relevance": "low", "sourceEntryIds": ["nope"]}],
        "complete": True,
    }
    adapter = _FakeAdapter(result=json.dumps(payload))
    result = asyncio.run(run_observer("provider/model", chunk, (), (), (adapter,), 100_000))
    assert result is None


def test_run_observer_empty_chunk_makes_no_model_calls():
    chunk = serialize_chunk([])
    adapter = _FakeAdapter(result="{}")
    result = asyncio.run(run_observer("provider/model", chunk, (), (), (adapter,), 100_000))
    assert result is None
    assert adapter.calls == []


def test_run_observer_empty_complete_response():
    chunk = _one_entry_chunk()
    adapter = _FakeAdapter(result='{"observations": [], "complete": true}')
    result = asyncio.run(run_observer("provider/model", chunk, (), (), (adapter,), 100_000))
    assert isinstance(result, ObserverResult)
    assert result.observations == ()
    assert result.covers_up_to_id == "m1"


def test_run_observer_uses_fallback_timestamp():
    # The only entry has no timestamp, so its display time is the
    # placeholder and the derived timestamp must fall back.
    chunk = serialize_chunk([ChunkEntry("m1", {"role": "user", "content": "hi"}, None)])
    payload = {
        "observations": [{"content": "fact", "relevance": "low", "sourceEntryIds": ["m1"]}],
        "complete": True,
    }
    adapter = _FakeAdapter(result=json.dumps(payload))
    result = asyncio.run(
        run_observer(
            "provider/model", chunk, (), (), (adapter,), 100_000, fallback_timestamp="2026-02-03 04:05"
        )
    )
    assert isinstance(result, ObserverResult)
    assert result.observations[0].timestamp == "2026-02-03 04:05"
