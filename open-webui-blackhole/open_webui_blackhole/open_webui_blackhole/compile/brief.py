"""Brief transcript building and summary formatting.

Ported from pi-blackhole ``src/core/brief.ts`` (``buildBriefSections``,
``stringifyBrief``) and ``src/core/format.ts`` (``section``, ``capBrief``,
``wrapLongLines``, ``RECALL_NOTE``, ``formatSummary``).

Port divergences (spec wins):
- Section headers are exactly ``GOAL``, ``FILES``, ``DECISIONS``,
  ``PREFERENCES``, ``BRIEF TRANSCRIPT`` — upstream's ``Session Goal`` /
  ``Files And Changes`` / ``Commits`` / ``Outstanding Context`` /
  ``User Preferences`` names are replaced, and the brief transcript is
  rendered under an explicit ``[BRIEF TRANSCRIPT]`` header. Upstream's
  ``outstandingContext`` section is not rendered (it is still computed by
  ``build_sections`` for fidelity).
- ``wrap_long_lines`` ports the structural behavior of the upstream
  TUI-dependent ``wrapTextWithAnsi`` (120-char word wrap with continuation
  indent) without ANSI handling.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping

from open_webui_blackhole.compile.normalize import NormalizedBlock, first_line

if TYPE_CHECKING:
    from open_webui_blackhole.compile.sections import SectionData
__all__ = [
    "RECALL_NOTE",
    "BriefLine",
    "cap_brief",
    "compile_brief",
    "format_summary",
    "build_brief_sections",
    "stringify_brief",
    "wrap_long_lines",
]


TRUNCATE_USER = 256
TRUNCATE_ASSISTANT = 200

# Strip common self-reflective assistant prefixes that carry no semantic info.
# Conservative list: only removes the leading filler, preserves the actual content.
_SELF_TALK_PREFIX_RE = re.compile(r"^\s*(?:hmm|wait|actually|oh|okay|ok|well|so)[,.!\s-]+", re.IGNORECASE)

# ── noise filtering ──


def _is_noise_user(text: str) -> bool:
    return not text.strip()


# ── truncation ──

# Common stop words — don't count toward budget
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "could",
        "should",
        "may",
        "might",
        "shall",
        "can",
        "need",
        "must",
        "to",
        "of",
        "in",
        "for",
        "on",
        "with",
        "at",
        "by",
        "from",
        "as",
        "into",
        "through",
        "during",
        "before",
        "after",
        "above",
        "below",
        "between",
        "under",
        "over",
        "and",
        "but",
        "or",
        "nor",
        "not",
        "so",
        "yet",
        "both",
        "either",
        "neither",
        "each",
        "every",
        "all",
        "any",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "no",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "i",
        "me",
        "my",
        "we",
        "our",
        "you",
        "your",
        "he",
        "him",
        "his",
        "she",
        "her",
        "they",
        "them",
        "their",
        "who",
        "which",
        "what",
        "if",
        "then",
        "than",
        "when",
        "where",
        "how",
        "just",
        "also",
    }
)

# Unicode-aware "word" test — port of /[\p{L}\p{N}]/u
_WORD_RE = re.compile(r"[\w]", re.UNICODE)


def _word_segments(text: str) -> list[tuple[str, int, bool]]:
    """Whitespace-delimited word segments (index, segment, is_word_like).

    Port of ``segment.ts`` — Python has no Intl.Segmenter, so the upstream
    fallback path (split on whitespace runs, keep separators as segments) is
    the one used here.
    """
    parts: list[tuple[str, int, bool]] = []
    idx = 0
    for part in re.split(r"(\s+)", text):
        if not part:
            continue
        parts.append((part, idx, bool(re.search(r"\S", part))))
        idx += len(part)
    return parts


def _is_word_segment(segment: str, is_word_like: bool) -> bool:
    return is_word_like or bool(_WORD_RE.search(segment))


def _truncate_tokens(text: str, limit: int) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    count = 0
    last_end = 0
    for seg, index, is_word_like in _word_segments(flat):
        if _is_word_segment(seg, is_word_like) and seg.lower() not in _STOP_WORDS:
            count += 1
            if count > limit:
                return flat[:last_end].rstrip() + "...(truncated)"
        last_end = index + len(seg)
    return flat


# ── bash command compression ──

BASH_CAP = 120
# Only strip pure-formatting pipe tails (head/tail for truncation, sort/wc/column for display).
# awk/python3/node/bun are data-processing commands — their output carries semantic meaning.
_PIPE_TAIL_RE = re.compile(r"\s*\|\s*(?:head|tail|sort|wc|column|tr|cut|uniq)(?:\s[^|]*)?$")


def _compress_bash(raw: str) -> str:
    """Semantic compression: strip cd prefix, pipe tail formatting, cap length."""
    # Flatten multi-line: join lines with semicolons
    cmd = "; ".join(line.strip() for line in raw.split("\n") if line.strip())
    # Strip cd <path> && prefix
    cmd = re.sub(r"^cd\s+\S+\s*&&\s*", "", cmd)
    # Strip pipe tail formatting commands (up to 10 iterations, stop when stable)
    for _ in range(10):
        stripped = _PIPE_TAIL_RE.sub("", cmd)
        if stripped == cmd:
            break
        cmd = stripped
    if len(cmd) > BASH_CAP:
        # Cut at word boundary to avoid mid-word truncation
        cut = cmd.rfind(" ", 0, BASH_CAP - 1)
        end = cut if cut > BASH_CAP * 0.6 else BASH_CAP - 3
        return cmd[:end].rstrip() + "..."
    return cmd


# ── tool summary ──

_TOOL_SUMMARY_FIELDS: dict[str, str] = {
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "read": "path",
    "edit": "path",
    "write": "path",
    "Glob": "pattern",
    "Grep": "pattern",
}

_PATH_KEYS = ("path", "file_path", "filePath", "file")


def _extract_path(args: Mapping[str, object] | None) -> str | None:
    """Port of ``tool-args.ts`` ``extractPath``."""
    if not args:
        return None
    for key in _PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str):
            return value
    return None


def _tool_one_liner(name: str, args: Mapping[str, object] | None) -> str:
    args = args or {}
    field_name = _TOOL_SUMMARY_FIELDS.get(name)
    if field_name:
        field_value = args.get(field_name)
        if isinstance(field_value, str):
            return f'* {name} "{field_value}"'
    path = _extract_path(args)
    if path:
        return f'* {name} "{path}"'
    if name in ("bash", "Bash"):
        raw = args.get("command")
        if not isinstance(raw, str):
            raw = args.get("description")
        cmd = _compress_bash(raw if isinstance(raw, str) else "")
        return f'* {name} "{cmd}"'
    query = args.get("query")
    if isinstance(query, str):
        return f'* {name} "{first_line(query, 60)}"'
    return f"* {name}"


@dataclass
class BriefLine:
    """A brief section: header like ``[user]`` plus its content lines."""

    header: str
    lines: list[str]


# ── section building ──


def _collapse_skill_text(text: str) -> str:
    """Port of ``skill-collapse.ts`` ``collapseSkillText``."""
    return re.sub(r'<skill\s+name="([^"]+)"[^>]*>[\s\S]*?(?:</skill>|$)', lambda m: f"[skill: {m.group(1)}]", text)


def build_brief_sections(blocks: tuple[NormalizedBlock, ...]) -> list[BriefLine]:
    """Build BriefLine sections from NormalizedBlocks (upstream ``buildBriefSections``)."""
    sections: list[BriefLine] = []
    last_header = ""

    def push(header: str, line: str) -> None:
        nonlocal last_header
        if header == last_header and sections:
            sections[-1].lines.append(line)
            return
        sections.append(BriefLine(header=header, lines=[line]))
        last_header = header

    for b in blocks:
        if b.kind == "user":
            if _is_noise_user(b.text):
                continue
            text = _truncate_tokens(_collapse_skill_text(b.text), TRUNCATE_USER)
            if text:
                ref = f" (#{b.source_index})" if b.source_index is not None else ""
                push("[user]", text + ref)
            last_header = "[user]"
        elif b.kind == "bash":
            cmd = _compress_bash(b.command)
            ref = f" (#{b.source_index})" if b.source_index is not None else ""
            if cmd:
                push("[user]", f"$ {cmd}{ref}")
            last_header = "[user]"
        elif b.kind == "assistant":
            raw = b.text
            # Strip leading self-talk prefix (up to 2x; assistants sometimes chain "Hmm, actually, ...")
            for _ in range(2):
                stripped = _SELF_TALK_PREFIX_RE.sub("", raw)
                if stripped == raw:
                    break
                raw = stripped
            text = _truncate_tokens(raw, TRUNCATE_ASSISTANT)
            if text:
                ref = f" (#{b.source_index})" if b.source_index is not None else ""
                push("[assistant]", text + ref)
        elif b.kind == "tool_call":
            # Skip malformed tool calls from streaming providers (empty name / fragmented args).
            if not b.name or b.name.strip() == "":
                continue
            ref = f" (#{b.source_index})" if b.source_index is not None else ""
            summary = _tool_one_liner(b.name, b.args) + ref
            push("[assistant]", summary)
        elif b.kind == "tool_result":
            if b.is_error:
                body = first_line(b.text, 150)
                # Drop empty/placeholder error bodies — keep the line only if it carries info.
                if not body or body == "(no output)":
                    continue
                ref = f" (#{b.source_index})" if b.source_index is not None else ""
                header = f"[tool_error] {b.name}{ref}"
                push(header, body)
                last_header = header
        # thinking: skipped (upstream ``case "thinking": break``)

    # Collapse consecutive identical tool lines (same text, different #ref)
    for sec in sections:
        if sec.header != "[assistant]":
            continue
        out: list[str] = []
        for line in sec.lines:
            if not line.startswith("* "):
                out.append(line)
                continue
            ref_m = re.search(r"\(#(\d+)\)$", line)
            ref = ref_m.group(1) if ref_m else ""
            base = line[: -(len(ref) + 3)].rstrip() if ref else line
            last = out[-1] if out else ""
            m = re.match(r"^(.*) \((#[\d, #]+)\) x(\d+)$", last)
            if m and m.group(1) == base:
                out[-1] = f"{base} ({m.group(2)}, #{ref}) x{int(m.group(3)) + 1}"
            elif re.search(r"\(#\d+\)$", last) and re.sub(r"\s*\(#\d+\)$", "", last) == base:
                prev_ref = re.search(r"\(#(\d+)\)$", last)
                out[-1] = f"{base} (#{prev_ref.group(1) if prev_ref else ''}, #{ref}) x2"
            else:
                out.append(line)
        sec.lines = out

    # Cap tool calls per [assistant] turn — keep tail (latest actions tend to
    # be the deciding edits/writes; head is usually exploration noise).
    tool_calls_per_turn = 8
    for sec in sections:
        if sec.header != "[assistant]":
            continue
        tool_idxs = [i for i, l in enumerate(sec.lines) if l.startswith("* ")]
        if len(tool_idxs) <= tool_calls_per_turn:
            continue
        drop_count = len(tool_idxs) - tool_calls_per_turn
        drop_set = set(tool_idxs[:drop_count])
        first_kept_tool_idx = tool_idxs[drop_count]
        next_lines: list[str] = []
        inserted = False
        for i, line in enumerate(sec.lines):
            if i in drop_set:
                continue
            if not inserted and i == first_kept_tool_idx:
                next_lines.append(f"* ({drop_count} earlier tool-call entries omitted)")
                inserted = True
            next_lines.append(line)
        sec.lines = next_lines

    # Collapse consecutive identical [tool_error] sections (same tool, same body).
    # E.g. 20 back-to-back `[tool_error] bash (#N) ... Command aborted` become one
    # `[tool_error] bash (#refs...) x20` entry.
    collapsed_errors: list[BriefLine] = []
    for sec in sections:
        m = re.match(r"^\[tool_error\]\s+(\S+?)(?:\s*\(#(\d+)\))?$", sec.header)
        if not m or len(sec.lines) != 1:
            collapsed_errors.append(sec)
            continue
        tool = m.group(1)
        ref = m.group(2)
        body = sec.lines[0]
        prev = collapsed_errors[-1] if collapsed_errors else None
        prev_match = (
            re.match(r"^\[tool_error\]\s+(\S+?)\s*\(((?:#\d+(?:,\s*)?)+)\)(?:\s*x(\d+))?$", prev.header)
            if prev
            else None
        )
        if prev and prev_match and prev_match.group(1) == tool and len(prev.lines) == 1 and prev.lines[0] == body:
            refs = prev_match.group(2) + (f", #{ref}" if ref else "")
            count = int(prev_match.group(3)) + 1 if prev_match.group(3) else 2
            prev.header = f"[tool_error] {tool} ({refs}) x{count}"
        else:
            collapsed_errors.append(sec)

    return collapsed_errors


def stringify_brief(sections: list[BriefLine]) -> str:
    """Stringify BriefLine sections into text format (upstream ``stringifyBrief``)."""
    # Emit sections -- suppress blank lines between consecutive tool/error summaries
    out: list[str] = []
    for i, sec in enumerate(sections):
        if i > 0:
            prev = sections[i - 1]
            prev_is_tool_like = (
                prev.header == "[assistant]" and all(l.startswith("* ") for l in prev.lines)
            ) or prev.header.startswith("[tool_error]")
            cur_is_tool_like = (
                sec.header == "[assistant]" and all(l.startswith("* ") for l in sec.lines)
            ) or sec.header.startswith("[tool_error]")
            if not (prev_is_tool_like and cur_is_tool_like):
                out.append("")
        out.append(sec.header)
        out.extend(sec.lines)
    return "\n".join(out)


# ── formatting (upstream core/format.ts) ──

BRIEF_MAX_LINES = 120
TUI_SAFE_LINE_CHARS = 120


def cap_brief(text: str) -> str:
    """Keep only the last ``BRIEF_MAX_LINES`` lines, aligned to a section header."""
    lines = text.split("\n")
    if len(lines) <= BRIEF_MAX_LINES:
        return text
    kept = lines[-BRIEF_MAX_LINES:]
    # Find first section header to avoid cutting mid-section
    first_header = next((i for i, l in enumerate(kept) if re.match(r"^\[.+\]", l)), -1)
    if first_header < 0:
        # No header in the kept window — scan for any bracket-delimited anchor
        # (e.g., tool name, inline reference) to avoid starting mid-paragraph.
        any_anchor = next((i for i, l in enumerate(kept) if re.match(r"^\[[^\]]+\]", l)), -1)
        if any_anchor > 0:
            first_header = any_anchor
    clean = kept[first_header:] if first_header > 0 else kept
    omitted = len(lines) - len(clean)
    return f"...({omitted} earlier lines omitted)\n\n" + "\n".join(clean)


def _wrap_line_with_continuation(line: str, max_chars: int) -> list[str]:
    """Wrap one line, preserving list-item continuation indent.

    Port of the upstream ``wrapLineWithAnsi`` structure without ANSI handling:
    detects leading bullets (``-``, ``*``, ``N.``) and indents continuation
    lines to match, so wrapped list items remain visually grouped.
    """
    m = re.match(r"^\s*(?:[-*]\s+|\d+\.\s+)?", line)
    indent = m.group(0) if m else ""
    continuation_indent = " " * min(len(indent), 8) if indent else ""
    # Wrap at reduced width so prepending continuationIndent doesn't exceed maxChars
    safe_max = max_chars - len(continuation_indent) if continuation_indent else max_chars
    if len(line) <= safe_max:
        return [line]
    wrapped: list[str] = []
    rest = line
    while len(rest) > safe_max:
        cut = rest.rfind(" ", 0, safe_max)
        if cut <= 0:
            cut = safe_max
        wrapped.append(rest[:cut])
        rest = rest[cut:].lstrip()
    wrapped.append(rest)
    return [wrapped[0], *[continuation_indent + l for l in wrapped[1:]]]


def wrap_long_lines(text: str, max_chars: int = TUI_SAFE_LINE_CHARS) -> str:
    return "\n".join(
        line for wrapped in (_wrap_line_with_continuation(l, max_chars) for l in text.split("\n")) for line in wrapped
    )


RECALL_NOTE = (
    "The conversation before this point has been compacted into the summary above. "
    "Details not captured here — exact code, error messages, file paths — are only recoverable via `blackhole_recall`. "
    "Use `blackhole_recall` to search the session history. Do not redo work already completed."
)

_SEPARATOR = "\n\n---\n\n"

#: The five canonical block headers, in render order (spec divergence #1).
SECTION_HEADERS = ("GOAL", "FILES", "DECISIONS", "PREFERENCES", "BRIEF TRANSCRIPT")


def _section(title: str, items: list[str]) -> str:
    if not items:
        return ""
    body = "\n".join(f"- {i}" for i in items)
    return f"[{title}]\n{body}"


def format_summary(data: "SectionData") -> str:
    """Render SectionData into the block body (port of upstream ``formatSummary``).

    ``data`` is a ``SectionData`` (sections module) carrying ``session_goal``,
    ``files_and_changes``, ``commits``, ``user_preferences``,
    ``brief_transcript``.
    """
    header_parts = [
        _section("GOAL", data.session_goal),
        _section("FILES", data.files_and_changes),
        _section("DECISIONS", data.commits),
        _section("PREFERENCES", data.user_preferences),
    ]
    header_parts = [p for p in header_parts if p]

    parts: list[str] = []
    if header_parts:
        parts.append("\n\n".join(header_parts))
    if data.brief_transcript:
        parts.append(f"[BRIEF TRANSCRIPT]\n{cap_brief(data.brief_transcript)}")

    if not parts:
        return ""
    return wrap_long_lines(_SEPARATOR.join(parts))


def compile_brief(blocks: tuple[NormalizedBlock, ...]) -> str:
    """Convenience: build sections from blocks and stringify to text."""
    return stringify_brief(build_brief_sections(blocks))
