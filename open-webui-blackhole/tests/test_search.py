"""Raw-history recall search tests (Task 4 of the pi-blackhole port).

Pins the BM25+ constants, the safe-regex fallback, dotted-filename literal
matching, prior-recall exclusion, drill-down (``#N:path`` / ``#N:file`` /
``#N:text``), the touched-mode file aggregation, the 12-hex ledger-id path,
the JSON envelope, the character budget, and the out-of-range page message.

Fixtures use the Open WebUI Chat Completions shape, including at least one
assistant top-level ``tool_calls`` and its paired ``role: "tool"`` result.
"""

from __future__ import annotations

import json

from open_webui_blackhole.ledger import LedgerEntry
from open_webui_blackhole.search import (
    BM25_B,
    BM25_DELTA,
    BM25_K,
    BM25_RELATIVE_FLOOR,
    PAGE_SIZE,
    SEARCH_RESULT_CAP,
    SearchRequest,
    index_entries,
    render_search_page,
    resolve_drill_down,
    resolve_ledger_id,
    search_entries,
)

# ── Fixtures (Open WebUI shape) ──────────────────────────────────────────────


def _call(call_id: str, name: str, args: dict) -> dict:
    """One Open WebUI top-level tool call with a JSON-string ``arguments``."""
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


# #0 user — matches "login" only (weak; dropped by the multi-term floor)
# #1 assistant — a read (not content-bearing) of src/other.py
# #2 tool result (paired to #1) — matches "auth"
# #3 assistant — writes src/auth.py with content (matches "login" + "auth")
# #4 user — literal "[broken"
# #5 assistant — a blackhole_recall call (excluded from search)
# #6 tool result — paired to #5 (excluded from search)
# #7 user — dotted filename "observer.ts"
# #8 user — weak single-term match (dropped by the floor)
MESSAGES: list[dict] = [
    # #0 user — "login" x1, comparable length to the rest (weak; dropped by the floor)
    {"role": "user", "content": "Debug the login flow in my app. I want to trace how the session token is refreshed and where the session state lives after a successful sign-in on the mobile client."},
    # #1 assistant — a read (not content-bearing) of src/other.py
    {
        "role": "assistant",
        "content": "Let me read the module to understand its structure and the public functions it exposes to the downstream consumers of this particular service before I change anything.",
        "tool_calls": [_call("call_1", "read", {"path": "src/other.py"})],
    },
    # #2 tool result (paired to #1) — "auth" x1
    {"role": "tool", "tool_call_id": "call_1",
     "content": "module content: verify the password, then check the credentials before the auth module validates the incoming tokens for this particular endpoint and session."},
    # #3 assistant — writes src/auth.py with high frequency of "login" + "auth"
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            _call(
                "call_3",
                "write",
                {
                    "path": "src/auth.py",
                    "content": "login():login();login();login();login();login()\n"
                    "auth():auth();auth();auth();auth();auth()\n"
                    "verify(login,auth):session(login,auth,login,auth)\n"
                    "check(login,auth,login,auth):token(auth,auth,login)",
                },
            )
        ],
    },
    # #4 user — literal "[broken"
    {"role": "user", "content": "The stack shows [broken here and the traceback points to an unexpected exception raised inside the request handler that needs a closer look and a proper fix today."},
    # #5 assistant — a blackhole_recall call (excluded from search)
    {
        "role": "assistant",
        "content": "Recalling prior context on this exact question before I answer, so I can build on what was already discussed earlier in this conversation and avoid repeating myself again.",
        "tool_calls": [
            _call("call_recall", "blackhole_recall", {"query": "secret_recall_marker"})
        ],
    },
    # #6 tool result — paired to #5 (excluded from search)
    {"role": "tool", "tool_call_id": "call_recall",
     "content": "secret_recall_marker result body returned by a previous blackhole_recall invocation in this same conversation thread, kept here for the record and traceability."},
    # #7 user — dotted filename "observer.ts"
    {"role": "user", "content": "I updated observer.ts today to add a new listener for the data stream changes and to handle the edge cases in the emission and replay logic of the reactive pipeline."},
    # #8 user — weak single-term match (dropped by the floor)
    {"role": "user", "content": "a quick note about the login form — I forgot to wire up the submit handler, so the form validation is not triggering on the button click the way it used to before the refactor. I have been meaning to clean this up since the last sprint, and the related CSS classes for the error states are also out of date, so while I am in there I would like to refresh the styling, update the accessibility attributes, and make sure the confirmation dialog shows the right wording for both successful and failed submissions before we cut the next release."},
]

