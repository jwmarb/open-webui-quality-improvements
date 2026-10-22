"""Tests for the deterministic compaction core (task 3).

These tests pin the ported algorithms from pi-blackhole:
- ``src/core/normalize.ts``, ``src/core/build-sections.ts``, ``src/core/brief.ts``
- ``src/extract/goals.ts``, ``files.ts``, ``preferences.ts``, ``commits.ts``
plus the spec divergences (section headers, token math, threshold precedence,
stable marker, immutable inputs).
"""

import re

from dataclasses import replace

from open_webui_blackhole.compile import (
    COMPACTION_MARKER,
    compile_values,
    effective_threshold,
    estimate_tokens,
    is_compaction_message,
    normalize_messages,
    section_headers,
)
from open_webui_blackhole.compile.sections import (
    extract_commits,
    extract_files,
    extract_goals,
    extract_preferences,
)
from open_webui_blackhole.config import default_config

# ── Fixtures ─────────────────────────────────────────────────────────────────
#
# FIXTURE_VALUES is shaped so that recompacting the *output* of a first
# compile (marker block + the six preserved tail values) rebuilds the exact
# same block: the first five messages contribute only thinking blocks and
# non-error tool results (neither of which renders into any section), and all
# section-bearing content lives in the last six messages. Source indices are
# session-global, so the "#N" refs are identical on both passes.

FIXTURE_VALUES = [
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Reading the spec."}]},
    {"role": "tool", "content": "def parse(text):\n    return text", "tool_name": "read"},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Writing the parser."}]},
    {"role": "tool", "content": "Wrote 40 bytes", "tool_name": "write"},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Committing."}]},
    {"role": "user", "content": "Build the parser."},
    {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "I'll implement it now."},
            {
                "type": "toolCall",
                "name": "write",
                "arguments": {"path": "src/parser_new.py", "content": "def parse(text):\n    return text.strip()"},
            },
        ],
    },
    {"role": "tool", "content": "Wrote 40 bytes to src/parser_new.py", "tool_name": "write"},
    {
        "role": "assistant",
        "content": [
            {"type": "toolCall", "name": "bash", "arguments": {"command": "git commit -m 'Add parser'"}},
        ],
    },
    {"role": "tool", "content": "[main ab12cd34] Add parser\n 1 file changed, 2 insertions(+)", "tool_name": "bash"},
    {"role": "user", "content": "Now also add tests for the edge cases.\nPlease always use tabs in this project."},
]

TOOL_CALL_SHAPE_FIXTURES = [
    {"role": "assistant", "content": "Reading the file now."},
    {
        "role": "assistant",
        "content": [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {"id": "call_1", "function": {"name": "read_file", "arguments": '{"path": "src/a.ts"}'}},
                ],
            },
        ],
    },
    {"role": "tool", "content": "file contents", "tool_name": "read_file"},
    {"role": "system", "content": "You are a helpful assistant."},
]


# A fixture whose preserved tail (last 6 values) ends in a tool-result message.
# This exercises the tail_base anchoring path where the last tail message
# renders no (#N) ref, so the old ref-heuristic would shift indices down.
TOOL_RESULT_TAIL_FIXTURE = [
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Reading the spec."}]},
    {"role": "tool", "content": "def parse(text):\n    return text", "tool_name": "read"},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Writing the parser."}]},
    {"role": "tool", "content": "Wrote 40 bytes", "tool_name": "write"},
    {"role": "assistant", "content": [{"type": "thinking", "thinking": "Committing."}]},
    # ── Last 6 values (the preserved tail) ──
    {"role": "user", "content": "Build the parser."},
    {"role": "assistant", "content": [{"type": "text", "text": "I'll implement it now."}]},
    {"role": "tool", "content": "Wrote 40 bytes to src/parser_new.py", "tool_name": "write"},
    {
        "role": "assistant",
        "content": [
            {"type": "toolCall", "name": "bash", "arguments": {"command": "git commit -m 'Add parser'"}},
        ],
    },
    {"role": "tool", "content": "[main ab12cd34] Add parser\n 1 file changed, 2 insertions(+)", "tool_name": "bash"},
    {"role": "tool", "content": "All tests passed.", "tool_name": "bash"},
]
# ── Spec math ────────────────────────────────────────────────────────────────


def test_effective_threshold_uses_spec_math():
    cfg = replace(default_config().compaction, compact_after_tokens=None)
    assert effective_threshold(cfg, 128_000) == 92_000
    assert estimate_tokens("x" * 17) == 5


def test_effective_threshold_prefers_positive_compact_after_tokens():
    cfg = replace(default_config().compaction, compact_after_tokens=1234)
    assert effective_threshold(cfg, 128_000) == 1234


# ── Pipeline ─────────────────────────────────────────────────────────────────


def test_compile_preserves_six_recent_messages_and_exact_sections():
    result = compile_values(FIXTURE_VALUES, default_config().compaction, force=True)
    assert result.compacted is True
    assert result.values[0]["role"] == "system"
    assert list(section_headers(result.values[0]["content"])) == [
        "GOAL",
        "FILES",
        "DECISIONS",
        "PREFERENCES",
        "BRIEF TRANSCRIPT",
    ]
    assert result.values[-6:] == FIXTURE_VALUES[-6:]


