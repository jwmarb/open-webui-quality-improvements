"""Tests for ledger folding, projections, preamble and export (Task 10).

Pins:
- first-valid-record-wins folding with persistent tombstones, in
  ``(created_at, id)`` order, without mutating the input;
- relevance-tier + recency selection with skip-and-continue, whole
  records only, returned in original order;
- the ``visible`` / ``full`` / ``compaction`` views (the first two
  uncapped, the compaction view capped, non-positive or infinite caps
  uncapped, unknown views raising);
- the exact footers (sha256-pinned) with ``recall`` renamed
  ``blackhole_recall`` and the ``#N:path`` drill-down text kept;
- the bounded preamble: empty projection renders nothing, a budget
  below the footer size renders the full footer alone, the budget
  property holds over 160 / 200 / 400 / 1500 / 5000 tokens on the real
  rendered string, reflections expand into the unused observation
  share (whole budget, no wasted half), and the re-selection keeps the
  larger token selection on skip-and-continue's uneven growth;
- the one-chat markdown export, including ``- (none)`` for empty
  sections and defensive newline collapsing.
"""

from __future__ import annotations

import hashlib
import itertools

import pytest

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import LedgerEntry
from open_webui_blackhole.om.agents.common import observation_summary_line, reflection_summary_line
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.om.projection import (
    OM_FOOTER_BASIC,
    OM_FOOTER_FULL,
    LedgerProjection,
    fold_entries,
    project_ledger,
    render_export,
    render_preamble,
    render_summary,
    score_observation,
    select_prior_observations,
    select_prior_reflections,
)
from open_webui_blackhole.om.records import observation_entry, reflection_entry

CHAT_ID = "chat-1"
TIMESTAMP = "2026-01-05 09:00"


# ── Fixture builders ─────────────────────────────────────────────────────────


def _obs_draft(id: str, content: str, relevance: str = "medium") -> ObservationDraft:
    return ObservationDraft(
        id=id,
        content=content,
        relevance=relevance,
        source_entry_ids=("#1",),
        timestamp=TIMESTAMP,
        token_count=estimate_tokens(content),
    )


def _refl_draft(id: str, content: str) -> ReflectionDraft:
    return ReflectionDraft(
        id=id,
        content=content,
        supporting_observation_ids=("aaaaaaaaaaaa",),
        token_count=estimate_tokens(content),
    )


def _obs(id: str, content: str, relevance: str = "medium", created_at: float = 0.0) -> LedgerEntry:
    return observation_entry(_obs_draft(id, content, relevance), CHAT_ID, "user-1", created_at)


def _refl(id: str, content: str, created_at: float = 0.0) -> LedgerEntry:
    return reflection_entry(_refl_draft(id, content), CHAT_ID, "user-1", created_at)


def _tombstoned(entry: LedgerEntry, at: float) -> LedgerEntry:
    return LedgerEntry(
        id=entry.id,
        chat_id=entry.chat_id,
        user_id=entry.user_id,
        kind=entry.kind,
        text=entry.text,
        source_entries=entry.source_entries,
        created_at=entry.created_at,
        tombstoned_at=at,
        superseded_by=entry.superseded_by,
        meta=dict(entry.meta),
    )


DUPLICATE_AND_TOMBSTONE_FIXTURE: tuple[LedgerEntry, ...] = (
    _tombstoned(_obs("aaaaaaaaaaaa", "first", "medium", created_at=100.0), 105.0),
    _obs("bbbbbbbbbbbb", "kept", "high", created_at=110.0),
    _tombstoned(_obs("cccccccccccc", "dropped", "low", created_at=120.0), 125.0),
    _obs("aaaaaaaaaaaa", "second", "medium", created_at=140.0),
)


def _preamble_fixture() -> LedgerProjection:
    """A projection that clearly exceeds small token budgets: 10
    observations (~40 tokens each) and 4 reflections (~34 tokens
    each), ~755 tokens rendered in total."""
    observations = tuple(
        _obs_draft(f"{i:012x}", f"observation {i} " + "y" * 120, "low" if i % 2 else "medium") for i in range(10)
    )
    reflections = tuple(_refl_draft(f"r{i:011x}", f"reflection {i} " + "z" * 120) for i in range(4))
    return LedgerProjection(observations=observations, reflections=reflections)


