"""Raw-history recall search — the engine behind the ``blackhole_recall`` tool.

Ported from pi-blackhole:

- ``src/core/search-entries.ts`` — ``queryTerms``, safe regex compilation, BM25+
  (``BM25_K``/``BM25_B``/``BM25_DELTA``/``BM25_RELATIVE_FLOOR``/
  ``SEARCH_RESULT_CAP``), line snippets, ``getFileIndicators``,
  ``getTouchedFiles``, and the prior-recall exclusion
  (``RECALL_TOOL_NAME``/``searchableToolCallArgs``/``fullText``).
- ``src/tools/recall.ts`` — ``PAGE_SIZE``, paging + out-of-range page messages,
  the 12-hex memory-id path (``MEMORY_ID_PATTERN``).
- ``src/core/drill-down.ts`` — ``DRILLDOWN_PATTERN``, ``parseDrillDown``,
  ``findContentBearingCalls``, the ``text``/``file`` keywords,
  ``DRILLDOWN_PAGE_LINES``.
- ``src/core/recall-budget.ts`` — ``DEFAULT_RECALL_RESPONSE_MAX_CHARS``.
- ``src/core/render-entries.ts`` — ``renderMessage`` (summary rendering).
- ``src/core/format-recall.ts`` — touched-file output and entry formatting.
- ``src/core/content.ts`` / ``src/core/segment.ts`` — ``textOf``,
  ``isContentBearing``, ``clip``, and the CJK word-count helpers.

Port divergences (spec wins):

- Messages are plain ``Mapping[str, object]`` dicts (Open WebUI Chat
  Completions shape), not pi-ai ``Message`` objects. Task 3's
  ``normalize_messages`` / ``text_of`` / ``collect_files_touched`` are reused —
  no second parser is written here.
- The recall tool is named ``blackhole_recall`` (upstream ``recall``); the
  prior-recall exclusion matches that name case-insensitively.
- Frecency-aware ordering is NOT implemented (upstream has none); results are
  ranked by BM25+ exactly as upstream does.
- ``index_entries`` indexes one chat; ``SearchEntry``/``SearchHit`` carry a
  ``chat_id`` so ``search_entries`` can span several chats (``scope: all``).
- Model-supplied regex terms run under a per-search time budget on the
  third-party ``regex`` engine (shipped by Open WebUI) and degrade to a
  literal match on timeout; without ``regex``, operator-bearing terms match
  literally. Upstream runs them unguarded (a ReDoS exposure once the model
  drives the tool).
"""

from __future__ import annotations

import importlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence

from open_webui_blackhole.compile.normalize import _assistant_tool_call_ids, clip, normalize_messages, text_of
from open_webui_blackhole.ledger import LedgerEntry

__all__ = [
    "BM25_B",
    "BM25_DELTA",
    "BM25_K",
    "BM25_RELATIVE_FLOOR",
    "DEFAULT_RECALL_RESPONSE_MAX_CHARS",
    "PAGE_SIZE",
    "RECALL_TOOL_NAME",
    "SEARCH_RESULT_CAP",
    "SearchEntry",
    "SearchHit",
    "SearchPage",
    "SearchRequest",
    "index_entries",
    "render_search_page",
    "resolve_drill_down",
    "resolve_ledger_id",
    "search_entries",
]

# ── Constants (ported verbatim from upstream) ─────────────────────────────────

#: BM25+ term-frequency saturation constant (upstream ``BM25_K``).
BM25_K = 1.2
#: BM25+ document-length normalization constant (upstream ``BM25_B``).
BM25_B = 0.75
#: BM25+ lower-bound floor for matched terms (upstream ``BM25_DELTA``).
BM25_DELTA = 0.5
#: Minimum score, as a fraction of the top score, kept for multi-term queries
#: (upstream ``BM25_RELATIVE_FLOOR``).
BM25_RELATIVE_FLOOR = 0.2
#: Maximum number of results returned before capping (upstream ``SEARCH_RESULT_CAP``).
SEARCH_RESULT_CAP = 50
#: Results per page (upstream ``PAGE_SIZE`` in tools/recall.ts).
PAGE_SIZE = 5
#: Lines a drill-down shows per page when the caller passes no limit
#: (upstream ``DRILLDOWN_PAGE_LINES``).
DRILLDOWN_PAGE_LINES = 30
#: Default recall response budget in characters (upstream
#: ``DEFAULT_RECALL_RESPONSE_MAX_CHARS``).
DEFAULT_RECALL_RESPONSE_MAX_CHARS = 48_000
#: The recall tool's name in Open WebUI (upstream ``RECALL_TOOL_NAME = "recall"``).
RECALL_TOOL_NAME = "blackhole_recall"
#: Budget for searchable tool-call argument text (upstream ``TOOL_ARGS_BUDGET``).
TOOL_ARGS_BUDGET = 2000
#: Max characters of a single line kept in a snippet (upstream ``SNIPPET_LINE_MAX``).
_SNIPPET_LINE_MAX = 1000

# Canonical path-like argument keys (upstream ``tool-args.ts PATH_KEYS``).
_PATH_KEYS = ("path", "file_path", "filePath", "file")

# 12-char lowercase hex memory id (upstream ``MEMORY_ID_PATTERN``).
_MEMORY_ID_RE = re.compile(r"^[a-f0-9]{12}$")

# Drill-down pattern: #N:path, #N:path:full, #N:path:offset, #N:path:offset:limit
# (upstream ``DRILLDOWN_PATTERN``).
_DRILLDOWN_RE = re.compile(r"^#(\d+):(.+?)(?::(full|\d+(?::\d+)?))?$")

