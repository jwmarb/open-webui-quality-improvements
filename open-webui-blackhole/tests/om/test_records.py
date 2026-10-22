"""Tests for the draft-to-ledger record mapping (Task 9a).

Pins:
- the observation/reflection draft-to-entry round-trips;
- ``entry_to_observation`` / ``entry_to_reflection`` validation (each
  invalid case returns ``None``);
- ``token_count`` recomputation when missing or non-int;
- ``tombstoned`` copies without mutating its input;
- the active/reflection filters, including order preservation;
- an end-to-end tombstone through ``SQLiteLedgerStore`` (the same-
  (chat_id, id) upsert replaces the row).
"""

from __future__ import annotations

from dataclasses import replace

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import SQLiteLedgerStore
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.om.records import (
    RELEVANCE_VALUES,
    active_observation_entries,
    entry_to_observation,
    entry_to_reflection,
    observation_entry,
    reflection_entry,
    reflection_entries,
    tombstoned,
)

OBS_DRAFT = ObservationDraft(
    id="abcdef012345",
    content="User stated they use Postgres",
    relevance="critical",
    source_entry_ids=("#1", "#2"),
    timestamp="2026-01-02 03:04",
    token_count=5,
)

REF_DRAFT = ReflectionDraft(
    id="fedcba543210",
    content="User uses Postgres for the project database",
    supporting_observation_ids=("abcdef012345",),
    token_count=7,
)


# ── Round-trips ──────────────────────────────────────────────────────────────


def test_observation_round_trip():
    entry = observation_entry(OBS_DRAFT, "c1", "u1", 1000.0)
    assert entry.id == OBS_DRAFT.id
    assert entry.chat_id == "c1"
    assert entry.user_id == "u1"
    assert entry.created_at == 1000.0
    assert entry.kind == "observation"
    assert entry.text == OBS_DRAFT.content
    assert entry.source_entries == ("#1", "#2")
    assert entry.meta == {
        "relevance": "critical",
        "timestamp": "2026-01-02 03:04",
        "token_count": 5,
    }
    assert entry.meta["relevance"] in RELEVANCE_VALUES
    assert entry_to_observation(entry) == OBS_DRAFT


def test_reflection_round_trip():
    entry = reflection_entry(REF_DRAFT, "c1", None, 2000.0)
    assert entry.id == REF_DRAFT.id
    assert entry.chat_id == "c1"
    assert entry.user_id is None
    assert entry.created_at == 2000.0
    assert entry.kind == "reflection"
    assert entry.text == REF_DRAFT.content
    assert entry.source_entries == ("abcdef012345",)
    assert entry.meta == {"token_count": 7}
    assert entry_to_reflection(entry) == REF_DRAFT


# ── entry_to_* validation ────────────────────────────────────────────────────


def test_entry_to_observation_rejects_wrong_kind():
    entry = replace(observation_entry(OBS_DRAFT, "c1", "u1", 1000.0), kind="reflection")
    assert entry_to_observation(entry) is None


def test_entry_to_observation_rejects_empty_text():
    entry = replace(observation_entry(OBS_DRAFT, "c1", "u1", 1000.0), text="")
    assert entry_to_observation(entry) is None


def test_entry_to_observation_rejects_bad_relevance():
    for relevance in ("urgent", "Critical", 5, None):
        entry = replace(
            observation_entry(OBS_DRAFT, "c1", "u1", 1000.0),
            meta={"relevance": relevance, "timestamp": "2026-01-02 03:04", "token_count": 5},
        )
        assert entry_to_observation(entry) is None, relevance


def test_entry_to_observation_rejects_missing_or_empty_timestamp():
    base = observation_entry(OBS_DRAFT, "c1", "u1", 1000.0)
    no_ts = replace(base, meta={"relevance": "high", "token_count": 5})
    assert entry_to_observation(no_ts) is None
    empty_ts = replace(base, meta={"relevance": "high", "timestamp": "", "token_count": 5})
    assert entry_to_observation(empty_ts) is None
    not_a_string = replace(base, meta={"relevance": "high", "timestamp": 1767225840, "token_count": 5})
    assert entry_to_observation(not_a_string) is None


def test_entry_to_observation_rejects_empty_source_entries():
    entry = replace(observation_entry(OBS_DRAFT, "c1", "u1", 1000.0), source_entries=())
    assert entry_to_observation(entry) is None


