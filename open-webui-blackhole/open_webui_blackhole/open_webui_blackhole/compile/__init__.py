"""Deterministic compaction core (Task 3 of the pi-blackhole port).

Public API:

- ``compile_values`` — the pipeline entry point (spec divergences applied).
- ``estimate_tokens`` / ``effective_threshold`` — spec token math.
- ``is_compaction_message`` / ``section_headers`` — marker & header helpers.
- ``COMPACTION_MARKER`` / ``SECTION_HEADERS`` — the stable constants.
- The building blocks (normalize, sections, brief) for reuse and testing.
"""

from __future__ import annotations

from open_webui_blackhole.compile.brief import (
    RECALL_NOTE,
    BriefLine,
    build_brief_sections,
    cap_brief,
    format_summary,
    stringify_brief,
    wrap_long_lines,
)
from open_webui_blackhole.compile.normalize import NormalizedBlock, normalize_messages, text_of
from open_webui_blackhole.compile.pipeline import (
    COMPACTION_MARKER,
    SECTION_HEADERS,
    CompiledView,
    compile_values,
    effective_threshold,
    estimate_tokens,
    is_compaction_message,
    section_headers,
)
from open_webui_blackhole.compile.sections import (
    BuildSectionsInput,
    CommitInfo,
    FileActivity,
    FileOps,
    FilesTouchedEntry,
    SectionData,
    build_sections,
    collect_files_touched,
    dedup_preferences_against_goals,
    extract_commits,
    extract_files,
    extract_goals,
    extract_preferences,
    filter_noise,
    format_commits,
    format_file_list,
)

__all__ = [
    "COMPACTION_MARKER",
    "SECTION_HEADERS",
    "RECALL_NOTE",
    "BriefLine",
    "BuildSectionsInput",
    "CommitInfo",
    "CompiledView",
    "FileActivity",
    "FileOps",
    "FilesTouchedEntry",
    "NormalizedBlock",
    "SectionData",
    "build_brief_sections",
    "build_sections",
    "cap_brief",
    "collect_files_touched",
    "compile_values",
    "dedup_preferences_against_goals",
    "effective_threshold",
    "estimate_tokens",
    "extract_commits",
    "extract_files",
    "extract_goals",
    "extract_preferences",
    "filter_noise",
    "format_commits",
    "format_file_list",
    "format_summary",
    "is_compaction_message",
    "normalize_messages",
    "section_headers",
    "stringify_brief",
    "text_of",
    "wrap_long_lines",
]