# Operator characters that signal regex intent in a single term. A bare dot is
# deliberately excluded so dotted filenames ("observer.ts") match literally
# (upstream ``REGEX_TERM_HINT``).
_REGEX_TERM_HINT = re.compile(r"[|*+?{}()[\]\\^$]")

# ── Model-supplied regex guard (port divergence) ──────────────────────────────
# Query terms come from the model through the ``blackhole_recall`` tool, and a
# pathological pattern (``(a|a)+$``, ``(.*a){12}x``) can backtrack for minutes.
# The stdlib ``re`` has no timeout and holds the GIL, so one tool call would
# stall the whole Open WebUI event loop. Operator-bearing terms therefore run
# on the third-party ``regex`` engine, which Open WebUI already ships
# (``regex==2026.5.9``) and whose calls accept a ``timeout``. Each search gets
# one shared budget; a pattern that exhausts it is degraded to a literal match
# for the rest of that search. Without ``regex`` installed, operator-bearing
# terms are matched literally (the core package stays stdlib-only).
# One known engine difference: ``regex`` (V0) rejects the stdlib's
# ``(?P=name)`` backreference spelling, so such a term matches literally.
try:
    _REGEX_ENGINE: Any = importlib.import_module("regex")
except ImportError:  # pragma: no cover - exercised by monkeypatching in tests
    _REGEX_ENGINE = None

#: Total wall-clock seconds one search may spend in model-supplied regex.
REGEX_BUDGET_SECONDS = 0.5

# CJK script detection + word counting (upstream ``segment.ts``).
_CJK_SCRIPT_RE = re.compile(
    "[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\uac00-\ud7af\uff00-\uff5e\U00020000-\U0002fa1f\U00030000-\U000323af]"
)
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")

# Stopwords for natural-language queries (upstream ``STOPWORDS``).
_STOPWORDS = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did", "will", "would", "could",
        "should", "may", "might", "can", "shall", "of", "in", "to", "for",
        "with", "on", "at", "from", "by", "as", "into", "through", "during",
        "before", "after", "above", "below", "between", "out", "off", "over",
        "under", "again", "further", "then", "once", "here", "there", "when",
        "where", "why", "how", "all", "both", "each", "few", "more", "most",
        "other", "some", "such", "no", "nor", "not", "only", "own", "same",
        "so", "than", "too", "very", "just", "about", "it", "its", "that",
        "this", "what", "which", "who", "whom", "these", "those",
    }
)


# ── Public data types ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SearchRequest:
    """A recall search request (mirrors the upstream tool parameters)."""

    query: str
    page: int = 1
    scope: Literal["lineage", "all"] = "lineage"
    mode: Literal["hybrid", "file", "touched"] = "hybrid"


@dataclass(frozen=True)
class SearchEntry:
    """One indexed message (upstream ``RenderedEntry`` + ``chat_id``).

    ``message`` carries the raw Open WebUI mapping so ``search_entries`` and
    drill-down can compute full text / file content without re-loading a
    session file; ``index`` is the global 0-based position in the list passed
    to ``index_entries`` (never renumbered after filtering).
    """

    index: int
    chat_id: str
    role: str
    summary: str
    files: tuple[str, ...] = ()
    tool_name: str = ""
    message: Mapping[str, object] | None = None


@dataclass(frozen=True)
class _FileMatch:
    """Per-file match indicator from a content-bearing tool call."""

    tool_name: str
    path: str
    line_count: int
    snippet: str | None = None


@dataclass(frozen=True)
class SearchHit:
    """A scored result (upstream ``SearchHit``)."""

    index: int
    chat_id: str
    role: str
    summary: str
    files: tuple[str, ...] = ()
    snippet: str | None = None
    match_count: int | None = None
    memory_id: str | None = None
    source_entries: tuple[str, ...] | None = None


@dataclass(frozen=True)
class SearchPage:
    """The recall result envelope."""

    page: int
    pages: int
    total: int
    results: tuple[SearchHit, ...]
    truncated: bool
    message: str | None = None


# ── Internal data types ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class _CompiledTerm:
    term: str
    pattern: "_GuardedPattern"


@dataclass(frozen=True)
class _BM25Context:
    n: int
    avg_dl: float
    df: Mapping[str, int]


@dataclass(frozen=True)
class _DrillDown:
    index: int
    path_pattern: str
    full: bool
    offset: int | None = None
    limit: int | None = None


@dataclass
class _ContentBearingCall:
    name: str
    path: str
    content: str | None = None
    old_text: str | None = None
    new_text: str | None = None
    edits: list[Mapping[str, object]] = field(default_factory=list)


@dataclass(frozen=True)
class _TouchedFile:
    path: str
    entries: tuple[tuple[int, str], ...]  # (entry_index, tool_name)


# ── Term compilation (upstream search-entries.ts) ─────────────────────────────


def _escape_regex(text: str) -> str:
    return re.sub(r"([.*+?^${}()|[\]\\])", r"\\\1", text)


class _RegexBudget:
    """Seconds of model-supplied regex left for one search."""

    def __init__(self, seconds: float = REGEX_BUDGET_SECONDS) -> None:
        self.remaining = seconds


