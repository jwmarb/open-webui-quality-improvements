"""Message normalization — converts raw messages to a ``NormalizedBlock`` tuple.

Ported from pi-blackhole ``src/core/normalize.ts`` together with the
``src/core/content.ts`` text helpers it depends on (``textOf``,
``nonEmptyLines``) and ``src/core/sanitize.ts``.

Port divergences (spec wins):
- Messages are plain ``Mapping[str, object]`` dicts (Open WebUI chat values),
  not pi-ai ``Message`` objects.
- A ``system`` block kind is added: upstream returns ``[]`` for unknown roles,
  but the ported pipeline must preserve system messages (the compaction block
  itself is a system message that must be detected on re-compaction).
- Assistant content parts defensively accept both the pi shape
  (``{"type": "toolCall", ...}``) and the Open WebUI shape
  (``{"type": "tool_calls", "tool_calls": [...]}`` with JSON-string
  ``arguments``), so tool-call dicts never leak into assistant text.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Mapping, Sequence

__all__ = [
    "NormalizedBlock",
    "clip",
    "clip_sentence",
    "first_line",
    "non_empty_lines",
    "normalize_messages",
    "sanitize",
    "text_of",
]

# Control characters are the target of these regexes — the escapes are the
# feature, not accidental literals.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def sanitize(text: str) -> str:
    """Normalize newlines and strip ANSI/control characters (upstream sanitize)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _ANSI_RE.sub("", text)
    return _CTRL_RE.sub("", text)


# ── content helpers (upstream core/content.ts) ────────────────────────────────

# CJK pause punctuation — clauses end with these and are NOT followed by
# whitespace. Used by clip's fallback for space-free text. (Sentence-level
# terminators 。！？； are handled by clip_sentence directly; this set adds the
# pause level ，、：.)
_CJK_PAUSE_RE = re.compile(r"[。！？；，、：]")


def _has_cjk(text: str) -> bool:
    return re.search(r"[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\uff00-\uff5e]", text) is not None


def clip(text: str, max_len: int = 200) -> str:
    """Clip text at a word boundary (upstream ``clip``)."""
    if len(text) <= max_len:
        return text
    # Try to cut at a word boundary
    cut = text.rfind(" ", 0, max_len)
    end = cut if cut > max_len * 0.6 else max_len
    # No usable space boundary (CJK text is space-free): fall back to the last
    # CJK pause punctuation in the window instead of a hard character cut
    if end == max_len and _has_cjk(text):
        pause_idx = -1
        for m in _CJK_PAUSE_RE.finditer(text):
            if m.start() < max_len and m.start() >= max_len * 0.6:
                pause_idx = m.start()
        if pause_idx >= 0:
            end = pause_idx + 1
    # Avoid splitting a surrogate pair (defensive — Python strings are
    # code-point based, astral chars never sit on a low surrogate)
    if 0 < end < len(text) and 0xD800 <= ord(text[end - 1]) <= 0xDBFF:
        end -= 1
    return text[:end]


def clip_sentence(text: str, max_len: int = 200) -> str:
    """Clip text to last sentence boundary at or before ``max`` chars.

    Falls back to word boundary (``clip``) if no sentence end is found in the
    acceptable range. Trailing whitespace stripped.
    """
    if len(text) <= max_len:
        return text
    # Sentence boundaries: ASCII terminators require whitespace/EOS after (so
    # "3.14" and "file.ts" never cut); CJK terminators (。！？；) are boundaries
    # wherever they appear. Within [max*0.5, max].
    window = text[:max_len]
    matches = list(re.finditer(r"[.!?](?:\s|$)|[。！？；]", window))
    if matches:
        end = matches[-1].start() + 1  # include the punctuation
        if end >= max_len * 0.5:
            return text[:end]
    return clip(text, max_len)


def non_empty_lines(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.strip()]


def first_line(text: str, max_len: int = 200) -> str:
    return clip(text.split("\n")[0] if text.split("\n") else "", max_len)


def _text_parts(content: object) -> list[str]:
    if content is None:
        return []
    if isinstance(content, str):
        return [content]
    if isinstance(content, Mapping):
        return [content["text"]] if isinstance(content.get("text"), str) else []
    if isinstance(content, Sequence):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping) and part.get("type") == "text" and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return parts
    return []


def text_of(content: object) -> str:
    """Extract textual content from a message ``content`` field (upstream ``textOf``)."""
    return "\n".join(_text_parts(content))