ENTRIES = index_entries(MESSAGES, "chat-1")

# A ledger with one observation whose 12-hex id resolves to source entries #2/#3.
LEDGER = [
    LedgerEntry(
        id="012345abcdef",
        chat_id="chat-1",
        user_id="u1",
        kind="observation",
        text="The auth module was rewritten to use verify(login, auth).",
        source_entries=("#2", "#3"),
        created_at=1000.0,
    ),
]


# ── Constants ────────────────────────────────────────────────────────────────


def test_constants_pinned():
    assert PAGE_SIZE == 5
    assert SEARCH_RESULT_CAP == 50
    assert BM25_RELATIVE_FLOOR == 0.2
    assert BM25_K == 1.2
    assert BM25_B == 0.75
    assert BM25_DELTA == 0.5


# ── Indexing ─────────────────────────────────────────────────────────────────


def test_index_entries_preserves_global_indices_and_chat():
    entries = index_entries(MESSAGES, "chat-1")
    assert [e.index for e in entries] == list(range(len(MESSAGES)))
    assert all(e.chat_id == "chat-1" for e in entries)
    # Entry #3 is the assistant write to src/auth.py.
    assert "src/auth.py" in entries[3].files
    # Entry #1 is a read (not content-bearing) so it carries no files.
    assert entries[1].files == ()


# ── BM25+ ranking ────────────────────────────────────────────────────────────


def test_bm25_plus_constants_and_ranking():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("login auth"))
    assert page.results[0].index == 3
    assert page.results[0].match_count == 2


def test_multi_term_relative_floor_drops_weak_matches():
    # "login auth" is a two-term query, so the 0.2 relative floor applies.
    # The long, weak single-term entry #8 (one "login", many words) falls
    # below 0.2 * top score and is dropped, while the shorter #0 and #2 survive.
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("login auth"))
    assert [hit.index for hit in page.results] == [3, 2, 0]


# ── Safe regex fallback ──────────────────────────────────────────────────────


def test_invalid_regex_falls_back_to_literal():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("[broken"))
    assert [hit.index for hit in page.results] == [4]


def test_dotted_filenames_match_as_literals():
    # "observer.ts" has no regex operator, so the dot is literal: it matches
    # "observer.ts" and would never match "observerXts".
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("observer.ts"))
    assert [hit.index for hit in page.results] == [7]


# ── Prior-recall exclusion ───────────────────────────────────────────────────


def test_prior_recall_exclusion():
    # Both the blackhole_recall call's arguments (#5) and its paired tool
    # result (#6) are excluded, so "secret_recall_marker" matches nothing.
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("secret_recall_marker"))
    assert page.results == ()


def test_scope_all_excludes_ancestor_chat_recall_results():
    """An ancestor chat's blackhole_recall tool result is excluded under scope=all.

    The exclusion must key off the per-entry ``tool_name`` (resolved during
    indexing against that chat's own ``id_names``), not a map rebuilt from the
    current chat's messages — which would leave an ancestor's recall result
    unpaired (name ``""``) and searchable.
    """
    # c0: ancestor chat with a blackhole_recall call and its paired result.
    c0_messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call("call_r", "blackhole_recall", {"query": "zebracorn"})],
        },
        {
            "role": "tool",
            "tool_call_id": "call_r",
            "content": "zebracorn unique content returned by an ancestor chat recall",
        },
    ]
    c0_entries = index_entries(c0_messages, "c0")

    # c1: the current chat (no recall results of its own).
    c1_messages = [{"role": "user", "content": "Hello"}]
    c1_entries = index_entries(c1_messages, "c1")

    all_entries = c0_entries + c1_entries
    page = search_entries(all_entries, c1_messages, SearchRequest("zebracorn", scope="all"))
    assert page.results == ()