class _GuardedPattern:
    """A case-insensitive matcher that runs a model-supplied regex under a
    shared time budget and falls back to a literal match.

    ``regex_source`` is the pattern to try on the timeout-capable engine
    (``None`` = literal only); ``literal_source`` is an escaped pattern that
    the stdlib runs in linear time. On timeout, or once the budget is spent,
    the regex is dropped for good and the literal answers from then on.
    """

    def __init__(self, regex_source: str | None, literal_source: str, budget: _RegexBudget) -> None:
        self._literal = re.compile(literal_source, re.IGNORECASE)
        self._budget = budget
        self._regex: Any = None
        if regex_source is not None and _REGEX_ENGINE is not None:
            try:
                self._regex = _REGEX_ENGINE.compile(regex_source, _REGEX_ENGINE.IGNORECASE)
            except Exception:  # noqa: BLE001 - an invalid pattern falls back to literal
                self._regex = None
        self.pattern: str = regex_source if regex_source is not None and self._regex is not None else literal_source

    @property
    def degraded(self) -> bool:
        return self._regex is None

    def _run(self, op: str, text: str) -> Any:
        if self._regex is not None:
            if self._budget.remaining <= 0:
                self._regex = None
            else:
                started = time.perf_counter()
                try:
                    return getattr(self._regex, op)(text, timeout=self._budget.remaining)
                except TimeoutError:
                    self._regex = None
                finally:
                    self._budget.remaining -= time.perf_counter() - started
        return getattr(self._literal, op)(text)

    def search(self, text: str) -> Any:
        return self._run("search", text)

    def findall(self, text: str) -> list[Any]:
        result: list[Any] = self._run("findall", text)
        return result


def _is_regex_term(term: str) -> bool:
    return _REGEX_TERM_HINT.search(term) is not None


def _compile_term(term: str, budget: _RegexBudget) -> _GuardedPattern:
    """Operator-bearing terms are tried as regex (guarded); plain terms, and
    patterns that fail to compile, match literally."""
    return _GuardedPattern(term if _is_regex_term(term) else None, _escape_regex(term), budget)


def _compile_terms(terms: list[str], budget: _RegexBudget) -> list[_CompiledTerm]:
    return [_CompiledTerm(term=term, pattern=_compile_term(term, budget)) for term in terms]


def _snippet_regex(terms: list[str], budget: _RegexBudget) -> _GuardedPattern:
    """A matcher over per-term patterns — matches any available term."""
    literal = "|".join(_escape_regex(term) for term in terms)
    if _REGEX_ENGINE is None or not any(_is_regex_term(term) for term in terms):
        return _GuardedPattern(None, literal, budget)
    parts = [_compile_term(term, budget).pattern for term in terms]
    return _GuardedPattern("|".join(parts), literal, budget)


def _has_cjk(text: str) -> bool:
    return _CJK_SCRIPT_RE.search(text) is not None


def _estimate_word_count(text: str) -> int:
    """Script-aware word count for BM25 document length (upstream
    ``estimateWordCount``). Whitespace-delimited words, non-Hangul CJK halved."""
    cjk_count = len(_CJK_SCRIPT_RE.findall(text))
    hangul = len(_HANGUL_RE.findall(text))
    # ``re.split(r"\\s+", ...)`` mirrors JS ``split(/\\s+/)`` (keeps the empty
    # leading token for empty input, so an empty doc counts as one word).
    return len(re.split(r"\s+", text)) + (cjk_count - hangul) // 2


def _word_segments(text: str) -> list[str]:
    """Fallback CJK word segments (Python has no ``Intl.Segmenter``).

    Splits on non-word runs; good enough for the script-aware path, which is
    only reached for CJK queries (the tests are English-centric).
    """
    return [seg for seg in re.findall(r"[\w\u3000-\u9fff]+", text) if seg]


def _query_terms(raw: str) -> list[str]:
    """Split a query into terms (upstream ``queryTerms``)."""
    parts = [p for p in raw.split() if p]
    if not parts:
        return []
    if not _has_cjk(raw):
        return parts
    terms: list[str] = []
    for part in parts:
        if _REGEX_TERM_HINT.search(part) or not _has_cjk(part):
            terms.append(part)
            continue
        terms.extend(_word_segments(part))
    return terms if terms else parts


def _filter_stopwords(terms: list[str]) -> list[str]:
    meaningful = [t for t in terms if t.lower() not in _STOPWORDS and len(t) > 1]
    return meaningful if meaningful else list(terms)


def _count_matches(hay: str, compiled: list[_CompiledTerm]) -> int:
    return sum(1 for c in compiled if c.pattern.search(hay))


# ── BM25+ scoring (upstream search-entries.ts) ────────────────────────────────


def _term_freq(text: str, pattern: _GuardedPattern) -> int:
    return len(pattern.findall(text))


def _build_bm25_context(docs: list[str], compiled: list[_CompiledTerm]) -> _BM25Context:
    n = len(docs)
    df: dict[str, int] = {}
    total_len = 0
    for doc in docs:
        total_len += _estimate_word_count(doc)
        for c in compiled:
            if c.pattern.search(doc):
                df[c.term] = df.get(c.term, 0) + 1
    return _BM25Context(n=n, avg_dl=total_len / max(n, 1), df=df)


def _bm25_score(doc: str, compiled: list[_CompiledTerm], ctx: _BM25Context) -> float:
    dl = _estimate_word_count(doc)
    score = 0.0
    for c in compiled:
        tf = _term_freq(doc, c.pattern)
        if tf == 0:
            continue
        doc_freq = ctx.df.get(c.term, 0)
        # IDF: log((N - df + 0.5) / (df + 0.5) + 1)
        idf = math.log((ctx.n - doc_freq + 0.5) / (doc_freq + 0.5) + 1)
        # TF saturation with length normalization + BM25+ delta floor.
        tf_norm = (tf * (BM25_K + 1)) / (
            tf + BM25_K * (1 - BM25_B + (BM25_B * dl) / max(ctx.avg_dl, 1))
        )
        score += idf * (tf_norm + BM25_DELTA)
    return score


# ── Snippets (upstream search-entries.ts) ─────────────────────────────────────