# ── Fold ─────────────────────────────────────────────────────────────────────


def test_fold_is_first_valid_record_wins_and_applies_tombstones():
    folded = fold_entries(DUPLICATE_AND_TOMBSTONE_FIXTURE)
    assert folded.observations_by_id["aaaaaaaaaaaa"].content == "first"
    assert [o.id for o in folded.active_observations] == ["bbbbbbbbbbbb"]


def test_fold_tombstone_persists_across_later_rows():
    entries = [
        _tombstoned(_obs("aaaaaaaaaaaa", "dropped first", "medium", created_at=100.0), 110.0),
        _obs("aaaaaaaaaaaa", "revived", "medium", created_at=200.0),
    ]
    folded = fold_entries(entries)
    assert folded.dropped_observation_ids == frozenset({"aaaaaaaaaaaa"})
    assert folded.observations_by_id["aaaaaaaaaaaa"].content == "dropped first"
    assert [o.id for o in folded.observations] == ["aaaaaaaaaaaa"]
    assert folded.active_observations == ()


def test_fold_dropped_observation_ids_include_tombstoned_ids():
    entries = [
        _obs("bbbbbbbbbbbb", "kept", "medium", created_at=100.0),
        _tombstoned(_obs("cccccccccccc", "gone", "low", created_at=200.0), 300.0),
    ]
    folded = fold_entries(entries)
    assert "cccccccccccc" in folded.dropped_observation_ids
    assert "bbbbbbbbbbbb" not in folded.dropped_observation_ids


def test_fold_ignores_invalid_rows():
    bad_relevance = _obs("bbbbbbbbbbbb", "bad relevance", created_at=100.0)
    bad_relevance.meta = {"relevance": "urgent", "timestamp": TIMESTAMP, "token_count": 5}
    no_sources = _obs("cccccccccccc", "no sources", created_at=200.0)
    no_sources.source_entries = ()
    unknown_kind = _obs("dddddddddddd", "unknown kind", created_at=250.0)
    unknown_kind.kind = "note"
    empty_text = _obs("eeeeeeeeeeee", "", created_at=275.0)
    entries = [bad_relevance, no_sources, unknown_kind, empty_text, _obs("aaaaaaaaaaaa", "valid", created_at=300.0)]
    folded = fold_entries(entries)
    assert [o.id for o in folded.observations] == ["aaaaaaaaaaaa"]
    assert folded.reflections == ()


def test_fold_does_not_mutate_input():
    entries = list(DUPLICATE_AND_TOMBSTONE_FIXTURE)
    snapshot = [
        (e.id, e.chat_id, e.user_id, e.kind, e.text, e.source_entries, e.created_at, e.tombstoned_at, e.superseded_by, dict(e.meta))
        for e in entries
    ]
    fold_entries(entries)
    assert [(e.id, e.chat_id, e.user_id, e.kind, e.text, e.source_entries, e.created_at, e.tombstoned_at, e.superseded_by, dict(e.meta)) for e in entries] == snapshot


def test_fold_orders_by_created_at_then_id():
    entries = [
        _obs("bbbbbbbbbbbb", "second created", created_at=200.0),
        _obs("aaaaaaaaaaaa", "first created", created_at=100.0),
        _obs("cccccccccccc", "same ts, higher id", created_at=300.0),
        _obs("dddddddddddd", "same ts, lower id", created_at=300.0),
    ]
    folded = fold_entries(entries)
    assert [o.id for o in folded.observations] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd"]


# ── Selection ────────────────────────────────────────────────────────────────


def test_selection_high_outranks_medium_outranks_low_regardless_of_recency():
    # An OLDER high observation versus a NEWER low one, with a
    # one-item budget: the relevance tier must dominate the recency
    # bonus, so the high one is selected.
    older_high = _obs_draft("a" * 12, "old high fact", "high")
    newer_low = _obs_draft("b" * 12, "new low fact", "low")
    budget = estimate_tokens(observation_summary_line(older_high))
    selected = select_prior_observations((older_high, newer_low), budget)
    assert [o.id for o in selected] == ["a" * 12]

    # The same one tier down: an older medium versus a newer low.
    older_medium = _obs_draft("c" * 12, "old medium fact", "medium")
    newer_low2 = _obs_draft("d" * 12, "newer low fact", "low")
    budget = estimate_tokens(observation_summary_line(older_medium))
    selected = select_prior_observations((older_medium, newer_low2), budget)
    assert [o.id for o in selected] == ["c" * 12]