def test_compile_chat_without_assistant_messages():
    values = [{"role": "user", "content": "Build the parser."}]
    result = compile_values(values, default_config().compaction, force=True)
    assert "[GOAL]\n- Build the parser. (#0)" in result.block
    assert "[assistant]" not in result.block


def test_normalize_defensively_handles_tool_call_shapes():
    blocks = normalize_messages(TOOL_CALL_SHAPE_FIXTURES)
    assert [block.kind for block in blocks] == [
        "assistant",
        "tool_call",
        "tool_result",
        "system",
    ]
    assert all("{" not in block.text for block in blocks if block.kind == "assistant")


def test_recompaction_uses_raw_values_instead_of_compacting_marker():
    first = compile_values(FIXTURE_VALUES, default_config().compaction, force=True)
    second = compile_values(first.values, default_config().compaction, force=True)
    assert second.block.count("OPEN_WEBUI_BLACKHOLE_COMPACTION_V1") == 1
    assert second.block == first.block


def test_compile_does_not_mutate_input_values():
    values = [dict(message) for message in FIXTURE_VALUES]
    snapshot = [dict(message) for message in values]
    compile_values(values, default_config().compaction, force=True)
    assert values == snapshot


def test_compile_below_threshold_is_not_compacted():
    values = [{"role": "user", "content": "hi"}]
    result = compile_values(values, default_config().compaction)
    assert result.compacted is False
    assert result.values == values
    assert result.block == ""


def test_is_compaction_message_detects_marker():
    result = compile_values(FIXTURE_VALUES, default_config().compaction, force=True)
    assert is_compaction_message(result.values[0]) is True
    assert is_compaction_message(FIXTURE_VALUES[0]) is False
    assert is_compaction_message({"role": "system", "content": f"prefix {COMPACTION_MARKER} suffix"}) is True


# ── Extract fixtures pinning upstream regex behavior ─────────────────────────


def test_extract_goals_pins_scope_change_fixture():
    blocks = normalize_messages(
        [
            {"role": "user", "content": "Build the parser."},
            {"role": "user", "content": "Actually, switch to writing the docs first."},
        ]
    )
    goals = extract_goals(blocks)
    assert goals == [
        "Build the parser. (#0)",
        "[Scope change] (#1)",
        "Actually, switch to writing the docs first. (#1)",
    ]


def test_extract_goals_pins_noise_and_non_goal_rejection():
    blocks = normalize_messages(
        [
            {"role": "user", "content": "ok"},
            {"role": "user", "content": "/src/main.ts"},
            {"role": "user", "content": "Build the parser."},
        ]
    )
    assert extract_goals(blocks) == ["Build the parser. (#2)"]


def test_extract_files_pins_quoted_path_with_line_suffix():
    blocks = normalize_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "toolCall",
                        "name": "edit",
                        "arguments": {"path": "'src/a.ts':10-40"},
                    },
                ],
            },
        ]
    )
    activity = extract_files(blocks)
    assert activity.modified == {"src/a.ts"}
    assert activity.read == set()
    assert activity.created == set()


def test_extract_preferences_pins_cjk_fixture():
    blocks = normalize_messages(
        [
            {"role": "user", "content": "以后必须用 pnpm"},
            {"role": "user", "content": "以后怎么提交代码？"},
        ]
    )
    assert extract_preferences(blocks) == ["以后必须用 pnpm"]


def test_extract_commits_pins_successful_git_commit():
    blocks = normalize_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "toolCall", "name": "bash", "arguments": {"command": "git commit -m 'Add parser'"}},
                ],
            },
            {"role": "tool", "content": "[main ab12cd34] Add parser\n 1 file changed, 2 insertions(+)", "tool_name": "bash"},
        ]
    )
    commits = extract_commits(blocks)
    assert [(c.hash, c.message, c.source_index) for c in commits] == [("ab12cd34", "Add parser", 0)]


def test_extract_commits_pins_nothing_to_commit():
    blocks = normalize_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "toolCall", "name": "bash", "arguments": {"command": "git commit -m 'Wip'"}},
                ],
            },
            {"role": "tool", "content": "nothing to commit, working tree clean", "tool_name": "bash"},
        ]
    )
    assert extract_commits(blocks) == []



def test_recompaction_anchors_tail_ending_in_tool_result():
    values = TOOL_RESULT_TAIL_FIXTURE
    first = compile_values(values, default_config().compaction, force=True)
    second = compile_values(first.values, default_config().compaction, force=True)
    refs = [int(m) for m in re.findall(r"\(#(\d+)\)", second.block)]
    assert refs, "expected at least one (#N) ref in the re-compacted block"
    assert all(r in range(len(values) - 6, len(values)) for r in refs), (
        f"refs {refs} outside expected range {range(len(values) - 6, len(values))}"
    )
    first_tb = re.search(r"tail_base=(\d+)", first.block)
    second_tb = re.search(r"tail_base=(\d+)", second.block)
    assert first_tb is not None, "first block missing tail_base"
    assert second_tb is not None, "second block missing tail_base"
    assert first_tb.group(1) == second_tb.group(1), (
        f"tail_base mismatch: first={first_tb.group(1)} second={second_tb.group(1)}"
    )