def _clip_snippet_line(line: str, regex: _GuardedPattern | None) -> str:
    if len(line) <= _SNIPPET_LINE_MAX:
        return line
    trimmed = line[:_SNIPPET_LINE_MAX]
    prefix = ""
    if regex is not None:
        match = regex.search(line)
        if match:
            radius = max(0, (_SNIPPET_LINE_MAX - len(match.group(0))) // 2)
            start = max(0, match.start() - radius)
            end = min(len(line), match.start() + len(match.group(0)) + radius)
            prefix = "… " if start > 0 else ""
            trimmed = line[start:end]
    return f"{prefix}{trimmed} … [truncated]"


def _line_snippet(text: str, regex: _GuardedPattern, context_lines: int = 2) -> str | None:
    """Line-based snippet: ±context_lines around the first regex match."""
    lines = text.split("\n")
    match_idx = -1
    for i, line in enumerate(lines):
        if regex.search(line):
            match_idx = i
            break
    if match_idx == -1:
        return None
    start = max(0, match_idx - context_lines)
    end = min(len(lines), match_idx + context_lines + 1)
    window = lines[start:end]
    parts: list[str] = []
    if start > 0:
        parts.append(f"...({start} lines above)")
    parts.extend(
        _clip_snippet_line(line, regex if i == match_idx - start else None)
        for i, line in enumerate(window)
    )
    if end < len(lines):
        parts.append(f"...({len(lines) - end} lines below)")
    return "\n".join(parts)


# ── Tool-call argument extraction (upstream content.ts) ───────────────────────


def _tool_calls_of(msg: Mapping[str, object]) -> list[tuple[str, Mapping[str, object] | None]]:
    """(name, args) for every tool call in a message, reusing Task 3's parser."""
    blocks = normalize_messages([msg])
    return [(b.name, b.args) for b in blocks if b.kind == "tool_call"]


def _extract_path(args: Mapping[str, object]) -> str | None:
    for key in _PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str):
            return value
    return None


def _is_content_bearing(args: Mapping[str, object]) -> bool:
    """A call is content-bearing if it has a path AND a content field
    (upstream ``isContentBearing``)."""
    if not args:
        return False
    if not any(isinstance(args.get(k), str) for k in _PATH_KEYS):
        return False
    content = args.get("content")
    if isinstance(content, str) and content:
        return True
    edits = args.get("edits")
    if (
        isinstance(edits, (list, tuple))
        and edits
        and all(isinstance(e, Mapping) for e in edits)
    ):
        return True
    old_text = args.get("oldText")
    if isinstance(old_text, str) and old_text and args.get("edits") is None:
        return True
    new_text = args.get("newText")
    if isinstance(new_text, str) and new_text and args.get("edits") is None:
        return True
    return False


def _extract_content_bearing_text(args: Mapping[str, object]) -> str:
    """content / edits / oldText / newText text (upstream ``extractToolCallText``)."""
    text = ""
    content = args.get("content")
    if isinstance(content, str):
        text += content + "\n"
    edits = args.get("edits")
    if isinstance(edits, (list, tuple)):
        for edit in edits:
            if isinstance(edit, Mapping):
                old = edit.get("oldText")
                new = edit.get("newText")
                if isinstance(old, str):
                    text += old + "\n"
                if isinstance(new, str):
                    text += new + "\n"
    else:
        old = args.get("oldText")
        new = args.get("newText")
        if isinstance(old, str):
            text += old + "\n"
        if isinstance(new, str):
            text += new + "\n"
    return text


def _extract_tool_call_args_text(args: Mapping[str, object]) -> str:
    """Scalar tool-call arguments for transcript search (upstream
    ``extractToolCallArgsText``)."""
    parts: list[str] = []
    for value in args.values():
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, Mapping):
                    for nested in item.values():
                        if isinstance(nested, str):
                            parts.append(nested)
    return "\n".join(parts)


def _tool_call_args_text(msg: Mapping[str, object]) -> str:
    """Searchable content from content-bearing calls (upstream ``toolCallArgsText``)."""
    parts: list[str] = []
    for _name, args in _tool_calls_of(msg):
        if not args or not _is_content_bearing(args):
            continue
        extracted = _extract_content_bearing_text(args)
        if extracted:
            parts.append(extracted)
    return "\n".join(parts)


def _tool_result_name(msg: Mapping[str, object], id_names: Mapping[str, str]) -> str:
    """Tool name of a ``role: tool`` result, paired via ``tool_call_id``."""
    for key in ("toolName", "tool_name", "name"):
        name = msg.get(key)
        if isinstance(name, str):
            return name
    tool_call_id = msg.get("tool_call_id")
    if isinstance(tool_call_id, str):
        return id_names.get(tool_call_id, "")
    return ""


def _searchable_tool_call_args(msg: Mapping[str, object]) -> str:
    """Searchable args from non-recall tool calls (upstream
    ``searchableToolCallArgs``) — ``blackhole_recall`` contributes none."""
    parts: list[str] = []
    for name, args in _tool_calls_of(msg):
        if name.lower() == RECALL_TOOL_NAME:
            continue
        if args:
            text = _extract_tool_call_args_text(args)
            if text:
                parts.append(text)
    return clip("\n".join(parts), TOOL_ARGS_BUDGET)


def _full_text(msg: Mapping[str, object], mode: str, tool_name: str) -> str:
    """Build full searchable text for a message, filtered by mode (upstream
    ``fullText``). Prior-recall calls and their paired results are excluded."""
    role = msg.get("role")
    if role == "bashExecution":
        if mode == "file":
            return ""
        cmd = msg.get("command")
        out = msg.get("output")
        return f"{cmd if isinstance(cmd, str) else ''} {out if isinstance(out, str) else ''}"
    if mode == "file":
        return _tool_call_args_text(msg)
    if role in ("toolResult", "tool"):
        if tool_name.lower() == RECALL_TOOL_NAME:
            return ""
    text = text_of(msg.get("content"))
    tool_args = _searchable_tool_call_args(msg)
    return f"{text}\n{tool_args}" if tool_args else text