def test_selection_recency_breaks_ties_within_a_tier():
    observations = (
        _obs_draft("a" * 12, "old medium fact", "medium"),
        _obs_draft("b" * 12, "new medium fact", "medium"),
    )
    assert score_observation(observations[1], 1, 2) > score_observation(observations[0], 0, 2)
    budget = estimate_tokens(observation_summary_line(observations[0]))
    selected = select_prior_observations(observations, budget)
    assert [o.id for o in selected] == ["b" * 12]


def test_selection_skips_long_item_and_keeps_fitting_later_items():
    # The long item ranks in the MIDDLE of the walk (medium), with the
    # shorter fitting items ranked AFTER it (low): skipping the long
    # item must not stop the walk, so those later items are still
    # selected (a stop-on-first-skip version would select none).
    observations = (
        _obs_draft("a" * 12, "L" * 400, "medium"),
        _obs_draft("b" * 12, "short one", "low"),
        _obs_draft("c" * 12, "short two", "low"),
    )
    lines = [observation_summary_line(o) for o in observations]
    assert estimate_tokens(lines[0]) > estimate_tokens(lines[1] + "\n" + lines[2])
    budget = estimate_tokens(lines[1] + "\n" + lines[2])
    selected = select_prior_observations(observations, budget)
    assert [o.id for o in selected] == ["b" * 12, "c" * 12]


def test_reflection_selection_is_newest_first_returned_chronologically():
    reflections = (
        _refl_draft("a" * 12, "oldest reflection"),
        _refl_draft("b" * 12, "middle reflection"),
        _refl_draft("c" * 12, "newest reflection"),
    )
    # A budget that fits exactly two joined lines, not three.
    budget = estimate_tokens(reflection_summary_line(reflections[0]) + "\n" + reflection_summary_line(reflections[1]))
    selected = select_prior_reflections(reflections, budget)
    # The newest is kept, the oldest is skipped, and the result is
    # chronological.
    assert [r.id for r in selected] == ["b" * 12, "c" * 12]


# ── Views ─────────────────────────────────────────────────────────────────────


def test_full_and_visible_views_are_uncapped_and_equal():
    entries = [
        _obs("a" * 12, "obs one", "medium", created_at=100.0),
        _tombstoned(_obs("b" * 12, "obs gone", "high", created_at=150.0), 160.0),
        _obs("c" * 12, "obs two", "high", created_at=200.0),
        _refl("d" * 12, "refl one", created_at=300.0),
    ]
    full = project_ledger(entries, "full")
    visible = project_ledger(entries, "visible")
    assert full == visible
    assert [o.id for o in full.observations] == ["a" * 12, "c" * 12]
    assert [r.id for r in full.reflections] == ["d" * 12]


def test_compaction_view_is_capped():
    entries = [_obs(f"{i:012x}", f"fact number {i} " + "x" * 60, "low", created_at=100.0 + i) for i in range(10)]
    entries.append(_refl("f" * 12, "reflection fact", created_at=200.0))
    full = project_ledger(entries, "full")
    capped = project_ledger(entries, "compaction", pool_max_tokens=50, reflections_max_tokens=50)
    assert len(capped.observations) < len(full.observations)
    assert estimate_tokens("\n".join(observation_summary_line(o) for o in capped.observations)) <= 50
    assert capped.reflections == full.reflections


def test_compaction_view_non_positive_cap_is_uncapped():
    entries = [_obs(f"{i:012x}", f"fact number {i} " + "x" * 60, "low", created_at=100.0 + i) for i in range(10)]
    entries.append(_refl("f" * 12, "reflection fact", created_at=200.0))
    full = project_ledger(entries, "full")

    zero_pool = project_ledger(entries, "compaction", pool_max_tokens=0)
    assert zero_pool.observations == full.observations

    negative_reflections = project_ledger(entries, "compaction", reflections_max_tokens=-1)
    assert negative_reflections.reflections == full.reflections

    infinite = project_ledger(
        entries, "compaction", pool_max_tokens=float("inf"), reflections_max_tokens=float("inf")
    )
    assert infinite.observations == full.observations
    assert infinite.reflections == full.reflections