def test_entry_to_reflection_rejects_wrong_kind_empty_text_and_no_sources():
    base = reflection_entry(REF_DRAFT, "c1", None, 2000.0)
    assert entry_to_reflection(replace(base, kind="observation")) is None
    assert entry_to_reflection(replace(base, text="")) is None
    assert entry_to_reflection(replace(base, source_entries=())) is None


def test_non_dict_meta_gives_none_from_both_converters():
    obs = replace(
        observation_entry(OBS_DRAFT, "c1", "u1", 1000.0),
        meta="not a dict",  # type: ignore[arg-type]
    )
    assert entry_to_observation(obs) is None
    ref = replace(
        reflection_entry(REF_DRAFT, "c1", None, 2000.0),
        meta="not a dict",  # type: ignore[arg-type]
    )
    assert entry_to_reflection(ref) is None


# ── token_count recomputation ────────────────────────────────────────────────


def test_missing_token_count_is_recomputed():
    # The recomputed count is estimate_tokens(text), not the draft's own
    # stored value — pin both sides against compile.estimate_tokens.
    expected_obs = replace(OBS_DRAFT, token_count=estimate_tokens(OBS_DRAFT.content))
    expected_ref = replace(REF_DRAFT, token_count=estimate_tokens(REF_DRAFT.content))

    obs = replace(
        observation_entry(OBS_DRAFT, "c1", "u1", 1000.0),
        meta={"relevance": "critical", "timestamp": "2026-01-02 03:04"},
    )
    assert entry_to_observation(obs) == expected_obs

    ref = replace(reflection_entry(REF_DRAFT, "c1", None, 2000.0), meta={})
    assert entry_to_reflection(ref) == expected_ref

def test_non_int_token_count_is_recomputed():
    expected_obs = replace(OBS_DRAFT, token_count=estimate_tokens(OBS_DRAFT.content))
    expected_ref = replace(REF_DRAFT, token_count=estimate_tokens(REF_DRAFT.content))

    obs = replace(
        observation_entry(OBS_DRAFT, "c1", "u1", 1000.0),
        meta={"relevance": "critical", "timestamp": "2026-01-02 03:04", "token_count": "five"},
    )
    assert entry_to_observation(obs) == expected_obs

    ref = replace(reflection_entry(REF_DRAFT, "c1", None, 2000.0), meta={"token_count": 7.5})
    assert entry_to_reflection(ref) == expected_ref


# ── tombstoned ───────────────────────────────────────────────────────────────


def test_tombstoned_copies_and_does_not_mutate_input():
    entry = observation_entry(OBS_DRAFT, "c1", "u1", 1000.0)
    copy = tombstoned(entry, 42.0)
    assert copy is not entry
    assert copy.tombstoned_at == 42.0
    assert entry.tombstoned_at is None
    # Everything else is carried over.
    assert (copy.id, copy.chat_id, copy.kind, copy.text) == (
        entry.id, entry.chat_id, entry.kind, entry.text,
    )
    assert copy.meta == entry.meta


# ── Filters ──────────────────────────────────────────────────────────────────


def test_active_observation_entries_filters_and_keeps_order():
    obs = observation_entry(OBS_DRAFT, "c1", "u1", 1000.0)
    obs2 = observation_entry(
        ObservationDraft(
            id="222222222222",
            content="another observation",
            relevance="low",
            source_entry_ids=("#9",),
            timestamp="2026-01-01 00:00",
            token_count=1,
        ),
        "c1",
        "u1",
        2000.0,
    )
    dropped = tombstoned(obs2, 3000.0)
    ref = reflection_entry(REF_DRAFT, "c1", None, 4000.0)
    entries = (obs, ref, dropped)

    assert active_observation_entries(entries) == (obs,)
    assert reflection_entries(entries) == (ref,)

    # Order is preserved and the input is never mutated.
    active2 = active_observation_entries((obs, obs2, ref))
    assert active2 == (obs, obs2)
    assert tuple(entries) == (obs, ref, dropped)
    assert active_observation_entries(()) == ()
    assert reflection_entries(()) == ()


# ── End-to-end through the SQLite store ──────────────────────────────────────


def test_end_to_end_tombstone_replaces_row(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    entry = observation_entry(OBS_DRAFT, "c1", "u1", 1000.0)
    store.append_entry(entry)
    store.append_entry(tombstoned(entry, 2000.0))
    entries = store.list_entries("c1")
    assert len(entries) == 1
    assert entries[0].tombstoned_at == 2000.0
    assert active_observation_entries(entries) == ()
    # The meta payload survives the round trip through the store.
    assert entries[0].meta["relevance"] == "critical"