def test_tool_call_ids_are_paired_per_chat():
    """Tool call ids are paired per chat, not merged across chats.

    Both chats reuse the same ``call_1`` id; in c0 it names ``blackhole_recall``
    (so its paired result is excluded) and in c1 it names ``edit_file`` (so its
    paired result is searchable). A merged ``id_names`` map would give both
    results the same name; the per-entry ``tool_name`` keeps them distinct.
    """
    # c0: call_1 names blackhole_recall.
    c0_messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call("call_1", "blackhole_recall", {"query": "something"})],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "c0 recall result carrying uniquec0word",
        },
    ]
    c0_entries = index_entries(c0_messages, "c0")

    # c1: call_1 names edit_file.
    c1_messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call("call_1", "edit_file", {"path": "src/test.py", "content": "hello"})],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "c1 edit result carrying uniquec1word",
        },
    ]
    c1_entries = index_entries(c1_messages, "c1")

    all_entries = c0_entries + c1_entries
    page = search_entries(all_entries, c1_messages, SearchRequest("uniquec1word", scope="all"))
    assert len(page.results) == 1
    assert page.results[0].chat_id == "c1"

# ── Drill-down ───────────────────────────────────────────────────────────────


def test_drill_down_path_substring():
    page = resolve_drill_down(ENTRIES, "#3:auth", 48_000)
    assert page.results[0].summary and "src/auth.py" in page.results[0].summary


def test_drill_down_file_keyword():
    page = resolve_drill_down(ENTRIES, "#3:file", 48_000)
    assert page.results[0].summary and "src/auth.py" in page.results[0].summary


def test_drill_down_text_renders_message_body():
    page = resolve_drill_down(ENTRIES, "#0:text", 48_000)
    assert page.results[0].summary and "Debug the login flow" in page.results[0].summary


def test_drill_down_read_only_entry_has_no_content():
    page = resolve_drill_down(ENTRIES, "#1:file", 48_000)
    assert "No file content found in entry #1" in page.results[0].summary


def test_drill_down_out_of_range_index():
    page = resolve_drill_down(ENTRIES, "#99:file", 48_000)
    assert page.results == ()
    assert page.message is not None


# ── Touched mode ─────────────────────────────────────────────────────────────


def test_touched_mode_aggregates_content_bearing_files():
    touched = search_entries(ENTRIES, MESSAGES, SearchRequest("", mode="touched"))
    assert touched.results[0].files == ("src/auth.py",)


# ── Ledger hex id ────────────────────────────────────────────────────────────


def test_ledger_hex_id_returns_source_evidence():
    page = resolve_ledger_id(LEDGER, "012345abcdef", 48_000)
    assert page.results[0].memory_id == "012345abcdef"
    assert page.results[0].source_entries == ("#2", "#3")


def test_ledger_hex_id_case_insensitive():
    page = resolve_ledger_id(LEDGER, "012345ABCDEF", 48_000)
    assert page.results[0].memory_id == "012345abcdef"


def test_ledger_not_found():
    page = resolve_ledger_id(LEDGER, "ffffffffffff", 48_000)
    assert page.results == ()
    assert page.message is not None


# ── Envelope + character budget ──────────────────────────────────────────────


def test_search_page_respects_character_budget():
    rendered = render_search_page(
        search_entries(ENTRIES, MESSAGES, SearchRequest("auth"), char_budget=300)
    )
    assert len(rendered) <= 300
    assert "truncated" in rendered.lower()
    # Must still be valid JSON.
    payload = json.loads(rendered)
    assert payload["truncated"] is True
    assert payload["results"] == []


def test_envelope_keys_and_no_truncation_at_default_budget():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("auth"))
    rendered = render_search_page(page)
    payload = json.loads(rendered)
    for key in ("page", "pages", "total", "results", "truncated"):
        assert key in payload
    assert payload["truncated"] is False
    assert len(payload["results"]) == 2
    # Each result carries the agreed fields.
    first = payload["results"][0]
    for key in ("index", "chat_id", "role", "summary", "snippet", "files"):
        assert key in first
    assert first["chat_id"] == "chat-1"