def test_unknown_view_raises_value_error():
    entries = [_obs("a" * 12, "fact", created_at=100.0)]
    for view in ("compact", "FULL", "", "compaction-snapshot"):
        with pytest.raises(ValueError, match="Unknown ledger view"):
            project_ledger(entries, view)


# ── Footers ───────────────────────────────────────────────────────────────────


def test_footers_are_exact_and_pinned():
    assert hashlib.sha256(OM_FOOTER_FULL.encode()).hexdigest() == "cfb7f6e70fe036282ecfbf182f90232c7d0b3e2c181f829a8996f18d348446b7"
    assert hashlib.sha256(OM_FOOTER_BASIC.encode()).hexdigest() == "ced03a8b4c793827cb124ad0c391b5c04f1fecb332ad8b6fc98d6b17eba527c3"
    assert OM_FOOTER_FULL.startswith("----\n")
    assert OM_FOOTER_FULL.endswith("\n----")
    assert OM_FOOTER_BASIC.startswith("----\n")
    assert OM_FOOTER_BASIC.endswith("\n----")


def test_footers_rename_recall_and_keep_drill_down():
    for footer in (OM_FOOTER_FULL, OM_FOOTER_BASIC):
        assert "blackhole_recall" in footer
        assert "`recall`" not in footer
        assert "#N:path" in footer


# ── render_summary ────────────────────────────────────────────────────────────


def test_render_summary_exact_output():
    reflections = (_refl_draft("c" * 12, "durable fact"),)
    observations = (_obs_draft("a" * 12, "working fact", "high"),)
    expected = (
        "## Reflections\n"
        f"[{'c' * 12}] durable fact"
        "\n"
        "\n"
        "## Observations\n"
        f"[{'a' * 12}] {TIMESTAMP} [high] working fact"
        "\n"
        "\n"
        f"{OM_FOOTER_FULL}"
    )
    assert render_summary(reflections, observations) == expected


def test_render_summary_empty_input_is_basic_footer_only():
    assert render_summary((), ()) == OM_FOOTER_BASIC


def test_render_summary_single_section_uses_full_footer():
    assert render_summary((), (_obs_draft("a" * 12, "working fact", "low"),)) == (
        f"## Observations\n[{ 'a' * 12}] {TIMESTAMP} [low] working fact\n\n{OM_FOOTER_FULL}"
    )


# ── Preamble ──────────────────────────────────────────────────────────────────


def test_preamble_is_bounded_and_uses_exact_section_format():
    projection = _preamble_fixture()
    text = render_preamble(projection, 400)
    assert text.startswith("## Reflections")
    assert "\n\n## Observations\n" in text
    assert text.endswith(OM_FOOTER_FULL)
    assert estimate_tokens(text) <= 400
    # The fixture clearly exceeds the budget: at least one record of each
    # kind is dropped.
    dropped_reflections = [r for r in projection.reflections if f"[{r.id}] " not in text]
    dropped_observations = [o for o in projection.observations if f"[{o.id}] " not in text]
    assert dropped_reflections
    assert dropped_observations


def test_preamble_below_footer_size_renders_footer_only():
    assert render_preamble(_preamble_fixture(), 50) == OM_FOOTER_FULL


def test_preamble_empty_projection_is_empty_string():
    assert render_preamble(LedgerProjection(observations=(), reflections=()), 400) == ""


def test_preamble_keeps_whole_records_only():
    projection = _preamble_fixture()
    fixture_lines = [reflection_summary_line(r) for r in projection.reflections] + [
        observation_summary_line(o) for o in projection.observations
    ]
    for budget in (160, 200, 400, 1500, 5000):
        text = render_preamble(projection, budget)
        for line in text.split("\n"):
            if not line:
                continue
            assert not any(line != fixture and fixture.startswith(line) for fixture in fixture_lines), (budget, line)


