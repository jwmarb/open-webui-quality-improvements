"""Compaction pipeline — the deterministic compile entry point.

Ports the ``compile()`` orchestration from pi-blackhole ``src/core/summarize.ts``
(normalize → filterNoise → buildSections → formatSummary) with the spec
divergences for open-webui-blackhole:

- Stable compaction marker ``OPEN_WEBUI_BLACKHOLE_COMPACTION_V1`` — the block
  always starts with it on its own line; re-compaction detects the marker on
  the leading system message, drops it, and rebuilds the block from the raw
  values (the preserved tail), so the result keeps exactly one marker.
- ``estimate_tokens`` = ``ceil(chars / 4)`` (spec, not the upstream CJK-aware
  estimator).
- ``effective_threshold`` precedence: a positive ``compact_after_tokens``
  wins; otherwise ``max(1, floor(context_window * compact_after_ratio) -
  compact_reserve_tokens)`` (defaults: 128_000 → 92_000).
- Input values are never mutated; the result is a new list with any
  leading system messages kept verbatim, the system compaction block, and
  the last ``keep_recent_messages`` (6) values preserved unchanged at the
  tail (extended one message backward while the tail would start with a
  ``role: "tool"`` message, so no orphaned tool result leads it).
- On re-compaction the raw values keep their session-global source indices,
  so ``#N`` refs in the rebuilt block are stable across passes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Mapping, Sequence

from open_webui_blackhole.compile.brief import RECALL_NOTE, format_summary
from open_webui_blackhole.compile.normalize import normalize_messages, text_of
from open_webui_blackhole.compile.sections import BuildSectionsInput, build_sections, filter_noise
from open_webui_blackhole.config import CompactionConfig

__all__ = [
    "COMPACTION_MARKER",
    "SECTION_HEADERS",
    "CompiledView",
    "compile_values",
    "effective_threshold",
    "estimate_tokens",
    "is_compaction_message",
    "section_headers",
]

#: Stable compaction marker (spec divergence #4).
COMPACTION_MARKER = "OPEN_WEBUI_BLACKHOLE_COMPACTION_V1"

#: The five canonical block headers, in render order (spec divergence #1).
SECTION_HEADERS = ("GOAL", "FILES", "DECISIONS", "PREFERENCES", "BRIEF TRANSCRIPT")

_SEPARATOR = "\n\n---\n\n"

_HEADER_LINE_RE = re.compile(r"^\[([^\]]+)\]$")


@dataclass(frozen=True)
class CompiledView:
    """Result of a compaction pass.

    ``values`` is a fresh list (input is never mutated): any kept leading
    system messages, the system compaction block, then the preserved recent
    messages unchanged.
    ``block`` is the block text (empty when nothing was compacted).
    """

    values: list[Mapping[str, object]]
    block: str
    compacted: bool


def estimate_tokens(value: str | Sequence[Mapping[str, object]]) -> int:
    """Token estimate: ``ceil(chars / 4)`` (spec divergence #2).

    For a sequence of messages, the per-message estimates are summed.
    """
    if isinstance(value, str):
        return math.ceil(len(value) / 4)
    total = 0
    for msg in value:
        if isinstance(msg, Mapping):
            total += math.ceil(len(text_of(msg.get("content"))) / 4)
    return total


def effective_threshold(config: CompactionConfig, context_window: int) -> int:
    """Compaction trigger threshold (spec divergence #3).

    A positive ``compact_after_tokens`` wins; otherwise
    ``max(1, floor(context_window * compact_after_ratio) -
    compact_reserve_tokens)``.
    """
    if config.compact_after_tokens is not None and config.compact_after_tokens > 0:
        return config.compact_after_tokens
    ratio_threshold = math.floor(context_window * config.compact_after_ratio) - config.compact_reserve_tokens
    return max(1, ratio_threshold)


def is_compaction_message(message: object) -> bool:
    """True when a message carries the stable compaction marker in its content."""
    if not isinstance(message, Mapping):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return COMPACTION_MARKER in content
    if isinstance(content, (list, tuple)):
        return any(isinstance(part, str) and COMPACTION_MARKER in part for part in content)
    return False


def section_headers(content: str) -> list[str]:
    """Extract the canonical block header names from a compaction block.

    Only the five canonical headers (``SECTION_HEADERS``) are recognized, in
    order of first appearance — transcript-internal headers like ``[user]``
    or ``[tool_error]`` are not section headers.
    """
    found: list[str] = []
    for line in content.splitlines():
        m = _HEADER_LINE_RE.match(line.strip())
        if m and m.group(1) in SECTION_HEADERS and m.group(1) not in found:
            found.append(m.group(1))
    return found


def compile_values(
    values: Sequence[Mapping[str, object]],
    config: CompactionConfig,
    context_window: int = 128_000,
    force: bool = False,
) -> CompiledView:
    """Compile chat values into a compaction view (port of upstream ``compile``).

    Never mutates ``values``. Leading ``role: "system"`` messages are split
    off before compaction: a previous compaction block (marker-carrying)
    is dropped and its ``tail_base`` used to re-anchor the raw tail to the
    same session-global indices, so a re-compaction of an unchanged tail
    produces an identical block and keeps exactly one marker occurrence;
    plain leading system messages (e.g. the user's system prompt) are kept
    verbatim at the front of the output and never summarized. Blocks from
    older builds without ``tail_base`` fall back to the ``#N`` ref heuristic.

    Source indices are positions in the remainder after the leading system
    run (0 = the first message after it), unless ``tail_base`` re-anchoring
    applies. The token-threshold estimate still uses the whole input.

    The preserved tail is extended one message backward while it would
    start with a ``role: "tool"`` message, so no orphaned tool result ever
    leads the tail (OpenAI-compatible providers reject a tool message that
    is not preceded by its assistant ``tool_calls``).
    """
    values_list = list(values)
    keep = config.keep_recent_messages

    leading_count = 0
    while (
        leading_count < len(values_list)
        and isinstance(values_list[leading_count], Mapping)
        and values_list[leading_count].get("role") == "system"
    ):
        leading_count += 1
    leading = values_list[:leading_count]
    previous_blocks = [m for m in leading if is_compaction_message(m)]

    if previous_blocks:
        previous_block = text_of(previous_blocks[-1].get("content"))
        tail_base_match = re.search(r"OPEN_WEBUI_BLACKHOLE_COMPACTION_V1 tail_base=(\d+)", previous_block)
        if tail_base_match:
            base = int(tail_base_match.group(1))
        else:
            refs = [int(m) for m in re.findall(r"\(#(\d+)\)", previous_block)]
            highest_ref = max(refs) if refs else 0
            base = highest_ref - keep + 1
            if base < 0:
                base = 0
    else:
        base = 0
    raw = values_list[leading_count:]
    source_indices = list(range(base, base + len(raw)))

    if not force and estimate_tokens(values_list) < effective_threshold(config, context_window):
        return CompiledView(values=values_list, block="", compacted=False)

    blocks = filter_noise(normalize_messages(raw, source_indices))
    data = build_sections(
        BuildSectionsInput(
            blocks=tuple(blocks),
            messages=list(raw),
        )
    )
    summary = format_summary(data)

    recent_start = len(raw) - keep if len(raw) > keep else 0
    # Extend the tail one message backward while it would start with a
    # role: "tool" message and earlier messages remain in raw — the
    # result's assistant tool_calls must ride along in the tail, and
    # tail_base is the source index of the extended tail's first message.
    while recent_start > 0 and isinstance(raw[recent_start], Mapping) and raw[recent_start].get("role") == "tool":
        recent_start -= 1
    recent = raw[recent_start:]
    if recent:
        tail_base = source_indices[recent_start]
    else:
        tail_base = base + len(raw)
    block = f"{COMPACTION_MARKER} tail_base={tail_base}\n\n{summary + _SEPARATOR + RECALL_NOTE}" if summary else f"{COMPACTION_MARKER} tail_base={tail_base}"

    system_message: Mapping[str, object] = {"role": "system", "content": block}
    kept_systems = [m for m in leading if not is_compaction_message(m)]
    return CompiledView(values=[*kept_systems, system_message, *recent], block=block, compacted=True)