def test_compaction_block_records_tail_base():
    values = FIXTURE_VALUES
    assert len(values) > 6
    first = compile_values(values, default_config().compaction, force=True)
    expected = f"OPEN_WEBUI_BLACKHOLE_COMPACTION_V1 tail_base={len(values) - 6}"
    assert first.block.splitlines()[0] == expected, (
        f"first line {first.block.splitlines()[0]!r} != {expected!r}"
    )


# ── Open WebUI inlet shape (task 3b) ─────────────────────────────────────────
#
# Open WebUI's Filter inlet receives ``body["messages"]`` in the OpenAI Chat
# Completions shape: an optional leading system message, assistant messages
# carrying a TOP-LEVEL ``tool_calls`` key (``content`` is often ""), and tool
# results that carry only ``tool_call_id``.

OWUI_INLET_FIXTURE = [
    {"role": "system", "content": "You are a careful coding assistant."},
    {"role": "user", "content": "Fix the login bug in src/auth.py"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_1", "type": "function",
         "function": {"name": "edit_file", "arguments": "{\"path\": \"src/auth.py\"}"}}]},
    {"role": "tool", "tool_call_id": "call_1", "content": "edited src/auth.py"},
    {"role": "assistant", "content": "Fixed the session check."},
    {"role": "user", "content": "thanks"},
    {"role": "assistant", "content": "np"},
    {"role": "user", "content": "one more"},
    {"role": "assistant", "content": "sure"},
]


# A 10-message fixture whose plain last-6 boundary lands on a role: "tool"
# message (index 4), so the tail must extend one message backward to include
# the assistant tool call that result belongs to.
ORPHAN_TOOL_TAIL_FIXTURE = [
    {"role": "user", "content": "Build the thing."},
    {"role": "assistant", "content": "Starting."},
    {"role": "user", "content": "And test it."},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_x", "type": "function",
         "function": {"name": "bash", "arguments": "{\"command\": \"pytest\"}"}}]},
    {"role": "tool", "tool_call_id": "call_x", "content": "3 passed"},
    {"role": "assistant", "content": "Tests pass."},
    {"role": "user", "content": "Ship it."},
    {"role": "assistant", "content": "Shipping now."},
    {"role": "user", "content": "thanks!"},
    {"role": "assistant", "content": "Done."},
]


def test_normalize_reads_top_level_tool_calls_and_pairs_tool_results():
    blocks = normalize_messages(OWUI_INLET_FIXTURE)
    tool_calls = [block for block in blocks if block.kind == "tool_call"]
    assert len(tool_calls) == 1
    assert tool_calls[0].name == "edit_file"
    assert tool_calls[0].args == {"path": "src/auth.py"}
    results = [block for block in blocks if block.kind == "tool_result"]
    assert len(results) == 1
    assert results[0].name == "edit_file"


def test_compile_owui_inlet_shape_keeps_system_prompt_and_files():
    result = compile_values(OWUI_INLET_FIXTURE, default_config().compaction, force=True)
    assert result.values[0] == OWUI_INLET_FIXTURE[0]
    assert is_compaction_message(result.values[1]) is True
    block = result.values[1]["content"]
    assert isinstance(block, str)
    assert "src/auth.py" in block
    for i, msg in enumerate(result.values):
        if msg.get("role") == "tool":
            prev = result.values[i - 1]
            assert prev.get("role") == "assistant", (
                f"orphaned tool result at position {i}: {msg!r}"
            )
            assert isinstance(prev.get("tool_calls"), list) and prev["tool_calls"], (
                f"preceding assistant message has no tool_calls: {prev!r}"
            )


def test_tail_never_starts_with_orphan_tool_result():
    result = compile_values(ORPHAN_TOOL_TAIL_FIXTURE, default_config().compaction, force=True)
    block_idx = next(i for i, msg in enumerate(result.values) if is_compaction_message(msg))
    first_tail = result.values[block_idx + 1]
    assert first_tail.get("role") != "tool"
    tail_base = re.search(r"tail_base=(\d+)", result.block)
    assert tail_base is not None
    assert tail_base.group(1) == "3", (
        "tail_base must be the source index of the extended tail's first message"
    )


def test_source_indices_exclude_leading_system_messages():
    result = compile_values(OWUI_INLET_FIXTURE, default_config().compaction, force=True)
    assert "Fix the login bug in src/auth.py (#0)" in result.block


def test_recall_note_names_blackhole_recall():
    result = compile_values(OWUI_INLET_FIXTURE, default_config().compaction, force=True)
    assert "`blackhole_recall`" in result.block
    assert "`recall`" not in result.block