def test_out_of_range_page_message():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("auth", page=99))
    assert page.results == ()
    assert page.message is not None
    assert "1-1" in page.message


# ── Model-supplied regex guard (ReDoS) ───────────────────────────────────────

import threading  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

import open_webui_blackhole.search as search_module  # noqa: E402

_PATHOLOGICAL = [
    {"role": "user", "content": "a" * 40 + "b"},
    {"role": "assistant", "content": "x" + "a" * 5000},
]


def _run_bounded(fn, seconds: float):
    """Run ``fn`` in a daemon thread; fail (instead of hanging) past ``seconds``."""
    box: dict[str, object] = {}

    def target() -> None:
        box["value"] = fn()

    worker = threading.Thread(target=target, daemon=True)
    started = time.perf_counter()
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"search did not finish within {seconds}s"
    return box["value"], time.perf_counter() - started


@pytest.mark.parametrize("query", ["(a|a)+$", "(.*a){12}x", "(a+)+b auth"])
def test_catastrophic_regex_query_is_time_bounded(query):
    pytest.importorskip("regex")
    entries = index_entries(_PATHOLOGICAL, "c")
    page, elapsed = _run_bounded(
        lambda: search_entries(entries, _PATHOLOGICAL, SearchRequest(query)), 10.0
    )
    assert elapsed < 3.0, elapsed  # the 0.5 s budget plus literal fallback work
    json.loads(render_search_page(page))


def test_regex_queries_still_work_under_the_guard():
    pytest.importorskip("regex")
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("auth|nonexistentzzz"))
    assert page.total > 0
    assert "auth" in render_search_page(page)


def test_without_regex_engine_operator_terms_match_literally(monkeypatch):
    monkeypatch.setattr(search_module, "_REGEX_ENGINE", None)
    entries = index_entries(_PATHOLOGICAL + [{"role": "user", "content": "literal (a|a)+$ here"}], "c")
    page, elapsed = _run_bounded(
        lambda: search_entries(entries, [], SearchRequest("(a|a)+$")), 10.0
    )
    assert elapsed < 3.0, elapsed
    assert [hit.index for hit in page.results] == [2]


def test_exhausted_budget_degrades_pattern_to_literal(monkeypatch):
    pytest.importorskip("regex")
    budget = search_module._RegexBudget(0.0)
    pattern = search_module._compile_term("a+c", budget)
    assert pattern.search("aac") is None  # budget spent: literal "a+c", not the regex
    assert pattern.search("xa+cx") is not None
    assert pattern.degraded


def test_invalid_pattern_falls_back_to_literal_under_both_engines(monkeypatch):
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("[broken"))
    assert [hit.index for hit in page.results] == [4]
    monkeypatch.setattr(search_module, "_REGEX_ENGINE", None)
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("[broken"))
    assert [hit.index for hit in page.results] == [4]


def test_multi_term_query_with_no_matches_returns_empty_page():
    """Regression: two or more terms matching nothing used to raise IndexError
    in the relative-floor step (scored[0] on an empty list)."""
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("qqqzzz wwwyyy"))
    assert page.total == 0
    assert "No matches" in (page.message or "")


def test_regex_budget_is_shared_across_terms_and_spent(monkeypatch):
    """Each regex call is charged against one per-search budget, so many
    patterns cannot each spend a full timeout."""
    pytest.importorskip("regex")
    budget = search_module._RegexBudget(10.0)
    first = search_module._compile_term("a+c", budget)
    second = search_module._compile_term("b+d", budget)
    clock = iter([0.0, 4.0, 4.0, 11.0])
    monkeypatch.setattr(search_module.time, "perf_counter", lambda: next(clock))
    assert first.search("aac") is not None   # charged 4.0 s
    assert budget.remaining == pytest.approx(6.0)
    second.search("bbd")                     # charged 7.0 s, budget now negative
    assert budget.remaining < 0
    assert first.search("aac") is None      # exhausted: literal "a+c" only
    assert first.degraded