# ── File indicators (upstream search-entries.ts) ──────────────────────────────


def _get_file_indicators(msg: Mapping[str, object]) -> list[_FileMatch]:
    """File indicators from content-bearing calls (no query; total lines)."""
    matches: list[_FileMatch] = []
    for name, args in _tool_calls_of(msg):
        if not args or not _is_content_bearing(args):
            continue
        path = _extract_path(args)
        if not path:
            continue
        total_text = _extract_content_bearing_text(args)
        non_empty = [line for line in total_text.split("\n") if line.strip()]
        matches.append(_FileMatch(tool_name=name, path=path, line_count=len(non_empty)))
    return matches


def _get_touched_files(entries: Sequence[SearchEntry]) -> list[_TouchedFile]:
    """Aggregate content-bearing file ops across entries (upstream
    ``getTouchedFiles``), reading per-entry indices from the entries themselves."""
    by_path: dict[str, list[tuple[int, str]]] = {}
    for entry in entries:
        if entry.message is None:
            continue
        for fm in _get_file_indicators(entry.message):
            by_path.setdefault(fm.path, []).append((entry.index, fm.tool_name))
    return [_TouchedFile(path=path, entries=tuple(touches)) for path, touches in by_path.items()]


# ── Rendering (upstream render-entries.ts / format-recall.ts) ─────────────────


def _render_entry(msg: Mapping[str, object], index: int, chat_id: str, id_names: Mapping[str, str]) -> SearchEntry:
    """Render one message to a ``SearchEntry`` (upstream ``renderMessage``)."""
    role = msg.get("role")
    if role == "user":
        return SearchEntry(
            index=index, chat_id=chat_id, role="user",
            summary=clip(text_of(msg.get("content")), 300), message=msg,
        )
    if role in ("toolResult", "tool"):
        name = _tool_result_name(msg, id_names)
        is_error = msg.get("isError")
        if not isinstance(is_error, bool):
            is_error = msg.get("is_error") is True
        prefix = "ERROR " if is_error else ""
        return SearchEntry(
            index=index, chat_id=chat_id, role="tool_result",
            summary=f"{prefix}[{name}] {clip(text_of(msg.get('content')), 200)}",
            tool_name=name,
            message=msg,
        )
    if role == "bashExecution":
        cmd = msg.get("command")
        out = msg.get("output")
        text = f"$ {cmd if isinstance(cmd, str) else ''}\n{out if isinstance(out, str) else ''}"
        return SearchEntry(
            index=index, chat_id=chat_id, role="bash",
            summary=clip(text, 300), message=msg,
        )
    # assistant (and any other role falls through to the assistant rendering)
    text = clip(text_of(msg.get("content")), 300)
    tool_calls = _tool_calls_of(msg)
    if tool_calls:
        tools = ", ".join(f"{name}({_summarize_tool_args(args)})" for name, args in tool_calls)
        summary = f"{tools}\n{text}" if text else tools
    else:
        summary = text
    files = tuple(
        path for fm in _get_file_indicators(msg) for path in [fm.path]
    )
    return SearchEntry(
        index=index, chat_id=chat_id, role="assistant",
        summary=summary, files=files, message=msg,
    )


def _summarize_tool_args(args: Mapping[str, object] | None) -> str:
    """A short ``path=...`` / ``command=...`` / ``query=...`` summary (upstream
    ``summarizeToolArgs``)."""
    if not args:
        return ""
    path = _extract_path(args)
    if path:
        return f"path={path}"
    command = args.get("command")
    if isinstance(command, str):
        return f"command={command}"
    query = args.get("query")
    if isinstance(query, str):
        return f"query={query}"
    return ", ".join(args.keys())


def _build_id_names(messages: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """tool_call_id -> name map for pairing tool results (Task 3's pairing)."""
    id_names: dict[str, str] = {}
    for msg in messages:
        for call_id, _name in _assistant_tool_call_ids(msg):
            id_names.setdefault(call_id, _name)
    return id_names


# ── Envelope rendering (ruling: compact JSON, fits the budget) ────────────────


def _hit_to_dict(hit: SearchHit) -> dict[str, object]:
    d: dict[str, object] = {
        "index": hit.index,
        "chat_id": hit.chat_id,
        "role": hit.role,
        "summary": hit.summary,
        "snippet": hit.snippet,
        "files": list(hit.files),
    }
    if hit.match_count is not None:
        d["match_count"] = hit.match_count
    if hit.memory_id is not None:
        d["memory_id"] = hit.memory_id
    if hit.source_entries is not None:
        d["source_entries"] = list(hit.source_entries)
    return d


def render_search_page(page: SearchPage) -> str:
    """Render a ``SearchPage`` to the agreed compact JSON envelope."""
    envelope: dict[str, object] = {
        "page": page.page,
        "pages": page.pages,
        "total": page.total,
        "results": [_hit_to_dict(hit) for hit in page.results],
        "truncated": page.truncated,
    }
    if page.message is not None:
        envelope["message"] = page.message
    return json.dumps(envelope, separators=(",", ":"))


def _fit_to_budget(page: SearchPage, budget: int) -> SearchPage:
    """Drop whole results (from the end) until the rendered envelope fits the
    budget, setting ``truncated`` when anything is dropped. Never cuts a value
    mid-string — the output stays valid JSON."""
    if budget <= 0:
        return page

    def render_len(results: tuple[SearchHit, ...]) -> int:
        candidate = SearchPage(
            page.page, page.pages, page.total, results,
            page.truncated or (len(results) < len(page.results)), page.message,
        )
        return len(render_search_page(candidate))

    results = list(page.results)
    while results and render_len(tuple(results)) > budget:
        results.pop()
    truncated = page.truncated or (len(results) < len(page.results))
    return SearchPage(page.page, page.pages, page.total, tuple(results), truncated, page.message)


def _empty_page(message: str) -> SearchPage:
    return SearchPage(page=1, pages=0, total=0, results=(), truncated=False, message=message)


# ── Public API ────────────────────────────────────────────────────────────────


def index_entries(messages: Sequence[Mapping[str, object]], chat_id: str) -> tuple[SearchEntry, ...]:
    """Index one chat's messages into ``SearchEntry`` objects.

    ``#N`` is the 0-based position in ``messages`` (the global index space the
    compaction block's ``(#N)`` refs use). Indices are never renumbered.
    """
    id_names = _build_id_names(messages)
    entries: list[SearchEntry] = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, Mapping):
            continue
        entries.append(_render_entry(msg, i, chat_id, id_names))
    return tuple(entries)