def test_preamble_records_are_chronological():
    projection = _preamble_fixture()
    text = render_preamble(projection, 5000)
    reflection_positions = [text.index(f"[{r.id}] ") for r in projection.reflections]
    observation_positions = [text.index(f"[{o.id}] ") for o in projection.observations]
    assert reflection_positions == sorted(reflection_positions)
    assert observation_positions == sorted(observation_positions)


def test_preamble_satisfies_budget_property():
    projection = _preamble_fixture()
    floor = estimate_tokens(OM_FOOTER_FULL)
    cases: list[tuple[LedgerProjection, int]] = [(projection, budget) for budget in (160, 200, 400, 1500, 5000)]
    # A reflections-only projection: the re-selection must let the
    # reflections use more than half of the available budget, so at
    # least one case covers the Fix 1 path.
    many_reflections = tuple(_refl_draft(f"r{i:011x}", "z" * 86) for i in range(60))
    cases.append((LedgerProjection(observations=(), reflections=many_reflections), 1500))
    majority_reflection_case = False
    for proj, budget in cases:
        text = render_preamble(proj, budget)
        assert estimate_tokens(text) <= max(budget, floor)
        # The available budget, as reserved by render_preamble.
        overhead = ""
        if proj.reflections:
            overhead += "## Reflections\n"
            if proj.observations:
                overhead += "\n\n"
        if proj.observations:
            overhead += "## Observations\n"
        overhead += "\n\n"
        available = budget - estimate_tokens(OM_FOOTER_FULL + overhead)
        if available <= 0:
            continue
        rendered = [r for r in proj.reflections if f"[{r.id}] " in text]
        rendered_tokens = estimate_tokens("\n".join(reflection_summary_line(r) for r in rendered))
        majority_reflection_case = majority_reflection_case or rendered_tokens > available // 2
    assert majority_reflection_case


def test_preamble_reflections_only_uses_whole_budget():
    # 60 reflections of exactly 25 tokens each, no observations: the
    # reflections must use the whole available budget, not just half of
    # it, and the rendered text stays within the token budget.
    reflections = tuple(_refl_draft(f"r{i:011x}", "z" * 86) for i in range(60))
    projection = LedgerProjection(observations=(), reflections=reflections)
    text = render_preamble(projection, 1500)
    rendered = [r for r in reflections if f"[{r.id}] " in text]
    assert len(rendered) > 40
    assert estimate_tokens(text) <= 1500

    # A reflections-only projection whose full render needs exactly N
    # tokens renders every reflection at budget N.
    small = tuple(_refl_draft(f"s{i:011x}", "z" * 86) for i in range(3))
    full = render_summary(small, ())
    assert (
        render_preamble(LedgerProjection(observations=(), reflections=small), estimate_tokens(full)) == full
    )


def test_preamble_reflections_expand_into_unused_observation_share():
    # A couple of short observations leave most of their half of the
    # budget unused: the reflections must expand into that space,
    # beyond available // 2 worth of lines, and every observation is
    # still rendered.
    observations = (
        _obs_draft("b" * 12, "short one", "low"),
        _obs_draft("c" * 12, "short two", "low"),
    )
    reflections = tuple(_refl_draft(f"r{i:011x}", "z" * 86) for i in range(60))
    projection = LedgerProjection(observations=observations, reflections=reflections)
    budget = 1500
    overhead = estimate_tokens(OM_FOOTER_FULL + "## Reflections\n" + "\n\n" + "## Observations\n" + "\n\n")
    available = budget - overhead
    text = render_preamble(projection, budget)
    rendered = [r for r in reflections if f"[{r.id}] " in text]
    rendered_tokens = estimate_tokens("\n".join(reflection_summary_line(r) for r in rendered))
    assert rendered_tokens > available // 2
    assert all(f"[{o.id}] " in text for o in observations)
    assert estimate_tokens(text) <= budget