# ── NormalizedBlock ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NormalizedBlock:
    """One normalized unit of conversation content.

    Upstream is a discriminated union of six shapes; the port uses a single
    dataclass so Python callers can pattern-match on ``kind`` with the same
    field access (``block.text``, ``block.name``, ``block.args``, …).
    """

    kind: str
    text: str = ""
    name: str = ""
    args: Mapping[str, object] | None = field(default=None)
    command: str = ""
    output: str = ""
    exit_code: int | None = None
    is_error: bool = False
    redacted: bool = False
    source_index: int | None = None


# ── normalization (upstream core/normalize.ts) ────────────────────────────────


def _as_args(value: object) -> dict[str, object] | None:
    """Coerce tool-call arguments to a dict, parsing JSON strings defensively."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, dict) else None
    return None


def _openai_calls(calls: object) -> list[tuple[str, Mapping[str, object] | None]]:
    """Parse an OpenAI-shape ``tool_calls`` list into (name, args) pairs.

    Each entry is ``{"id", "type", "function": {"name", "arguments"}}``
    (``arguments`` is a JSON string or a mapping); entries without a
    ``function`` object fall back to the entry's own ``name``/``arguments``.
    """
    out: list[tuple[str, Mapping[str, object] | None]] = []
    if not isinstance(calls, Sequence):
        return out
    for call in calls:
        if not isinstance(call, Mapping):
            continue
        function = call.get("function")
        if isinstance(function, Mapping):
            name = function.get("name")
            out.append(
                (name if isinstance(name, str) else "", _as_args(function.get("arguments")))
            )
        else:
            name = call.get("name")
            out.append((name if isinstance(name, str) else "", _as_args(call.get("arguments"))))
    return out


def _tool_call_parts(content: object) -> list[tuple[str, Mapping[str, object] | None]]:
    """Yield (name, args) for every tool call hidden in assistant content.

    Accepts the pi shape (``{"type": "toolCall", "name", "arguments"}``) and
    the Open WebUI shape (``{"type": "tool_calls", "tool_calls":
    [{"id", "function": {"name", "arguments"}}]}``).
    """
    out: list[tuple[str, Mapping[str, object] | None]] = []
    if not isinstance(content, Sequence):
        return out
    for part in content:
        if not isinstance(part, Mapping):
            continue
        part_type = part.get("type")
        if part_type in ("toolCall", "tool_call"):
            name = part.get("name")
            out.append((name if isinstance(name, str) else "", _as_args(part.get("arguments"))))
        elif part_type == "tool_calls":
            out.extend(_openai_calls(part.get("tool_calls")))
    return out


def _assistant_tool_call_ids(msg: Mapping[str, object]) -> list[tuple[str, str]]:
    """(call_id, name) pairs from an assistant message's tool calls.

    Covers the top-level ``tool_calls`` key and the content-part
    ``tool_calls`` shape, so tool results that only carry a ``tool_call_id``
    can be paired with the name of the call they answer.
    """
    lists: list[object] = [msg.get("tool_calls")]
    content = msg.get("content")
    if isinstance(content, Sequence):
        for part in content:
            if isinstance(part, Mapping) and part.get("type") == "tool_calls":
                lists.append(part.get("tool_calls"))
    pairs: list[tuple[str, str]] = []
    for calls in lists:
        if not isinstance(calls, Sequence):
            continue
        for call in calls:
            if not isinstance(call, Mapping):
                continue
            call_id = call.get("id")
            if not isinstance(call_id, str):
                continue
            function = call.get("function")
            name = function.get("name") if isinstance(function, Mapping) else call.get("name")
            if isinstance(name, str):
                pairs.append((call_id, name))
    return pairs


def _normalize_one(
    msg: Mapping[str, object], msg_index: int | None, id_names: Mapping[str, str]
) -> list[NormalizedBlock]:
    role = msg.get("role")

    if role == "user":
        blocks: list[NormalizedBlock] = []
        text = sanitize(text_of(msg.get("content")))
        if text:
            blocks.append(NormalizedBlock(kind="user", text=text, source_index=msg_index))
        content = msg.get("content")
        if isinstance(content, Sequence):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") == "image":
                    mime = part.get("mimeType")
                    if not isinstance(mime, str):
                        mime = part.get("mime_type")
                    blocks.append(
                        NormalizedBlock(
                            kind="user",
                            text=f"[image: {mime if isinstance(mime, str) else ''}]",
                            source_index=msg_index,
                        )
                    )
        return blocks if blocks else [NormalizedBlock(kind="user", text="", source_index=msg_index)]

    if role == "bashExecution":
        cmd = msg.get("command")
        out = msg.get("output")
        exit_code = msg.get("exitCode")
        return [
            NormalizedBlock(
                kind="bash",
                command=cmd if isinstance(cmd, str) else "",
                output=out if isinstance(out, str) else "",
                exit_code=exit_code if isinstance(exit_code, int) else None,
                source_index=msg_index,
            )
        ]

    if role in ("toolResult", "tool"):
        name = msg.get("toolName")
        if not isinstance(name, str):
            name = msg.get("tool_name")
        if not isinstance(name, str):
            name = msg.get("name")
        if not isinstance(name, str):
            # Open WebUI tool results carry only tool_call_id; pair with the
            # assistant tool call that produced them.
            tool_call_id = msg.get("tool_call_id")
            if isinstance(tool_call_id, str):
                name = id_names.get(tool_call_id)
        is_error = msg.get("isError")
        if not isinstance(is_error, bool):
            is_error = msg.get("is_error")
        return [
            NormalizedBlock(
                kind="tool_result",
                name=name if isinstance(name, str) else "",
                text=sanitize(text_of(msg.get("content"))),
                is_error=is_error if isinstance(is_error, bool) else False,
                source_index=msg_index,
            )
        ]

    if role == "assistant":
        content = msg.get("content")
        if isinstance(content, str):
            blocks = [NormalizedBlock(kind="assistant", text=sanitize(content), source_index=msg_index)]
            for name, args in _openai_calls(msg.get("tool_calls")):
                blocks.append(NormalizedBlock(kind="tool_call", name=name, args=args, source_index=msg_index))
            return blocks

        blocks = []
        for part in content if isinstance(content, Sequence) else []:
            if not isinstance(part, Mapping):
                continue
            part_type = part.get("type")
            if part_type == "text":
                blocks.append(
                    NormalizedBlock(
                        kind="assistant",
                        text=sanitize(part["text"] if isinstance(part.get("text"), str) else ""),
                        source_index=msg_index,
                    )
                )
            elif part_type == "thinking":
                blocks.append(
                    NormalizedBlock(
                        kind="thinking",
                        text=sanitize(part["thinking"] if isinstance(part.get("thinking"), str) else ""),
                        redacted=part.get("redacted") is True,
                        source_index=msg_index,
                    )
                )
        for name, args in _tool_call_parts(content):
            blocks.append(NormalizedBlock(kind="tool_call", name=name, args=args, source_index=msg_index))
        # Open WebUI shape: tool_calls is a top-level key of the message and
        # content is often "" — emit text blocks first, then tool_call blocks.
        for name, args in _openai_calls(msg.get("tool_calls")):
            blocks.append(NormalizedBlock(kind="tool_call", name=name, args=args, source_index=msg_index))
        return blocks

    if role == "system":
        # Port addition: upstream returns [] for system; the ported pipeline
        # must keep system messages so the compaction block is detectable.
        return [NormalizedBlock(kind="system", text=sanitize(text_of(msg.get("content"))), source_index=msg_index)]

    return []


def normalize_messages(
    values: Sequence[Mapping[str, object]],
    source_indices: Sequence[int | None] | None = None,
) -> tuple[NormalizedBlock, ...]:
    """Normalize messages to blocks (upstream ``normalize``).

    ``source_indices``, when provided, supplies the session-global ``#N`` index
    per input position. A missing entry yields ``source_index=None``, which
    downstream renderers display as no ref — never a window-relative number.
    Omitted entirely, the legacy positional behavior is preserved.

    Tool results that only carry a ``tool_call_id`` are paired with the name
    of the matching assistant tool call (top-level ``tool_calls`` or the
    content-part shape); an explicit ``toolName`` / ``tool_name`` / ``name``
    field always wins.
    """
    id_names: dict[str, str] = {}
    for msg in values:
        if isinstance(msg, Mapping) and msg.get("role") == "assistant":
            for call_id, name in _assistant_tool_call_ids(msg):
                id_names.setdefault(call_id, name)
    blocks: list[NormalizedBlock] = []
    for i, msg in enumerate(values):
        if not isinstance(msg, Mapping):
            continue
        blocks.extend(_normalize_one(msg, source_indices[i] if source_indices is not None else i, id_names))
    return tuple(blocks)