def search_entries(
    entries: Sequence[SearchEntry],
    messages: Sequence[Mapping[str, object]],
    request: SearchRequest,
    char_budget: int = DEFAULT_RECALL_RESPONSE_MAX_CHARS,
) -> SearchPage:
    """Search indexed entries (upstream ``searchEntriesDetailed`` + paging).

    ``entries`` may span several chats (``scope: all``); each entry carries its
    own message. ``messages`` is the current chat's raw list, used as a
    fallback for any entry whose ``message`` is ``None``.
    """
    mode = request.mode
    page = max(1, request.page)
    query = request.query

    # ── touched mode: aggregate content-bearing file ops ──
    if mode == "touched":
        touched = _get_touched_files(entries)
        hits: list[SearchHit] = []
        for tf in touched:
            first_index = tf.entries[0][0] if tf.entries else entries[0].index if entries else 0
            first_chat = entries[0].chat_id if entries else ""
            indices = ", ".join(f"#{idx} ({tool})" for idx, tool in tf.entries)
            hits.append(
                SearchHit(
                    index=first_index, chat_id=first_chat, role="touched",
                    summary=f"{tf.path}    {indices}" if indices else tf.path,
                    files=(tf.path,),
                )
            )
        total = len(hits)
        pages = math.ceil(total / PAGE_SIZE) if total else 0
        if total and page > pages:
            return _fit_to_budget(
                SearchPage(
                    page=page, pages=pages, total=total, results=(), truncated=False,
                    message=f"Page {page} is outside the available range 1-{pages} "
                    f"({total} files). Use a page between 1 and {pages}.",
                ),
                char_budget,
            )
        start = (page - 1) * PAGE_SIZE
        page_results = tuple(hits[start : start + PAGE_SIZE])
        return _fit_to_budget(
            SearchPage(page=page, pages=pages, total=total, results=page_results, truncated=False),
            char_budget,
        )

    # ── free-text / file / hybrid search ──
    if not query or not query.strip():
        hits = [
            SearchHit(
                index=e.index, chat_id=e.chat_id, role=e.role, summary=e.summary, files=e.files
            )
            for e in entries
        ]
        total = len(hits)
        pages = math.ceil(total / PAGE_SIZE) if total else 0
        start = (page - 1) * PAGE_SIZE
        page_results = tuple(hits[start : start + PAGE_SIZE])
        return _fit_to_budget(
            SearchPage(page=page, pages=pages, total=total, results=page_results, truncated=False),
            char_budget,
        )

    raw_query = query.strip()
    terms = _filter_stopwords(_query_terms(raw_query))
    budget = _RegexBudget()
    compiled = _compile_terms(terms, budget)
    snip_re = _snippet_regex(terms, budget)

    docs: list[str] = []
    full_text_cache: list[str] = []
    for entry in entries:
        msg = _resolve_message(entry, messages)
        text = _full_text(msg, mode, entry.tool_name) if msg is not None else entry.summary
        full_text_cache.append(text)
        file_part = " ".join(entry.files)
        docs.append(f"{entry.role} {text} {file_part}")

    ctx = _build_bm25_context(docs, compiled)
    scored: list[tuple[SearchHit, float]] = []
    for entry, hay, text in zip(entries, docs, full_text_cache):
        match_count = _count_matches(hay, compiled)
        if match_count == 0:
            continue
        score = _bm25_score(hay, compiled, ctx)
        msg = _resolve_message(entry, messages)
        snippet = _line_snippet(text, snip_re)
        scored.append(
            (
                SearchHit(
                    index=entry.index, chat_id=entry.chat_id, role=entry.role,
                    summary=entry.summary, files=entry.files,
                    snippet=snippet, match_count=match_count,
                ),
                score,
            )
        )

    scored.sort(key=lambda item: item[1], reverse=True)
    effective_term_count = len({c.term.lower() for c in compiled})
    if effective_term_count >= 2 and scored:
        top = scored[0][1]
        scored = [item for item in scored if item[1] >= top * BM25_RELATIVE_FLOOR]

    all_hits = [hit for hit, _ in scored]
    total_before_cap = len(all_hits)
    all_hits = all_hits[:SEARCH_RESULT_CAP]
    truncated = total_before_cap > len(all_hits)

    pages = math.ceil(len(all_hits) / PAGE_SIZE) if all_hits else 0
    if all_hits and page > pages:
        return _fit_to_budget(
            SearchPage(
                page=page, pages=pages, total=total_before_cap, results=(), truncated=truncated,
                message=f"Page {page} is outside the available range 1-{pages} "
                f"({len(all_hits)} matches). Use a page between 1 and {pages}.",
            ),
            char_budget,
        )
    start = (page - 1) * PAGE_SIZE
    page_results = tuple(all_hits[start : start + PAGE_SIZE])
    if not page_results:
        return _fit_to_budget(
            SearchPage(
                page=page, pages=pages, total=total_before_cap, results=(), truncated=truncated,
                message=f'No matches for "{query}" in session history.',
            ),
            char_budget,
        )
    return _fit_to_budget(
        SearchPage(page=page, pages=pages, total=total_before_cap, results=page_results, truncated=truncated),
        char_budget,
    )