def test_preamble_reselection_may_hold_fewer_but_larger_reflections():
    # Skip-and-continue does not grow steadily in record count: at
    # budget 19 the two smaller older reflections fit (16 tokens), but
    # at budget 24 the large newest reflection enters and pushes both
    # out — fewer reflections (one) using MORE tokens (22). The
    # re-selection result is what the preamble renders.
    reflections = (
        _refl_draft("a" * 12, "x" * 16),
        _refl_draft("b" * 12, "x" * 16),
        _refl_draft("c" * 12, "x" * 70),  # newest, large
    )
    r1 = select_prior_reflections(reflections, 19)
    r2 = select_prior_reflections(reflections, 24)
    assert [r.id for r in r1] == ["a" * 12, "b" * 12]
    assert [r.id for r in r2] == ["c" * 12]
    # The re-selection holds fewer reflections ...
    assert len(r2) < len(r1)
    r1_tokens = estimate_tokens("\n".join(reflection_summary_line(r) for r in r1))
    r2_tokens = estimate_tokens("\n".join(reflection_summary_line(r) for r in r2))
    # ... but never fewer tokens, which is why no fallback to r1 exists.
    assert r2_tokens > r1_tokens
    # Realize those budgets inside render_preamble: available = 38
    # (=> available // 2 = 19); one observation whose line costs 14
    # tokens (=> available - obs = 24).
    observations = (_obs_draft("d" * 12, "y" * 15, "low"),)
    projection = LedgerProjection(observations=observations, reflections=reflections)
    text = render_preamble(projection, 208)
    assert f"[{ 'c' * 12}] " in text
    assert f"[{ 'a' * 12}] " not in text
    assert f"[{ 'b' * 12}] " not in text
    assert estimate_tokens(text) <= 208


def test_selection_token_total_never_decreases_with_budget():
    # render_preamble's re-selection relies on this: a larger budget
    # can select fewer records, but never a smaller token total, so the
    # re-selection can never use fewer tokens than the first pass.
    sizes = (1, 7, 20, 33)
    for combo in itertools.product(sizes, repeat=4):
        reflections = tuple(_refl_draft(f"{i:012x}", "x" * size) for i, size in enumerate(combo))
        observations = tuple(
            _obs_draft(f"{i + 100:012x}", "y" * size, ("low", "medium", "high", "critical")[i])
            for i, size in enumerate(combo)
        )
        previous_r = previous_o = -1
        for budget in range(0, 90):
            r_tokens = estimate_tokens(
                "\n".join(reflection_summary_line(r) for r in select_prior_reflections(reflections, budget))
            )
            o_tokens = estimate_tokens(
                "\n".join(observation_summary_line(o) for o in select_prior_observations(observations, budget))
            )
            assert r_tokens >= previous_r and o_tokens >= previous_o, (combo, budget)
            previous_r, previous_o = r_tokens, o_tokens


# ── Export ────────────────────────────────────────────────────────────────────


def test_export_is_import_ready_markdown():
    text = render_export(CHAT_ID, _preamble_fixture())
    assert text.startswith("# Blackhole Memory Export")
    assert "## Reflections" in text
    assert "## Observations" in text


def test_export_exact_output():
    projection = LedgerProjection(
        observations=(_obs_draft("a" * 12, "working fact", "high"),),
        reflections=(_refl_draft("c" * 12, "durable fact"),),
    )
    text = render_export(CHAT_ID, projection, generated_at=1767225840.0)
    expected = (
        f"# Blackhole Memory Export — {CHAT_ID}\n"
        "\n"
        "_Generated 2026-01-01 00:04 UTC · 1 reflections · 1 observations_\n"
        "\n"
        "## Reflections\n"
        "\n"
        "- durable fact\n"
        "\n"
        "## Observations\n"
        "\n"
        f"- [high] {TIMESTAMP} working fact"
    )
    assert text == expected


def test_export_empty_sections_show_none():
    text = render_export(CHAT_ID, LedgerProjection(observations=(), reflections=()), generated_at=1767225600.0)
    assert text.startswith("# Blackhole Memory Export")
    assert "_Generated 2026-01-01 00:00 UTC · 0 reflections · 0 observations_" in text
    assert text.count("- (none)") == 2


def test_export_collapses_newlines_to_spaces():
    projection = LedgerProjection(
        observations=(_obs_draft("a" * 12, "line one\nline two", "high"),),
        reflections=(_refl_draft("c" * 12, "fact one\nfact two"),),
    )
    text = render_export(CHAT_ID, projection, generated_at=1767225600.0)
    assert f"- [high] {TIMESTAMP} line one line two" in text
    assert "- fact one fact two" in text
    assert "\nline two" not in text
    assert "\nfact two" not in text