def _resolve_message(
    entry: SearchEntry, messages: Sequence[Mapping[str, object]]
) -> Mapping[str, object] | None:
    if entry.message is not None:
        return entry.message
    if entry.index < len(messages) and isinstance(messages[entry.index], Mapping):
        return messages[entry.index]
    return None


def resolve_drill_down(
    entries: Sequence[SearchEntry], query: str, char_budget: int = DEFAULT_RECALL_RESPONSE_MAX_CHARS
) -> SearchPage:
    """Resolve a ``#N:path`` / ``#N:text`` / ``#N:file`` drill-down (upstream
    ``expandEntryFileDetailed`` + ``parseDrillDown``)."""
    parsed = _parse_drill_down(query)
    if parsed is None:
        return _empty_page(f"Not a drill-down query: {query}")
    entry = next((e for e in entries if e.index == parsed.index), None)
    if entry is None or entry.message is None:
        return _empty_page(f"Entry #{parsed.index} not found in session history.")
    msg = entry.message
    calls = _find_content_bearing_calls(msg)
    matched = [tc for tc in calls if parsed.path_pattern in tc.path]
    text = _render_drill_down(msg, entry.index, parsed, calls, matched)
    # Cap the single result to the budget by clipping its summary.
    summary = _clip_summary_to_budget(entry, text, char_budget)
    hit = SearchHit(
        index=entry.index, chat_id=entry.chat_id, role=entry.role,
        summary=summary, files=entry.files,
    )
    return _fit_to_budget(
        SearchPage(page=1, pages=1, total=1, results=(hit,), truncated=summary != text),
        char_budget,
    )


def _clip_summary_to_budget(entry: SearchEntry, text: str, char_budget: int) -> str:
    """Clip a drill-down summary so the rendered envelope fits the budget."""
    if char_budget <= 0 or len(text) == 0:
        return text
    # Reserve the envelope's fixed overhead, then clip the summary to fit.
    overhead = len(render_search_page(
        SearchPage(page=1, pages=1, total=1,
                   results=(SearchHit(entry.index, entry.chat_id, entry.role, ""),),
                   truncated=True)
    ))
    allowance = max(0, char_budget - overhead)
    if len(text) <= allowance:
        return text
    return clip(text, allowance) if allowance > 0 else text


def _find_content_bearing_calls(msg: Mapping[str, object]) -> list[_ContentBearingCall]:
    """Content-bearing calls with a path + a content field (upstream
    ``findContentBearingCalls``)."""
    results: list[_ContentBearingCall] = []
    for name, args in _tool_calls_of(msg):
        if not args or not _is_content_bearing(args):
            continue
        path = _extract_path(args)
        if not path:
            continue
        entry = _ContentBearingCall(name=name, path=path)
        content = args.get("content")
        if isinstance(content, str):
            entry.content = content
        edits = args.get("edits")
        if isinstance(edits, (list, tuple)):
            entry.edits = [e for e in edits if isinstance(e, Mapping)]
        old_text = args.get("oldText")
        new_text = args.get("newText")
        if not isinstance(edits, (list, tuple)):
            if isinstance(old_text, str):
                entry.old_text = old_text
            if isinstance(new_text, str):
                entry.new_text = new_text
        results.append(entry)
    return results


def _render_drill_down(
    msg: Mapping[str, object],
    entry_index: int,
    parsed: _DrillDown,
    calls: list[_ContentBearingCall],
    matched: list[_ContentBearingCall],
) -> str:
    """Render the drill-down body (upstream ``expandEntryFileDetailed``)."""
    # ``#N:text`` — the entry's own message body.
    if parsed.path_pattern == "text":
        if _message_body_text(msg).strip():
            rendered = _format_message_text(msg, entry_index, parsed)
            if matched:
                rendered += (
                    f"\n\n--- Note: entry #{entry_index} also has {len(matched)} "
                    'file operation(s) matching "text" — use '
                    f"#{entry_index}:<more-specific-path> or #{entry_index}:file ---"
                )
            return rendered
        if not matched:
            return _format_message_text(msg, entry_index, parsed)
        # No message text but files match "text": fall through to file matching.

    # ``#N:file`` — the single-file keyword.
    if parsed.path_pattern == "file":
        if not calls:
            return f"No file content found in entry #{entry_index}."
        if len(calls) == 1:
            return _format_tool_call_content(calls[0], entry_index, parsed)
        items = "\n".join(f"  [#{entry_index}:{tc.path}] {tc.name}({tc.path})" for tc in calls)
        return (
            f"Entry #{entry_index} has {len(calls)} file operations:\n{items}\n\n"
            f"Use #{entry_index}:path to drill into a specific file."
        )

    if not matched:
        return f'No file content found in entry #{entry_index} for "{parsed.path_pattern}".'
    if len(matched) > 1:
        items = "\n".join(f"  [#{entry_index}:{tc.path}] {tc.name}({tc.path})" for tc in matched)
        return (
            f'Entry #{entry_index} has {len(matched)} file operations matching '
            f'"{parsed.path_pattern}":\n{items}\n\n'
            f"Use #{entry_index}:<more-specific-path> to drill into a specific file."
        )
    return _format_tool_call_content(matched[0], entry_index, parsed)


def _message_body_text(msg: Mapping[str, object]) -> str:
    """Raw message body text for ``#N:text`` (upstream ``messageBodyText``)."""
    if msg.get("role") == "bashExecution":
        cmd = msg.get("command")
        out = msg.get("output")
        return f"$ {cmd if isinstance(cmd, str) else ''}\n{out if isinstance(out, str) else ''}"
    return text_of(msg.get("content"))


def _format_tool_call_content(
    tc: _ContentBearingCall, entry_index: int, parsed: _DrillDown
) -> str:
    """Content for a file drill-down (upstream ``formatToolCallContent``)."""
    if tc.content:
        body = tc.content
    elif tc.edits:
        body = "\n\n".join(
            f"--- edit {i + 1} ---\n{e.get('oldText', '')}\n--- becomes ---\n{e.get('newText', '')}"
            for i, e in enumerate(tc.edits)
        )
    elif tc.old_text and tc.new_text:
        body = f"--- old ---\n{tc.old_text}\n--- new ---\n{tc.new_text}"
    else:
        body = "(no file content found in tool call arguments)"
    return _format_body(
        header=f"File: {tc.path}\nTool: {tc.name}",
        body=body,
        entry_index=entry_index,
        ref=tc.path,
        parsed=parsed,
    )


def _format_message_text(
    msg: Mapping[str, object], entry_index: int, parsed: _DrillDown
) -> str:
    """Message body for ``#N:text`` (upstream ``formatMessageText``)."""
    body = _message_body_text(msg)
    if not body.strip():
        return f"Entry #{entry_index} has no message text."
    return _format_body(
        header=f"Entry #{entry_index} message text",
        body=body,
        entry_index=entry_index,
        ref="text",
        parsed=parsed,
    )


def _format_body(
    header: str, body: str, entry_index: int, ref: str, parsed: _DrillDown
) -> str:
    """Shared preview / offset / full formatting for drill-down bodies."""
    all_lines = body.split("\n")
    total_lines = len(all_lines)
    preview_limit = DRILLDOWN_PAGE_LINES
    if parsed.full:
        return f"{header}:\n\n{body}"
    if parsed.offset is not None:
        start_line = max(0, parsed.offset)
        max_lines = parsed.limit if parsed.limit is not None else preview_limit
        end_line = min(start_line + max_lines, total_lines)
        visible = all_lines[start_line:end_line]
        display_start = start_line + 1
        if not visible:
            return (
                f"Offset {start_line} is beyond length {total_lines}. "
                f"Use #{entry_index}:{ref} for the first {preview_limit} lines."
            )
        result = f"{header} — lines {display_start}-{end_line} (of {total_lines}):\n\n" + "\n".join(visible)
        if end_line < total_lines:
            result += (
                f"\n\n--- Use #{entry_index}:{ref}:{end_line} for the next {max_lines} "
                f"lines, #{entry_index}:{ref}:full for complete ---"
            )
        return result
    if total_lines > preview_limit:
        preview = "\n".join(all_lines[:preview_limit])
        return (
            f"{header}:\n\n{preview}\n\n"
            f"...({total_lines - preview_limit} more lines — use "
            f"#{entry_index}:{ref}:full for complete content, or "
            f"#{entry_index}:{ref}:{preview_limit} for next {preview_limit} lines)"
        )
    return f"{header}:\n\n{body}"


def _parse_drill_down(query: str) -> _DrillDown | None:
    """Parse ``#N:path[:full|:offset[:limit]]`` (upstream ``parseDrillDown``)."""
    match = _DRILLDOWN_RE.match(query)
    if not match:
        return None
    index = int(match.group(1))
    path_pattern = match.group(2)
    suffix = match.group(3)
    if suffix == "full":
        return _DrillDown(index=index, path_pattern=path_pattern, full=True)
    if suffix is not None:
        parts = suffix.split(":")
        offset = int(parts[0])
        limit = int(parts[1]) if len(parts) > 1 else None
        return _DrillDown(index=index, path_pattern=path_pattern, full=False, offset=offset, limit=limit)
    return _DrillDown(index=index, path_pattern=path_pattern, full=False)


def resolve_ledger_id(
    ledger_entries: Sequence[LedgerEntry],
    memory_id: str,
    char_budget: int = DEFAULT_RECALL_RESPONSE_MAX_CHARS,
) -> SearchPage:
    """Resolve a 12-hex memory id to its source evidence (upstream ``omRecall``).

    Ids are matched case-insensitively.
    """
    normalized = memory_id.lower()
    if not _MEMORY_ID_RE.match(normalized):
        return _empty_page(
            f"Memory id must be 12 lowercase hex characters. Received: {memory_id}",
        )
    matches = [e for e in ledger_entries if e.id.lower() == normalized]
    if not matches:
        return _empty_page(
            f"No observation or reflection with id {normalized} was found on the current branch.",
        )
    entry = matches[0]
    collision = len(matches) > 1
    hit = SearchHit(
        index=-1,
        chat_id=entry.chat_id,
        role=entry.kind,
        summary=entry.text,
        memory_id=normalized,
        source_entries=entry.source_entries,
    )
    message = f"ID {normalized} matched multiple items." if collision else None
    return _fit_to_budget(
        SearchPage(page=1, pages=1, total=1, results=(hit,), truncated=False, message=message),
        char_budget,
    )
