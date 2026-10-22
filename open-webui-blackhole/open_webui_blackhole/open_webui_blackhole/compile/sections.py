"""Section building — parses normalized blocks into structured sections.

Ported from pi-blackhole:
- ``src/core/build-sections.ts`` (``buildSections``, outstanding-context
  extraction, ``pathTokens``)
- ``src/core/filter-noise.ts`` (``filterNoise``)
- ``src/extract/goals.ts`` (``extractGoals``)
- ``src/extract/files.ts`` (``extractFiles``, ``formatFileList``)
- ``src/extract/preferences.ts`` (``extractPreferences``,
  ``dedupPreferencesAgainstGoals``)
- ``src/extract/commits.ts`` (``extractCommits``, ``formatCommits``)
- ``src/extract/file-touch.ts`` (``collectFilesTouched``)

Port divergences (spec wins):
- All inputs are plain ``Mapping[str, object]`` dicts, not pi-ai messages.
- ``section_headers`` rendered by the pipeline are the five canonical spec
  headers (see ``brief.format_summary``); ``SectionData`` keeps the upstream
  field names for fidelity.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence, cast

from open_webui_blackhole.compile.brief import build_brief_sections, stringify_brief
from open_webui_blackhole.compile.normalize import NormalizedBlock, clip, clip_sentence, first_line, non_empty_lines

__all__ = [
    "BuildSectionsInput",
    "CommitInfo",
    "FileActivity",
    "FileOps",
    "FilesTouchedEntry",
    "SectionData",
    "build_sections",
    "collect_files_touched",
    "dedup_preferences_against_goals",
    "extract_commits",
    "extract_files",
    "extract_goals",
    "extract_preferences",
    "filter_noise",
    "format_commits",
    "format_file_list",
]


# ── types (upstream src/types.ts, src/sections.ts) ───────────────────────────


@dataclass(frozen=True)
class FileOps:
    """Pi's own file-op seed lists (read/written/edited)."""

    read_files: tuple[str, ...] = ()
    modified_files: tuple[str, ...] = ()
    created_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class SectionData:
    session_goal: list[str]
    outstanding_context: list[str]
    files_and_changes: list[str]
    commits: list[str]
    user_preferences: list[str]
    brief_transcript: str


@dataclass(frozen=True)
class BuildSectionsInput:
    blocks: tuple[NormalizedBlock, ...]
    messages: Sequence[Mapping[str, object]] | None = None
    cwd: str | None = None
    file_ops: FileOps | None = None
    git_tags: Mapping[str, str] | None = None


# ── noise filtering (upstream core/filter-noise.ts) ──────────────────────────

_NOISE_TOOLS = frozenset(
    {"TodoWrite", "TodoRead", "ToolSearch", "WebSearch", "AskUser", "ExitSpecMode", "GenerateDroid"}
)

_NOISE_STRINGS = (
    "Continue from where you left off.",
    "No response requested.",
    "IMPORTANT: TodoWrite was not called yet.",
)

_XML_WRAPPER_RE = re.compile(
    r"<(system-reminder|ide_opened_file|command-message|context-window-usage)[^>]*>[\s\S]*?</\1>"
)


def _clean_or_none(text: str) -> str | None:
    """Return cleaned user text, or None if the block is noise. Cleans once."""
    trimmed = text.strip()
    if any(s in trimmed for s in _NOISE_STRINGS):
        return None
    cleaned = _XML_WRAPPER_RE.sub("", trimmed).strip()
    return cleaned if cleaned else None


def filter_noise(blocks: tuple[NormalizedBlock, ...]) -> list[NormalizedBlock]:
    out: list[NormalizedBlock] = []
    for b in blocks:
        if b.kind == "thinking":
            continue
        if b.kind == "tool_call" and b.name in _NOISE_TOOLS:
            continue
        if b.kind == "tool_result" and b.name in _NOISE_TOOLS:
            continue
        if b.kind == "user":
            cleaned = _clean_or_none(b.text)
            if cleaned is None:
                continue
            out.append(NormalizedBlock(kind="user", text=cleaned, source_index=b.source_index))
            continue
        out.append(b)
    return out


# ── goals (upstream extract/goals.ts) ────────────────────────────────────────

_SCOPE_CHANGE_RE = re.compile(
    r"\b(instead|actually|change of plan|forget that|new task|switch to|now I want|pivot|let'?s do|stop .* and)\b",
    re.IGNORECASE,
)

_TASK_RE = re.compile(
    r"\b(fix|implement|add|create|build|refactor|debug|investigate|update|remove|delete|migrate|deploy|test|write|set up)\b",
    re.IGNORECASE,
)

_NOISE_SHORT_RE = re.compile(r"^(ok|yes|no|sure|yeah|yep|go|hi|hey|thx|thanks|ok\b.*|y|n|k)\s*[.!?]*$", re.IGNORECASE)

# Reject lines that are clearly not user goals (pasted output, code, paths, tool dumps)
# or meta-prompt boilerplate (command templates like `/issues` that start with "For each issue:"
# followed by numbered "Read the issue in full..." steps).
_NON_GOAL_RE = re.compile(
    r"^\s*[\[│├└─╭╰]|```|^\s*(=[A-Z]+\(|function |const |let |var |import |export |class )"
    r"|^(https?:|file:|\/[A-Za-z])|\\n|^\s*For each\b|\bin full\b[^\n]*\b(comments|issue|issues|PRs?|linked)\b"
)

# Signals that the rest of the user message is a command template (e.g. /issues),
# in which case we should stop collecting goals at the signal line.
_TEMPLATE_SIGNAL_RE = re.compile(
    r"^\s*(For each\b|Do NOT implement\b|Analyze and propose\b|If Task\/context\b|Output:\s*$)",
    re.IGNORECASE,
)


def _truncate_at_template(lines: list[str]) -> list[str]:
    for idx, line in enumerate(lines):
        if _TEMPLATE_SIGNAL_RE.search(line):
            return lines[:idx]
    return lines


def _strip_leading_bullet(line: str) -> str:
    return re.sub(r"^\s*(?:[-*+]|\d+\.)\s+", "", line).strip()


_MAX_GOAL_CHARS = 200
_FIRST_MSG_CLIP = 200
_LEADING_CHARS = 200


def _is_substantive_goal(text: str) -> bool:
    t = text.strip()
    if len(t) <= 5:
        return False
    if len(t) > _MAX_GOAL_CHARS:
        return False
    if _NOISE_SHORT_RE.search(t):
        return False
    if _NON_GOAL_RE.search(t):
        return False
    return True


def _index_suffix(source_index: int | None) -> str:
    return f" (#{source_index})" if source_index is not None else ""


def extract_goals(blocks: tuple[NormalizedBlock, ...]) -> list[str]:
    """Extract user goals with scope-change tracking (upstream ``extractGoals``)."""
    goals: list[str] = []
    latest_scope_change: list[str] | None = None
    latest_scope_index: int | None = None

    for b in blocks:
        if b.kind != "user":
            continue
        raw_lines = non_empty_lines(b.text)
        truncated = _truncate_at_template(raw_lines)
        lines = [
            l
            for l in (_strip_leading_bullet(l) for l in (g for g in truncated if _is_substantive_goal(g)))
            if len(l) > 5
        ]
        if not lines:
            continue

        if not goals:
            goals.extend(clip(l, _FIRST_MSG_CLIP) + _index_suffix(b.source_index) for l in lines[:6])
            continue

        # Test scope-change / task intent only on the leading portion of a user
        # block so that pasted outputs below the actual instruction do not trigger matches.
        leading = b.text[:_LEADING_CHARS]
        if _SCOPE_CHANGE_RE.search(leading):
            latest_scope_change = [clip(l, _MAX_GOAL_CHARS) for l in lines[:3]]
            latest_scope_index = b.source_index
        elif _TASK_RE.search(leading) and len(lines[0]) > 15:
            latest_scope_change = [clip(l, _MAX_GOAL_CHARS) for l in lines[:2]]
            latest_scope_index = b.source_index

    # Only emit the [Scope change] marker when we actually captured bullets.
    if latest_scope_change:
        goals.append("[Scope change]" + _index_suffix(latest_scope_index))
        goals.extend(line + _index_suffix(latest_scope_index) for line in latest_scope_change)

    return goals[:8]


# ── preferences (upstream extract/preferences.ts) ────────────────────────────

# Tightened patterns: require a clear preference construction, not bare keywords.
_PREF_PATTERNS = (
    re.compile(r"\bprefer(?:s|red|ring)?\s+\w", re.IGNORECASE),
    re.compile(r"\bdon'?t want\b", re.IGNORECASE),
    re.compile(r"\balways (?:use|do|run|prefer|keep|make|format|write|add|set|put|prefix|start|include|append)\b", re.IGNORECASE),
    re.compile(r"\bnever (?:use|do|run|push|commit|write|ignore|add|set|put|remove|delete|include|deploy)\b", re.IGNORECASE),
    re.compile(r"\bplease (?:use|avoid|keep|make|don'?t|do not|format|write)\b", re.IGNORECASE),
    re.compile(r"\b(?:style|format|language|naming)\s*[:=]\s*\S", re.IGNORECASE),
    # Correction anchors — directive/negation markers rather than preference
    # verbs. English.
    re.compile(r"\bstop (?:doing|using|adding|running|writing|committing|pushing)\b", re.IGNORECASE),
    re.compile(r"\b(?:that's|this is) wrong\b", re.IGNORECASE),
    re.compile(r"\b(?:revert|undo) (?:that|this|the|it|your)\b", re.IGNORECASE),
    # Correction anchors — common CJK directive/negation markers. CJK has no
    # word boundaries, so no \b. Deliberately excludes broad negatives (不行,
    # 不对, 别) that occur in conversational chatter (如果不行的话, 别人).
    re.compile(r"不要|不用|别再|回退|错了|停止"),
    # Standing-instruction markers — 以后/下次/必须 scope future behavior, so
    # they are preference signals by construction. 记住 fires unless followed
    # by an acknowledgement particle: 记住了/记住吧/记住哦 acknowledges a
    # previous message rather than directing future work.
    re.compile(r"以后|下次|必须|记住(?!了|吧|哦)"),
)

# Information-question openers — a line starting with one of these and ending
# with `?`/`？` asks for information rather than directing work. Directive
# questions ("Can you always run tests before pushing?") start with modals and
# survive.
_INTERROGATIVE_START_RE = re.compile(r"^(?:what|where|when|who|whom|whose|why|how|which)\b", re.IGNORECASE)
# CJK interrogatives match anywhere, not just at the start: CJK questions
# commonly front a time scope before the interrogative ("以后怎么提交代码？",
# "为什么以后要用 pnpm？"), and a `？`-ending line containing one is asking
# something even when it also matches a standing-instruction marker.
_CJK_INTERROGATIVE_RE = re.compile(r"为什么|怎么|如何|什么|哪里|哪儿|哪个|哪些|怎样|咋")

_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def extract_preferences(blocks: tuple[NormalizedBlock, ...]) -> list[str]:
    """Extract user preference lines (upstream ``extractPreferences``)."""
    prefs: list[str] = []
    seen: set[str] = set()

    for b in blocks:
        if b.kind != "user":
            continue

        per_block = 0
        for line in non_empty_lines(b.text):
            trimmed = line.strip()
            # CJK conveys ~2-3x the information per char — a bare 2-char
            # correction (回退) is a complete directive where 5 ASCII chars would
            # be a fragment. Markers are all 2+ chars, so a floor of 2 for CJK
            # lines cannot admit single-char noise.
            min_length = 2 if _CJK_CHAR_RE.search(trimmed) else 5
            if not trimmed or len(trimmed) < min_length:
                continue
            if len(trimmed) > 200:
                continue
            # Reject information questions only; directive questions survive.
            # Paired quotes are stripped first — nonEmptyLines only trims
            # whitespace, so a quoted question (“以后怎么提交代码？”) ends with a
            # quote and bypassed the terminal check, letting its marker through.
            question_text = re.sub(r"^[“‘\"'「『]+", "", re.sub(r"[”’\"'」』]+$", "", trimmed))
            if (
                question_text.endswith(("?", "？"))
                and (_INTERROGATIVE_START_RE.search(question_text) or _CJK_INTERROGATIVE_RE.search(question_text))
            ):
                continue
            if not any(p.search(trimmed) for p in _PREF_PATTERNS):
                continue

            clipped = clip(trimmed, 200)
            key = clipped.lower()
            if key in seen:
                continue
            seen.add(key)
            prefs.append(clipped)

            # Cap per user block to avoid pasting long rule lists as many prefs.
            per_block += 1
            if per_block >= 1:
                break

    return prefs[:10]


def dedup_preferences_against_goals(prefs: list[str], goals: list[str]) -> list[str]:
    """Remove preferences that duplicate goals (case-insensitive, trimmed)."""
    goal_set = {g.strip().lower() for g in goals}
    return [p for p in prefs if p.strip().lower() not in goal_set]


# ── commits (upstream extract/commits.ts) ────────────────────────────────────


@dataclass(frozen=True)
class CommitInfo:
    hash: str | None
    message: str
    source_index: int | None = None


# Match short hash from git output — only as fallback after bracket/range patterns fail.
# Requires 8+ hex chars to reduce false positives from random hex in tool output.
_HASH_RE = re.compile(r"\b([0-9a-f]{8,12})\b")

# git's success line: `[branch ab12cd34] subject text`.
# The bracket head is free-form — first commits print
# `[main (root-commit) ab12cd34] …`, detached HEAD prints
# `[detached HEAD ab12cd34] …`. Scoped to actual git-commit invocations
# by the caller, so the loose prefix cannot misfire elsewhere.
_OUTPUT_COMMIT_RE = re.compile(r"\[(?:[^\]\n]*\s)?([0-9a-f]{7,12})\]\s+(.+)")

# git refused to commit — not a commit artifact even though the command matched.
_NOTHING_TO_COMMIT_RE = re.compile(r"nothing(?: to commit| added to commit but untracked)|no changes added to commit")

# Upstream: /<<-?\s*("|')?([A-Za-z_][A-Za-z0-9_]*)\1/ — quoted delimiter must close with the same quote.
_HEREDOC_START_RE = re.compile(r"<<-?\s*(\"|')?([A-Za-z_][A-Za-z0-9_]*)\1")


def _first_line_of(text: str) -> str:
    parts = re.split(r"\\n|\n", text)
    return parts[0].strip() if parts else ""


def _clean_message(msg: str) -> str:
    return msg.replace('\\"', '"').replace("\\'", "'").strip()


def _tokenize_command(cmd: str) -> list[str]:
    """Tokenize a shell command respecting quotes and `\\`-newline continuations.

    Quoted segments stay single tokens so `grep "git commit -m 'x'"` cannot
    masquerade as a git invocation. Bare newlines are kept as their own token
    so multi-line scripts split into segments (a `\\`-continuation still joins).
    """
    joined = re.sub(r"\\\s*\n", " ", cmd)
    tokens: list[str] = []
    cur = ""
    quote: str | None = None
    for c in joined:
        if quote:
            if c == quote:
                quote = None
            cur += c
            continue
        if c in ('"', "'"):
            quote = c
            cur += c
            continue
        if c == "\n":
            if cur:
                tokens.append(cur)
                cur = ""
            tokens.append("\n")
            continue
        if c.isspace():
            if cur:
                tokens.append(cur)
                cur = ""
            continue
        cur += c
    if cur:
        tokens.append(cur)
    return tokens


def _strip_heredoc_bodies(cmd: str) -> str:
    """Remove heredoc bodies from a command so their contents cannot leak into
    token-based commit detection. Delimiter start lines are kept; body lines
    between them are dropped."""
    out: list[str] = []
    delim: str | None = None
    for line in cmd.split("\n"):
        if delim is not None:
            if line.strip() == delim:
                delim = None
            continue
        m = _HEREDOC_START_RE.search(line)
        if m:
            delim = m.group(2)
        out.append(line)
    return "\n".join(out)


_SHELL_CONTROL = frozenset({"&&", "||", ";", "|", "&", "\n"})


def _unquote_token(t: str) -> str:
    """Strip one layer of shell quotes from a token — the tokenizer keeps them."""
    if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")):
        return t[1:-1]
    return t


def _is_dry_run_token(t: str) -> bool:
    """`--dry-run`/`-n` flag a commit that never happened; quoted forms too."""
    u = _unquote_token(t)
    return u == "--dry-run" or u == "-n"


# Exec wrappers / VAR=value assignments before the binary don't change the command.
_EXEC_WRAPPER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_EXEC_WRAPPERS = frozenset({"sudo", "env", "time", "nice", "nohup", "command", "exec"})


def _segment_head_is_git(tokens: list[str], start: int) -> bool:
    """Is the token at `start` (after skipping assignments/wrappers) a git binary?"""
    k = start
    while k < len(tokens):
        u = _unquote_token(tokens[k])
        if _EXEC_WRAPPER_RE.search(u) or u in _EXEC_WRAPPERS:
            k += 1
            continue
        break
    if k >= len(tokens):
        return False
    u = _unquote_token(tokens[k])
    return u == "git" or u.endswith("/git")


def _segment_start_of(tokens: list[str], i: int) -> int:
    """Index where the shell segment containing token `i` starts."""
    for j in range(i - 1, -1, -1):
        if tokens[j] in _SHELL_CONTROL:
            return j + 1
    return 0


def _segment_invokes_commit(tokens: list[str]) -> bool:
    """Does this single-segment token list invoke `git commit` (not --dry-run)?"""
    for i, token in enumerate(tokens):
        if token != "commit":
            continue
        # The command word must open the segment: `echo git commit -m x` is an
        # echo, not a commit. Assignments (VAR=…) and exec wrappers (sudo, env,
        # …) are skipped — they don't change the command.
        if not _segment_head_is_git(tokens, _segment_start_of(tokens, i)):
            continue
        if any(_is_dry_run_token(t) for t in tokens):
            continue
        return True
    return False


def _commit_segments(cmd: str) -> list[list[str]]:
    """Token segments of actual `git commit` invocations, one per invocation."""
    tokens = _tokenize_command(_strip_heredoc_bodies(cmd))
    segments: list[list[str]] = []
    for i, token in enumerate(tokens):
        if token != "commit":
            continue
        # Reject --dry-run: flags a commit that never happened. Compare with
        # quotes stripped — the tokenizer keeps them, and `'--dry-run'` must
        # not slip past the check.
        seg_end = next((k for k in range(i + 1, len(tokens)) if tokens[k] in _SHELL_CONTROL), -1)
        segment = tokens[_segment_start_of(tokens, i) : len(tokens) if seg_end == -1 else seg_end]
        if not _segment_head_is_git(tokens, _segment_start_of(tokens, i)):
            continue
        if any(_is_dry_run_token(t) for t in segment):
            continue
        segments.append(segment)
    return segments


def _is_git_commit_command(cmd: str) -> bool:
    """Was this command an actual `git commit` invocation?"""
    return len(_commit_segments(cmd)) > 0


def _heredoc_subject(body: str) -> str | None:
    """Extract the subject (first non-comment, non-empty line) from a heredoc body."""
    for raw in body.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        return line
    return None


_STDIN_FLAG_RE = re.compile(r"(?:^|\s)(?:-F|--file)(?:=|\s+)-(?=\s|$)|(?:^|\s)--stdin(?:\s|$)")
_HEREDOC_RE = re.compile(r"<<-?\s*(\"|')?([A-Za-z_][A-Za-z0-9_]*)\1\s*\n([\s\S]*?)\n[ \t]*\2[ \t]*(?:\n|$)")


def _extract_heredoc_message(cmd: str) -> str | None:
    """Extract the commit message from a `… commit … -F - <<DELIM … DELIM` heredoc
    in the raw command text. Returns None when there is no `-F -`/`--file=-`
    heredoc.

    Scoped to the commit's own stdin flag: an earlier command in the same bash
    call may use its own heredoc (`cat > notes.md <<'EOF' …`) or even its own
    stdin flag, which must not donate its body as the commit message. Each
    `-F -`/`--file`/`--stdin` flag is accepted only when the shell segment
    ending at it invokes `git commit` — only heredocs starting after such a
    flag belong to this commit.
    """
    for m in _STDIN_FLAG_RE.finditer(cmd):
        flag_idx = m.start()
        # Shell segment ending at this flag must invoke git commit; otherwise
        # the flag (and its heredoc) belongs to an earlier command. Tokenizing
        # is quote-aware, so a flag inside a quoted string can never qualify.
        before = _strip_heredoc_bodies(cmd[:flag_idx])
        tokens = _tokenize_command(before)
        seg_start = 0
        for k, t in enumerate(tokens):
            if t in _SHELL_CONTROL:
                seg_start = k + 1
        if not _segment_invokes_commit(tokens[seg_start:]):
            continue
        hm = _HEREDOC_RE.search(cmd[flag_idx:])
        if not hm:
            continue
        return _heredoc_subject(hm.group(3))
    return None


def _extract_dash_m_message(cmd: str) -> str | None:
    """Extract the message from a `-m`/`--message` flag, position-independent.

    Scoped to the commit invocation's own token segment: an `-m` belonging to
    a later command (`… && docker run -m 2g img`) or inside a heredoc body must
    not shadow the real message (or invent one for a `-F -` commit).
    """
    dash_m = re.compile(r"""(?:^|\s)-m\s+(?:"((?:[^"\\]|\\.)*")|'((?:[^'\\]|\\.)*)'|(\S+))""")
    long_message = re.compile(
        r"""(?:^|\s)--message(?:=|\s+)(?:"((?:[^"\\]|\\.)*")|'((?:[^'\\]|\\.)*)'|(\S+))"""
    )
    for segment in _commit_segments(cmd):
        text = " ".join(segment)
        m = dash_m.search(text) or long_message.search(text)
        if not m:
            continue
        message = _first_line_of(_clean_message(m.group(1) or m.group(2) or m.group(3) or ""))
        if message:
            return message
    return None


def _extract_hash_from_output(text: str) -> str | None:
    """Extract commit hash from git output text (tool_result or bash output)."""
    bracket = re.search(r"\[(?:[^\]\n]*\s)?([0-9a-f]{7,12})\]", text)
    if bracket:
        return bracket.group(1)
    range_match = re.search(r"\b([0-9a-f]{7,12})\.\.([0-9a-f]{7,12})\b", text)
    if range_match:
        return range_match.group(2)
    plain = _HASH_RE.search(text)
    if plain:
        return plain.group(1)
    return None


def _extract_output_subject(output: str) -> dict[str, str] | None:
    """Extract the subject from git's success line `[branch hash] subject`."""
    m = _OUTPUT_COMMIT_RE.search(output)
    if not m:
        return None
    subject = _first_line_of(m.group(2))
    return {"hash": m.group(1), "subject": subject} if subject else None


def _extract_from_commit_command(cmd: str, output: str) -> dict[str, object]:
    """Try to recover the commit message from a git commit command + its output."""
    if not _is_git_commit_command(cmd):
        return {}
    if _NOTHING_TO_COMMIT_RE.search(output):
        return {"failed": True}

    # 1. -m flag (subject)
    dash_m = _extract_dash_m_message(cmd)
    if dash_m:
        return {"message": dash_m}

    # 2. -F - / --file=- heredoc body (subject)
    heredoc = _extract_heredoc_message(cmd)
    if heredoc:
        return {"message": heredoc}

    # 3. git's success line in the output (covers --file=<path>, wrappers, -q gaps)
    from_output = _extract_output_subject(output)
    if from_output:
        return {"message": from_output["subject"]}

    # 4. Known hash but unrecoverable message → stable placeholder. Without a
    #    hash (quiet/suppressed output) there is nothing recordable — drop.
    if _extract_hash_from_output(output):
        return {"message": "(message not captured)"}
    return {}


def _try_extract(cmd: str, output: str) -> dict[str, str | None] | None:
    """Commit info from a command + the output of its execution, if any."""
    extracted = _extract_from_commit_command(cmd, output)
    if extracted.get("failed") or not extracted.get("message"):
        return None
    return {"hash": _extract_hash_from_output(output), "message": str(extracted["message"])}


def extract_commits(blocks: tuple[NormalizedBlock, ...]) -> list[CommitInfo]:
    """Extract git commits from bash tool calls, bash execution messages, and
    user messages that wrap bash execution output (post-convertToLlm).
    """
    commits: list[CommitInfo] = []

    def add_commit(hash: str | None, message: str, source_index: int | None = None) -> None:
        key = f"{hash or ''}::{message}"
        if not any(f"{c.hash or ''}::{c.message}" == key for c in commits):
            commits.append(CommitInfo(hash=hash, message=message, source_index=source_index))

    for i, b in enumerate(blocks):
        # ── Case 1: tool_call (agent calls bash tool) ──
        if b.kind == "tool_call" and b.name == "bash":
            args = b.args or {}
            command = args.get("command")
            cmd = command if isinstance(command, str) else ""
            if not _is_git_commit_command(cmd):
                continue

            # Pair the command with its own result. Normalized results carry the
            # tool name, so a sibling tool's result — or its error — must not be
            # consumed here: an interleaved foreign error previously killed the
            # commit, and a foreign success line could misattribute hash/message.
            for j in range(i + 1, min(len(blocks), i + 3)):
                r = blocks[j]
                if r.kind != "tool_result":
                    continue
                if r.name != b.name:
                    continue
                if r.is_error:
                    break
                commit = _try_extract(cmd, r.text)
                if commit:
                    message = commit["message"]
                    if isinstance(message, str):
                        add_commit(commit["hash"], message, b.source_index)
                break
            continue

        # ── Case 2: bash execution message ──
        if b.kind == "bash":
            # Nonzero exit → the commit did not happen.
            if b.exit_code is not None and b.exit_code != 0:
                continue
            commit = _try_extract(b.command, b.output)
            if commit:
                message = commit["message"]
                if isinstance(message, str):
                    add_commit(commit["hash"], message, b.source_index)
            continue

        # ── Case 3: user message wrapping a bash execution (post-convertToLlm) ──
        if b.kind == "user":
            # Detect "Ran `git commit …`" pattern in user text
            ran_cmd = re.search(r"Ran\s+`((?:[^`\\]|\\.)*)`", b.text)
            if not ran_cmd:
                continue
            if not _is_git_commit_command(ran_cmd.group(1)):
                continue
            # Extract output from the code block following the command
            code_block = re.search(r"```\n([\s\S]*?)```", b.text)
            output = code_block.group(1) if code_block else ""
            commit = _try_extract(ran_cmd.group(1), output)
            if commit:
                message = commit["message"]
                if isinstance(message, str):
                    add_commit(commit["hash"], message, b.source_index)

    return commits


def format_commits(commits: list[CommitInfo], limit: int = 8) -> list[str]:
    lines: list[str] = []
    items = commits[-limit:]  # keep most recent
    for c in items:
        prefix = f"{c.hash}: " if c.hash else ""
        ref = f" (#{c.source_index})" if c.source_index is not None else ""
        lines.append(f"{prefix}{c.message}{ref}")
    return lines


# ── files (upstream extract/files.ts) ────────────────────────────────────────


@dataclass
class FileActivity:
    read: set[str] = field(default_factory=set)
    modified: set[str] = field(default_factory=set)
    created: set[str] = field(default_factory=set)
    git_tags: dict[str, str] | None = None


FILE_READ_TOOLS = frozenset({"Read", "read_file", "View", "read", "view"})

FILE_WRITE_TOOLS = frozenset({"Edit", "Write", "edit", "write", "edit_file", "write_file", "MultiEdit"})

# Pi never exposes a "createdFiles" field — Write operations are tracked as modified.
# FILE_CREATE_TOOLS kept as empty set for forward-compat if Pi adds a creation signal.
FILE_CREATE_TOOLS: frozenset[str] = frozenset()


def _display_path(abs_path: str, cwd: str | None = None) -> str:
    """Display form of a canonical absolute path: relative to the session cwd
    when inside it, absolute otherwise. Forward slashes on all platforms."""
    if cwd:
        rel = posixpath.relpath(abs_path, cwd)
        if rel and rel != ".." and not rel.startswith("../") and not posixpath.isabs(rel):
            return rel
    return abs_path


def _is_outside_cwd(display: str) -> bool:
    return display.startswith("/") or bool(re.match(r"^[A-Za-z]:/", display))


def _rank_by_cwd(paths: set[str]) -> set[str]:
    """Rank in-cwd files before outside-cwd ones. Stable within each group —
    recency order from the touch collector is preserved."""
    return set([p for p in paths if not _is_outside_cwd(p)] + [p for p in paths if _is_outside_cwd(p)])

def _sanitize_reference(raw: str) -> str:
    """Path cleanup ported from pi-files-touched (sanitizeReference/stripLineSuffix).

    Tool args carry raw strings: surrounding quotes/brackets, trailing
    punctuation, and editor line suffixes (`a.ts:10`, `a.ts:10-40`, `a.ts#L10`).
    Without stripping, `src/a.ts:10-40` and `/repo/src/a.ts` coexist as phantom
    duplicates that defeat display trimming and cross-compaction dedup.
    """
    value = raw.strip()
    if not value:
        return value
    first = value[0]
    last = value[-1]
    if first in "\"'`(<[" or last in "\"'`>);).,;:\\]":
        value = re.sub(r'^["\'`(<[]+', "", value)
        value = re.sub(r'[>"\'`,;).\\\]]+$', "", value)
        value = re.sub(r"[.,;:]+$", "", value)
    return value


def _strip_line_suffix(value: str) -> str:
    if "#" not in value and ":" not in value:
        return value
    result = re.sub(r"#L\d+(C\d+)?$", "", value, flags=re.IGNORECASE)
    last_separator = max(result.rfind("/"), result.rfind("\\"))
    segment_start = last_separator + 1 if last_separator >= 0 else 0
    segment = result[segment_start:]
    colon_index = segment.find(":")
    if colon_index >= 0 and (colon_index + 1 < len(segment)) and segment[colon_index + 1].isdigit():
        return result[: segment_start + colon_index]
    last_colon = result.rfind(":")
    if last_colon > last_separator:
        suffix = result[last_colon + 1 :]
        if re.fullmatch(r"\d+(?::\d+)?", suffix):
            result = result[:last_colon]
    return result


def _strip_read_slice_suffix(p: str) -> str:
    return re.sub(r":(\d+)-(\d+)$", "", p)


def _to_lookup_path(p: str, cwd: str | None = None) -> str:
    # Clean raw tool-arg strings first (quotes, trailing punctuation, editor
    # `:line`/`:start-end`/`#L` suffixes) so they resolve to the same absolute
    # form the file-touch collector produces.
    cleaned = _strip_line_suffix(_sanitize_reference(_strip_read_slice_suffix(p)))
    slashed = cleaned.replace("\\", "/")
    if slashed.startswith("/") or re.match(r"^[A-Za-z]:/", slashed):
        return slashed
    if cwd:
        return posixpath.normpath(posixpath.join(cwd.replace("\\", "/"), cleaned)).replace("\\", "/")
    return cleaned


def extract_files(
    blocks: tuple[NormalizedBlock, ...],
    file_ops: FileOps | None = None,
    touched: Sequence["FilesTouchedEntry"] = (),
    git_tags: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> FileActivity:
    """Extract per-file activity from blocks, file-ops seeds and touch records
    (upstream ``extractFiles``)."""
    # Canonicalize seeds through cwd so relative Pi fileOps entries and legacy
    # relative tool-arg paths resolve to the same absolute form the file-touch
    # collector produces — otherwise "src/a.ts" and "/repo/src/a.ts" coexist as
    # phantom duplicates and break longestCommonDirPrefix display trimming.

    def canon(p: str) -> str:
        return _to_lookup_path(p, cwd)

    act = FileActivity()

    # Seed the touch collector first: its output is recency-ordered (most
    # recent first), so the per-category cap keeps the latest touches rather
    # than Pi's unordered fileOps lists. fileOps entries append after — they
    # add files the collector did not model, never reorder it.
    for t in touched:
        if t.last_operation == "delete":
            continue
        if "write" in t.operations or "edit" in t.operations or "move" in t.operations:
            act.modified.add(t.path)
        elif "read" in t.operations:
            act.read.add(t.path)
    if file_ops:
        for p in file_ops.read_files:
            act.read.add(canon(p))
        for p in file_ops.modified_files:
            act.modified.add(canon(p))
        for p in file_ops.created_files:
            act.created.add(canon(p))

    # Legacy name/path-args scan — fallback for tools the touch collector does
    # not model (e.g. custom extensions writing via path-like args).
    for b in blocks:
        if b.kind != "tool_call":
            continue
        args = b.args or {}
        path: str | None = None
        for key in ("path", "file_path", "filePath", "file"):
            value = args.get(key)
            if isinstance(value, str):
                path = value
                break
        if not path:
            continue
        c = canon(path)
        if b.name in FILE_READ_TOOLS:
            act.read.add(c)
        if b.name in FILE_WRITE_TOOLS:
            act.modified.add(c)
        if b.name in FILE_CREATE_TOOLS:
            act.created.add(c)

    # Git grounding: a written/edited file git reports as untracked was created
    # in this session — surface it under Created instead of Modified.
    if git_tags:
        for p in list(act.modified):
            if git_tags.get(_to_lookup_path(p, cwd)) == "new":
                act.modified.discard(p)
                act.created.add(p)

    # A file that was modified is never interesting as "read"
    for p in list(act.modified):
        act.read.discard(p)

    # Annotate using the canonical (absolute) paths — the git status lookup
    # needs the full path; keys are the display paths.
    if git_tags:
        annotations: dict[str, str] = {}

        def collect(paths: set[str], allow_new: bool) -> None:
            for p in paths:
                tag = git_tags.get(_to_lookup_path(p, cwd))
                if not tag or (tag == "new" and not allow_new):
                    continue
                annotations[_display_path(p, cwd)] = tag

        collect(act.modified, True)
        collect(act.created, True)
        collect(act.read, False)
        if annotations:
            act.git_tags = annotations

    # Display relative to cwd; outside-cwd files rank last.
    act.read = _rank_by_cwd({_display_path(p, cwd) for p in act.read})
    act.modified = _rank_by_cwd({_display_path(p, cwd) for p in act.modified})
    act.created = _rank_by_cwd({_display_path(p, cwd) for p in act.created})
    return act


def format_file_list(category: str, paths: list[str], limit: int, total: int | None = None) -> str:
    """Render one file category as a single section item: a `Name (n):` header
    followed by one path per line (indented so merge parser recognizes them as
    continuation lines). Entries carry trailing commas so the list still parses
    after `sectionOf` rejoins continuation lines during cross-compaction merge.
    """
    shown = paths[:limit]
    count = total if total is not None else len(paths)
    lines = [f"{category} ({count}):", *[f"  {p}," for p in shown]]
    if count > len(shown):
        lines.append(f"  (+{count - len(shown)} more)")
    return "\n".join(lines)


# ── outstanding context (upstream core/build-sections.ts) ────────────────────

_BLOCKER_RE = re.compile(
    r"\b(fail(ed|s|ure|ing)?|broken|cannot|can't|won't work|does not work|doesn't work|still (broken|failing|wrong)"
    r"|blocked|blocker|not (fixed|resolved|working)|crash(es|ed|ing)?)\b",
    re.IGNORECASE,
)

# CJK failure/blocker stems — no \b (CJK has no word boundaries). Kept to
# unambiguous failure words; conversational hedges like 不行 and 不对 are
# excluded to avoid chit-chat matches.
_BLOCKER_CJK_RE = re.compile(r"失败|报错|错误|卡住|崩溃")

# Benign technical compounds that contain a failure stem but describe
# mechanism, not malfunction ("add error handling" is not a blocker).
# Stripped before the stem test, so a line only flags on a *residual* stem:
# a line with both ("the error handling still 报错") still fires via 报错.
_CJK_BENIGN_RE = re.compile(r"错误(?:处理|信息|消息|码|类型|日志|堆栈)|失败(?:重试|率)")

# Sentence-like start: capital letter, code identifier, quote, CJK bracket —
# or any CJK character (CJK sentences start with a han character, not ASCII
# capitals). 【/『/「 lead bracketed CJK headings like 【报错】服务启动失败.
_SENTENCE_START_RE = re.compile(r"^\s*[\"'`*_【『「]?[A-Z`\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

_OUTSTANDING_CLIP = 200


@dataclass(frozen=True)
class OutstandingError:
    """A failed tool result candidate for the outstanding-context section."""

    name: str
    index: int
    command: str | None
    paths: set[str]
    text: str


@dataclass(frozen=True)
class OutstandingSuccess:
    """A later successful tool result that may extinguish an error."""

    name: str
    index: int
    command: str | None
    paths: set[str]

# Bounds for path-token scanning: tool results can carry multi-megabyte
# encoded blobs, so neither the scanned length nor the collected token set
# may grow without bound.
_MAX_PATH_TOKENS = 200
_PATH_SCAN_HEAD = 8000
_PATH_SCAN_TAIL = 8000


def path_tokens(text: str) -> set[str]:
    """Path-like tokens (`src/a.ts`, `/repo/b.md`) used to match an error to its retry."""
    out: set[str] = set()

    def scan(chunk: str) -> None:
        # Scan each token once without overlapping repetitions that backtrack on encoded blobs.
        for m in re.finditer(r"(?<![A-Za-z0-9_.$/-])[A-Za-z0-9_.$/-]*(?=[A-Za-z0-9_-])\.[A-Za-z0-9]{1,5}\b", chunk):
            out.add(m.group(0).lower())
            if len(out) >= _MAX_PATH_TOKENS:
                break

    if len(text) <= _PATH_SCAN_HEAD + _PATH_SCAN_TAIL:
        scan(text)
    else:
        scan(text[:_PATH_SCAN_HEAD])
        if len(out) < _MAX_PATH_TOKENS:
            scan(text[-_PATH_SCAN_TAIL:])
    return out


def _extract_outstanding_context(blocks: tuple[NormalizedBlock, ...]) -> list[str]:
    pending: list[tuple[int, str]] = []
    seen: set[str] = set()

    def push(index: int, text: str) -> None:
        key = text.lower()
        if key in seen:
            return
        seen.add(key)
        pending.append((index, text))

    # An error retried successfully later in the window is resolved, not
    # outstanding. Bash errors extinguish only when the identical command
    # later succeeds — a different command succeeding says nothing about the
    # failure (e.g. tests fail, then `git status` works: the failure stands).
    # Other tools extinguish on a later success sharing a path-like token
    # with the error text (same file fixed); with no path tokens on either
    # side, same-tool success is enough.
    errors: list[OutstandingError] = []
    successes: list[OutstandingSuccess] = []
    last_call_command: dict[str, str] = {}
    for index, b in enumerate(blocks):
        if b.kind == "tool_call":
            if b.name == "bash":
                args = b.args or {}
                command = args.get("command")
                if isinstance(command, str):
                    last_call_command[b.name] = command
            continue
        if b.kind != "tool_result":
            continue
        if b.is_error:
            errors.append(
                OutstandingError(
                    name=b.name,
                    index=index,
                    command=last_call_command.get(b.name),
                    paths=path_tokens(b.text),
                    text=b.text,
                )
            )
        else:
            successes.append(
                OutstandingSuccess(
                    name=b.name,
                    index=index,
                    command=last_call_command.get(b.name),
                    paths=path_tokens(b.text),
                )
            )

    # Other tools extinguish on a later success sharing a path-like token
    # with the error text (same file fixed); only when neither side carries
    # any path token is same-tool success enough — a pathless success says
    # nothing about the file a path-bearing error mentions.
    def is_extinguished(e: OutstandingError) -> bool:
        for s in successes:
            if s.name != e.name or s.index <= e.index:
                continue
            if e.name == "bash":
                return s.command is not None and s.command == e.command
            if e.paths or s.paths:
                return any(p in s.paths for p in e.paths)
            return True
        return False

    for e in errors:
        if is_extinguished(e):
            continue
        push(e.index, f"[{e.name}] {first_line(e.text, _OUTSTANDING_CLIP)}")

    for index, b in enumerate(blocks):
        if b.kind == "tool_result" and b.is_error:
            continue

        if b.kind in ("assistant", "user"):
            for line in non_empty_lines(b.text):
                # Benign-compound strip first: mechanism discussion must not flag.
                scannable = _CJK_BENIGN_RE.sub("", line)
                if not _BLOCKER_RE.search(scannable) and not _BLOCKER_CJK_RE.search(scannable):
                    continue
                # CJK conveys ~2-3x the information per char — 15 is an English floor.
                # A short failure report (失败了) is complete at 3 chars.
                min_length = 2 if _CJK_CHAR_RE.search(line) else 15
                if len(line) < min_length:
                    continue
                # Skip continuation fragments (sub-bullets, parentheticals, dangling clauses)
                if re.match(r"^\s*[-*+>]\s", line):
                    continue
                if re.match(r"^\s*\(", line):
                    continue
                # Require sentence-like start: capital/quote, or any CJK character
                if not _SENTENCE_START_RE.search(line):
                    continue
                clipped = (
                    f"[user] {clip_sentence(line, _OUTSTANDING_CLIP)}"
                    if b.kind == "user"
                    else clip_sentence(line, _OUTSTANDING_CLIP)
                )
                before = len(seen)
                push(index, clipped)
                if len(seen) > before:
                    break

    # Chronological (errors and prose interleaved as they occurred), keep recent.
    pending.sort(key=lambda p: p[0])
    return [p[1] for p in pending[-5:]]


# ── file-touch collector (upstream extract/file-touch.ts) ────────────────────


@dataclass
class FilesTouchedEntry:
    path: str
    operations: set[str]
    last_operation: str
    last_timestamp: int


def _uniq_strings(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        trimmed = value.strip()
        if not trimmed or trimmed in seen:
            continue
        seen.add(trimmed)
        out.append(trimmed)
    return out


def _normalize_path_separators(value: str) -> str:
    return value.replace("\\", "/")


def _normalize_segments(value: str | None) -> str:
    if value is None:
        return ""
    normalized = _normalize_path_separators(value)
    segments: list[str] = []
    for segment in normalized.split("/"):
        if not segment or segment == ".":
            continue
        if segment == "..":
            if segments and segments[-1] != "..":
                segments.pop()
                continue
        segments.append(segment)
    return "/".join(segments)


def _normalize_relative_path(value: str) -> str:
    return _normalize_segments(value.strip())


def _normalize_absolute_path(value: str) -> str:
    normalized = _normalize_path_separators(value.strip())
    windows_match = re.match(r"^([A-Za-z]:)(?:/(.*))?$", normalized)
    if windows_match:
        segments = _normalize_segments(windows_match.group(2) or "")
        return f"{windows_match.group(1)}/{segments}" if segments else f"{windows_match.group(1)}/"
    segments = _normalize_segments(normalized)
    return f"/{segments}" if segments else "/"


def _is_absolute_path(value: str) -> bool:
    normalized = _normalize_path_separators(value.strip())
    return normalized.startswith("/") or bool(re.match(r"^[A-Za-z]:/", normalized))


def _first_defined_string(*values: object) -> str | None:
    for value in values:
        if isinstance(value, str) and value:
            return value
    return None


def _parse_root_prefixed_path(value: str) -> tuple[str, str] | None:
    normalized = _normalize_path_separators(value.strip())
    if not normalized or _is_absolute_path(normalized):
        return None
    match = re.match(r"^([^/:]+):(.*)$", normalized)
    if not match:
        return None
    root = match.group(1)
    if re.match(r"^[A-Za-z]$", root):
        return None
    relative_path = _normalize_relative_path(match.group(2))
    if not relative_path:
        return None
    return (root, relative_path)


def _split_path_segments(value: str) -> list[str]:
    return [s for s in _normalize_path_separators(value).split("/") if s]


def _derive_root_from_absolute_and_relative(abs_path: str, relative_path: str) -> str | None:
    abs_segments = _split_path_segments(_normalize_absolute_path(abs_path))
    rel_segments = _split_path_segments(_normalize_relative_path(relative_path))
    if not rel_segments or len(abs_segments) <= len(rel_segments):
        return None
    for index in range(1, len(rel_segments) + 1):
        if abs_segments[-index] != rel_segments[-index]:
            return None
    derived = abs_segments[: len(abs_segments) - len(rel_segments)]
    first_segment = derived[0] if derived else ""
    if re.match(r"^[A-Za-z]:$", first_segment):
        return "/".join(derived)
    return f"/{'/'.join(derived)}"


def _infer_root_mappings(paths: Sequence[str]) -> dict[str, str]:
    absolute_paths = _uniq_strings([_normalize_absolute_path(p) for p in paths if _is_absolute_path(p)])
    root_refs = [r for r in (_parse_root_prefixed_path(p) for p in paths) if r is not None]
    scores_by_root: dict[str, dict[str, int]] = {}

    for ref in root_refs:
        root, ref_rel = ref
        root_scores = scores_by_root.setdefault(root, {})
        for absolute_path in absolute_paths:
            candidate_root = _derive_root_from_absolute_and_relative(absolute_path, ref_rel)
            if not candidate_root:
                continue
            bonus = 2 if posixpath.basename(candidate_root) == root else 1
            root_scores[candidate_root] = root_scores.get(candidate_root, 0) + bonus

    out: dict[str, str] = {}
    for root, scores in scores_by_root.items():
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if not ranked:
            continue
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            continue
        out[root] = ranked[0][0]
    return out


def _get_current_root_info(cwd: str | None) -> tuple[str, str] | None:
    if not cwd or not _is_absolute_path(cwd):
        return None
    absolute_path = _normalize_absolute_path(cwd)
    return (absolute_path, posixpath.basename(absolute_path))


def _build_root_mappings(paths: Sequence[str], current_root: tuple[str, str] | None) -> dict[str, str]:
    mappings = _infer_root_mappings(paths)
    if current_root:
        mappings[current_root[1]] = current_root[0]
    return mappings


def _is_within_path(file_path: str, root_path: str) -> bool:
    return file_path == root_path or file_path.startswith(f"{root_path}/")


def _find_root_for_absolute_path(
    absolute_path: str, root_mappings: Mapping[str, str]
) -> tuple[str, str] | None:
    normalized_absolute_path = _normalize_absolute_path(absolute_path)
    best_match: tuple[str, str, int] | None = None
    for root, root_path in root_mappings.items():
        if not _is_within_path(normalized_absolute_path, root_path) or normalized_absolute_path == root_path:
            continue
        relative_path = normalized_absolute_path[len(root_path) + 1 :]
        if not relative_path:
            continue
        if best_match is None or len(root_path) > best_match[2]:
            best_match = (root, relative_path, len(root_path))
    return (best_match[0], best_match[1]) if best_match else None


def _normalize_tracked_path(
    path_value: str,
    root_mappings: Mapping[str, str],
    current_root: tuple[str, str] | None,
    sorted_root_keys: Sequence[str] | None = None,
) -> str:
    stripped_path = _strip_read_slice_suffix(path_value.strip())
    if not stripped_path:
        return ""

    root_prefixed = _parse_root_prefixed_path(stripped_path)
    if root_prefixed:
        return f"{root_prefixed[0]}:{root_prefixed[1]}"

    if _is_absolute_path(stripped_path):
        rooted = _find_root_for_absolute_path(stripped_path, root_mappings)
        return f"{rooted[0]}:{rooted[1]}" if rooted else _normalize_absolute_path(stripped_path)

    relative_path = stripped_path
    if current_root and (relative_path == current_root[1] or relative_path.startswith(f"{current_root[1]}/")):
        relative_path = "" if relative_path == current_root[1] else relative_path[len(current_root[1]) + 1 :]

    normalized_relative_path = _normalize_relative_path(relative_path)
    if not normalized_relative_path:
        return current_root[0] if current_root else ""

    keys = sorted_root_keys if sorted_root_keys is not None else sorted(root_mappings.keys(), key=len, reverse=True)
    for root in keys:
        if normalized_relative_path.startswith(f"{root}/"):
            return f"{root}:{normalized_relative_path[len(root) + 1 :]}"

    return f"{current_root[1]}:{normalized_relative_path}" if current_root else normalized_relative_path


def _resolve_canonical_path(
    canonical_path: str, root_mappings: Mapping[str, str], current_root: tuple[str, str] | None
) -> str:
    if not canonical_path:
        return canonical_path
    if _is_absolute_path(canonical_path):
        return _normalize_absolute_path(canonical_path)

    root_prefixed = _parse_root_prefixed_path(canonical_path)
    if root_prefixed:
        root_path = root_mappings.get(root_prefixed[0])
        if root_path is None and current_root and current_root[1] == root_prefixed[0]:
            root_path = current_root[0]
        if not root_path:
            return canonical_path
        return f"{root_path}/{root_prefixed[1]}"

    normalized_relative_path = _normalize_relative_path(canonical_path)
    if not normalized_relative_path:
        return current_root[0] if current_root else canonical_path
    return f"{current_root[0]}/{normalized_relative_path}" if current_root else normalized_relative_path


def _resolve_move_redirect(path_value: str, redirects: Mapping[str, str]) -> str:
    current = path_value
    seen: set[str] = set()
    while current in redirects and current not in seen:
        seen.add(current)
        current = redirects[current]
    return current


def _extract_json_object(text: str, prefix: str) -> dict[str, object] | None:
    trimmed = text.strip()
    if not trimmed.startswith(prefix):
        return None
    json_text = trimmed[len(prefix) :].strip()
    if not json_text.startswith("{"):
        return None
    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_json_object_anywhere(text: str, prefix: str) -> dict[str, object] | None:
    idx = text.find(prefix)
    if idx == -1:
        return None
    after = text[idx + len(prefix) :].strip()
    if not after.startswith("{"):
        return None
    try:
        parsed = json.loads(after)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_file_actions_from_json(args: Mapping[str, object]) -> dict[str, object] | None:
    action = args.get("action") if isinstance(args.get("action"), str) else ""
    target_path = args.get("path") if isinstance(args.get("path"), str) else None
    new_path = args.get("new_path") if isinstance(args.get("new_path"), str) else None
    if action == "create" and target_path:
        return {"kind": "touch", "path": target_path, "operation": "write"}
    if action == "delete" and target_path:
        return {"kind": "touch", "path": target_path, "operation": "delete"}
    if action == "move" and target_path and new_path:
        return {"kind": "move", "from": target_path, "to": new_path}
    return None


def _action_already_captured(existing: Sequence[Mapping[str, object]], action: Mapping[str, object]) -> bool:
    for a in existing:
        if a.get("kind") != action.get("kind"):
            continue
        if action["kind"] == "move" and a["kind"] == "move":
            if a.get("from") == action.get("from") and a.get("to") == action.get("to"):
                return True
        elif action["kind"] == "touch" and a["kind"] == "touch":
            if a.get("path") == action.get("path") and a.get("operation") == action.get("operation"):
                return True
    return False


def _extract_cli_named_arg(cmd: str, key: str) -> str | None:
    escaped_key = re.escape(key)
    match = re.search(rf"(?:^|\s){escaped_key}=(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if not match:
        return None
    return _first_defined_string(*match.groups())


def _command_starts_with(cmd: str, name: str) -> bool:
    trimmed = cmd.strip()
    return trimmed == name or trimmed.startswith(f"{name} ")


def _extract_read_path_from_cli_command(cmd: str) -> str | None:
    read_file_match = re.search(r"(?:^|\s)read_file\s+.*?\bpath=(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if read_file_match:
        return _strip_read_slice_suffix(_first_defined_string(*read_file_match.groups()) or "")
    simple_read_match = re.match(r"^(?:read|cat)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", cmd)
    if simple_read_match:
        return _strip_read_slice_suffix(_first_defined_string(*simple_read_match.groups()) or "")
    return None


def _tokenize_shell_command(cmd: str) -> list[str]:
    tokens: list[str] = []
    current = ""
    quote: str | None = None
    escaped = False

    def flush() -> None:
        nonlocal current
        if current:
            tokens.append(current)
            current = ""

    for index, char in enumerate(cmd):
        next_char = cmd[index + 1] if index + 1 < len(cmd) else ""
        if escaped:
            current += char
            escaped = False
            continue
        if quote:
            if quote == '"' and char == "\\":
                escaped = True
                continue
            if char == quote:
                quote = None
                continue
            current += char
            continue
        if char == "\\":
            escaped = True
            continue
        if char in ('"', "'"):
            quote = char
            continue
        if char in ("\r", "\n"):
            flush()
            tokens.append(";")
            continue
        if char.isspace():
            flush()
            continue
        if char == ";":
            flush()
            tokens.append(char)
            continue
        if char in ("&", "|") and next_char == char:
            flush()
            tokens.append(char + next_char)
            index += 1
            continue
        if char in ("&", "|"):
            flush()
            tokens.append(char)
            continue
        current += char
    flush()
    return tokens


def _split_shell_commands(cmd: str) -> list[list[str]]:
    commands: list[list[str]] = []
    current: list[str] = []
    for token in _tokenize_shell_command(cmd):
        if token in (";", "&&", "||", "|", "&"):
            if current:
                commands.append(current)
                current = []
            continue
        current.append(token)
    if current:
        commands.append(current)
    return commands


def _strip_shell_command_wrappers(tokens: Sequence[str]) -> list[str]:
    current = list(tokens)
    while current and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*", current[0]):
        current = current[1:]
    for wrapper in ("command", "env", "noglob", "sudo"):
        if not current or current[0] != wrapper:
            continue
        current = current[1:]
        while current and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*", current[0]):
            current = current[1:]
    return current


def _extract_shell_operands(tokens: Sequence[str]) -> list[str]:
    operands: list[str] = []
    allow_flags = True
    for token in tokens:
        if allow_flags and token == "--":
            allow_flags = False
            continue
        if allow_flags and token.startswith("-"):
            continue
        operands.append(token)
    return operands


def _extract_head_tail_read_operands(tokens: Sequence[str]) -> list[str]:
    operands: list[str] = []
    allow_flags = True
    skip_next_option_value = False
    for token in tokens:
        if skip_next_option_value:
            skip_next_option_value = False
            continue
        if allow_flags and token == "--":
            allow_flags = False
            continue
        if allow_flags and token in ("-n", "-c", "--lines", "--bytes"):
            skip_next_option_value = True
            continue
        if allow_flags and (token.startswith("-") or re.match(r"^[+]\d+[bcflkm]?$", token)):
            continue
        operands.append(token)
    return operands


def _is_ignored_redirect_target(value: str) -> bool:
    return value in ("/dev/null", "/dev/stderr", "/dev/stdout")


def _is_literal_shell_path_operand(value: str) -> bool:
    return not re.search(r"[`$]", value) and not value.startswith("<(") and not value.startswith(">(")


def _push_shell_touch(actions: list[dict[str, object]], path_value: str, operation: str) -> None:
    if _is_literal_shell_path_operand(path_value):
        actions.append({"kind": "touch", "path": path_value, "operation": operation})


def _push_shell_move(actions: list[dict[str, object]], from_path: str, to_path: str) -> None:
    if _is_literal_shell_path_operand(from_path) and _is_literal_shell_path_operand(to_path):
        actions.append({"kind": "move", "from": from_path, "to": to_path})


def _extract_redirect_write_targets(tokens: Sequence[str], actions: list[dict[str, object]]) -> None:
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in (">", ">>", "2>", "2>>"):
            if i + 1 < len(tokens) and not _is_ignored_redirect_target(tokens[i + 1]):
                if tokens[i + 1] == "|":
                    if i + 2 < len(tokens) and not _is_ignored_redirect_target(tokens[i + 2]):
                        _push_shell_touch(actions, tokens[i + 2], "write")
                    i += 2
                else:
                    _push_shell_touch(actions, tokens[i + 1], "write")
                    i += 1
            else:
                i += 1
            continue
        if (token.startswith(">>") or token.startswith("2>>")) and len(token) > (3 if token.startswith("2") else 2):
            target = token[3:] if token.startswith("2") else token[2:]
            if not _is_ignored_redirect_target(target):
                _push_shell_touch(actions, target, "write")
            i += 1
            continue
        if (token.startswith(">") or token.startswith("2>")) and len(token) > (2 if token.startswith("2") else 1):
            target = token[2:] if token.startswith("2") else token[1:]
            if not _is_ignored_redirect_target(target):
                _push_shell_touch(actions, target, "write")
            i += 1
            continue
        i += 1


def _looks_like_sed_expression(value: str) -> bool:
    return bool(
        re.match(r"^[sy]([^A-Za-z0-9\s]).*?\1.*?\1", value)
        or re.match(r"^/.+/", value)
        or re.match(r"^\d+[,\d]*[acdipqs]?$", value)
    )


def _strip_redirect_tokens(tokens: Sequence[str]) -> list[str]:
    result: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in (">", ">>", "2>", "2>>", ">|", "<"):
            i += 2
            continue
        if token in ("<<", "<<-", "<<~"):
            i += 2
            continue
        if token.startswith((">>", ">", "2>>", "2>", "<<", "<")):
            i += 1
            continue
        result.append(token)
        i += 1
    return result


def _file_touch_strip_heredoc_bodies(cmd: str) -> str:
    """File-touch variant: keeps the line after a heredoc closes, joined with
    a `; ` prefix (upstream ``file-touch.ts`` stripHeredocBodies)."""
    lines = cmd.split("\n")
    result: list[str] = []
    terminator: str | None = None
    just_closed_heredoc = False
    for line in lines:
        if terminator is not None:
            if line.strip() == terminator:
                terminator = None
                just_closed_heredoc = True
            continue
        match = re.search(r"<<-?\s*(?:['\"](\w+)['\"]|(\w+))", line)
        if match:
            terminator = match.group(1) if match.group(1) is not None else match.group(2)
        if just_closed_heredoc:
            result.append("; " + line)
            just_closed_heredoc = False
        else:
            result.append(line)
    return "\n".join(result)


def _parse_bash_actions(cmd: str) -> list[dict[str, object]]:
    actions: list[dict[str, object]] = []
    for tokens in _split_shell_commands(_file_touch_strip_heredoc_bodies(cmd)):
        _extract_redirect_write_targets(tokens, actions)
        command = _strip_shell_command_wrappers(_strip_redirect_tokens(tokens))
        if not command:
            continue
        if command[0] == "git" and command[1] == "mv":
            operands = _extract_shell_operands(command[2:])
            if len(operands) == 2:
                _push_shell_move(actions, operands[0], operands[1])
            continue
        if command[0] == "git" and command[1] == "rm":
            for operand in _extract_shell_operands(command[2:]):
                _push_shell_touch(actions, operand, "delete")
            continue
        if command[0] == "mv":
            operands = _extract_shell_operands(command[1:])
            if len(operands) == 2:
                _push_shell_move(actions, operands[0], operands[1])
            continue
        if command[0] in ("rm", "trash", "trash-put", "unlink"):
            for operand in _extract_shell_operands(command[1:]):
                _push_shell_touch(actions, operand, "delete")
            continue
        if command[0] == "sed":
            if any(re.match(r"^-i", t) for t in command):
                has_explicit_expr = any(t in ("-e", "-f") for t in command)
                operands = _extract_shell_operands(command[1:])
                file_operands = operands if has_explicit_expr else operands[1:]
                for operand in file_operands:
                    if not _looks_like_sed_expression(operand):
                        _push_shell_touch(actions, operand, "edit")
            continue
        if command[0] in ("cp", "rsync"):
            operands = _extract_shell_operands(command[1:])
            if len(operands) >= 2:
                _push_shell_touch(actions, operands[-1], "write")
            continue
        if command[0] == "tee":
            for operand in _extract_shell_operands(command[1:]):
                _push_shell_touch(actions, operand, "write")
            continue
        if command[0] == "touch":
            for operand in _extract_shell_operands(command[1:]):
                _push_shell_touch(actions, operand, "write")
            continue
        if command[0] == "patch":
            operands = _extract_shell_operands(command[1:])
            if len(operands) >= 1:
                _push_shell_touch(actions, operands[0], "edit")
            continue
        if command[0] == "curl":
            for i in range(1, len(command)):
                if command[i] in ("-o", "--output") and i + 1 < len(command):
                    _push_shell_touch(actions, command[i + 1], "write")
                    break
            continue
        if command[0] == "wget":
            for i in range(1, len(command)):
                if command[i] in ("-O", "--output-document") and i + 1 < len(command):
                    _push_shell_touch(actions, command[i + 1], "write")
                    break
            continue
        if command[0] == "cat":
            for operand in _extract_shell_operands(command[1:]):
                _push_shell_touch(actions, operand, "read")
            continue
        if command[0] in ("head", "tail"):
            for operand in _extract_head_tail_read_operands(command[1:]):
                _push_shell_touch(actions, operand, "read")
            continue
    return actions


def _parse_rp_exec_actions(cmd: str) -> list[dict[str, object]]:
    normalized = cmd.strip()
    if not normalized:
        return []
    actions: list[dict[str, object]] = []

    def build_read(args: Mapping[str, object]) -> dict[str, object] | None:
        if isinstance(args.get("path"), str):
            return {"kind": "touch", "path": _strip_read_slice_suffix(cast(str, args["path"])), "operation": "read"}
        return None

    def build_apply_edits(args: Mapping[str, object]) -> dict[str, object] | None:
        if isinstance(args.get("path"), str):
            return {"kind": "touch", "path": cast(str, args["path"]), "operation": "edit"}
        return None

    json_searches: list[tuple[str, Callable[[Mapping[str, object]], dict[str, object] | None]]] = [
        ("call read_file", build_read),
        ("call apply_edits", build_apply_edits),
        ("call file_actions", _extract_file_actions_from_json),
    ]

    # Per-line: each line independently (covers >99% of real input where
    # JSON objects are single-line).
    for line in re.split(r"\r?\n", normalized):
        trimmed_line = line.strip()
        if not trimmed_line:
            continue
        for prefix, build in json_searches:
            args = _extract_json_object(trimmed_line, prefix)
            if args:
                action = build(args)
                if action:
                    actions.append(action)

    # Full-string fallback: search the entire normalized input for patterns
    # that may span lines (multi-line JSON objects). Only add actions not
    # already captured by the per-line scan.
    for prefix, build in json_searches:
        args = _extract_json_object_anywhere(normalized, prefix)
        if args:
            action = build(args)
            if action and not _action_already_captured(actions, action):
                actions.append(action)

    # Also scan for CLI-style patterns (on the full string, not per-line).
    if _command_starts_with(normalized, "apply_edits"):
        target_path = _extract_cli_named_arg(normalized, "path")
        if target_path:
            actions.append({"kind": "touch", "path": target_path, "operation": "edit"})

    if _command_starts_with(normalized, "file_actions"):
        action_kind = _extract_cli_named_arg(normalized, "action")
        target_path = _extract_cli_named_arg(normalized, "path")
        new_path = _extract_cli_named_arg(normalized, "new_path")
        if action_kind == "create" and target_path:
            actions.append({"kind": "touch", "path": target_path, "operation": "write"})
        if action_kind == "delete" and target_path:
            actions.append({"kind": "touch", "path": target_path, "operation": "delete"})
        if action_kind == "move" and target_path and new_path:
            actions.append({"kind": "move", "from": target_path, "to": new_path})

    for command in _split_shell_commands(normalized):
        if not command or command[0] != "file":
            continue
        if len(command) > 1 and command[1] == "delete":
            for operand in _extract_shell_operands(command[2:]):
                actions.append({"kind": "touch", "path": operand, "operation": "delete"})
            continue
        if len(command) > 1 and command[1] == "move":
            operands = _extract_shell_operands(command[2:])
            if len(operands) == 2:
                actions.append({"kind": "move", "from": operands[0], "to": operands[1]})

    read_path = _extract_read_path_from_cli_command(normalized)
    if read_path:
        actions.append({"kind": "touch", "path": read_path, "operation": "read"})
    return actions


def _get_tracked_tool_actions(name: str, args: Mapping[str, object]) -> list[dict[str, object]]:
    path_like_arg = _first_defined_string(args.get("path"), args.get("file_path"), args.get("filePath"), args.get("file"))
    if name in ("read", "write", "edit") and path_like_arg:
        return [{"kind": "touch", "path": path_like_arg, "operation": name}]

    if name == "rp":
        rp_call = args.get("call") if isinstance(args.get("call"), str) else None
        rp_args = args.get("args") if isinstance(args.get("args"), Mapping) else None
        if not rp_call or not isinstance(rp_args, Mapping):
            return []
        if rp_call == "read_file" and isinstance(rp_args.get("path"), str):
            return [{"kind": "touch", "path": rp_args["path"], "operation": "read"}]
        if rp_call == "apply_edits" and isinstance(rp_args.get("path"), str):
            return [{"kind": "touch", "path": rp_args["path"], "operation": "edit"}]
        if rp_call == "file_actions":
            action = rp_args.get("action") if isinstance(rp_args.get("action"), str) else ""
            if action == "create" and isinstance(rp_args.get("path"), str):
                return [{"kind": "touch", "path": rp_args["path"], "operation": "write"}]
            if action == "delete" and isinstance(rp_args.get("path"), str):
                return [{"kind": "touch", "path": rp_args["path"], "operation": "delete"}]
            if action == "move" and isinstance(rp_args.get("path"), str) and isinstance(rp_args.get("new_path"), str):
                return [{"kind": "move", "from": rp_args["path"], "to": rp_args["new_path"]}]

    if name == "rp_exec":
        cmd = cast(str, args.get("cmd") or "")
        return _parse_rp_exec_actions(cmd)

    if name == "bash":
        command = cast(str, args.get("command") or "")
        return _parse_bash_actions(command)

    return []


# ── blackhole addition: result-text path recovery ────────────────────────────

# Anchor-based edit tools (pi-hashline-edit-pro `replace`/`insert`) carry no
# path in their arguments — the file is resolved from the anchor internally.
# The tool result text is the only place the resolved path appears, in one of
# these shapes (verified against real sessions):
#   "Successfully replaced in /abs/path.ts. Added 1 line(s), removed 1 line(s)."
#   "Successfully replaced 3 block(s) in src/x.ts."
#   "Successfully wrote 18601 bytes to tests/x.ts"
#   "No changes made to src/x.ts."  (handled by the no-op filter)
_RESULT_TOUCH_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bSuccessfully replaced (?:\d+ block\(s\) )?in (\S+?)(?:\.\s|\.$|\s|$)"), "edit"),
    (re.compile(r"\bSuccessfully inserted[^\n]*?\bin (\S+?)(?:\.\s|\.$|\s|$)"), "edit"),
    (re.compile(r"\bSuccessfully wrote (?:\d+ bytes )?to (\S+?)(?:\.\s|\.$|\s|$)"), "write"),
]

# Mutating-tool name guard so bash/build output can't trigger the fallback.
_RESULT_FALLBACK_TOOL_RE = re.compile(r"(edit|replace|insert|patch|apply|write|save|update|create|remove|delete)", re.IGNORECASE)


def _extract_touch_actions_from_result_text(tool_name: str, text: str) -> list[dict[str, object]]:
    if not _RESULT_FALLBACK_TOOL_RE.search(tool_name):
        return []
    for pattern, op in _RESULT_TOUCH_PATTERNS:
        match = pattern.search(text)
        if match and match.group(1):
            return [{"kind": "touch", "path": match.group(1), "operation": op}]
    return []


def _extract_text_from_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, Sequence):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, Mapping) and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(p for p in parts if p)


def _get_tool_call_id(value: object) -> str | None:
    if not isinstance(value, Mapping):
        return None
    return _first_defined_string(
        value.get("id"), value.get("toolCallId"), value.get("tool_call_id"), value.get("tool_use_id")
    )


# No-op edit detection — extended with the real-world pi / hashline result
# shapes ("No changes made to <path>.", "Classification: noop").
_NOOP_EDIT_RE = re.compile(
    r"applied:\s*0|no changes applied|no changes made|nothing to (?:do|change)|classification:\s*noop",
    re.IGNORECASE,
)


def _assistant_tool_calls(msg: Mapping[str, object]) -> list[tuple[str | None, str, Mapping[str, object] | None]]:
    """Yield (tool_call_id, name, args) for every tool call in an assistant message.

    Accepts the pi shape (``{"type": "toolCall", ...}``) and the Open WebUI
    shape (``{"type": "tool_calls", "tool_calls": [...]}``).
    """
    content = msg.get("content")
    if not isinstance(content, Sequence):
        return []
    out: list[tuple[str | None, str, Mapping[str, object] | None]] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        block_type = block.get("type")
        if block_type in ("toolCall", "tool_call"):
            raw_name = block.get("name")
            name: str = raw_name if isinstance(raw_name, str) else ""
            raw_args = block.get("arguments")
            args = cast(Mapping[str, object], raw_args) if isinstance(raw_args, Mapping) else None
            out.append((_get_tool_call_id(block), name, args))
        elif block_type == "tool_calls":
            calls = block.get("tool_calls")
            if not isinstance(calls, Sequence):
                continue
            for call in calls:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if isinstance(function, Mapping):
                    raw_name = function.get("name")
                    name = raw_name if isinstance(raw_name, str) else ""
                    raw_args = function.get("arguments")
                    args = cast(Mapping[str, object], raw_args) if isinstance(raw_args, Mapping) else None
                else:
                    raw_name = call.get("name")
                    name = raw_name if isinstance(raw_name, str) else ""
                    raw_args = call.get("arguments")
                    args = cast(Mapping[str, object], raw_args) if isinstance(raw_args, Mapping) else None
                out.append((_get_tool_call_id(call), name, args))
    return out


def collect_files_touched(messages: Sequence[Mapping[str, object]], cwd: str | None = None) -> list[FilesTouchedEntry]:
    """Collect the files touched (read/written/edited/moved/deleted) across the
    given session messages. Pure — no filesystem access.

    ``cwd`` enables merging of relative and absolute references to the same
    file.
    """
    tool_calls: dict[str, list[dict[str, object]]] = {}

    for msg in messages:
        if not isinstance(msg, Mapping) or msg.get("role") != "assistant":
            continue
        for tool_call_id, name, args in _assistant_tool_calls(msg):
            if not tool_call_id or not name:
                continue
            actions = _get_tracked_tool_actions(name, args if args is not None else {})
            if actions:
                tool_calls[tool_call_id] = actions

    touches: list[dict[str, object]] = []
    moves: list[dict[str, object]] = []

    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        role = msg.get("role")
        if role == "bashExecution":
            command = cast(str, msg.get("command") or "")
            actions = _parse_bash_actions(command)
            timestamp = msg.get("timestamp") if isinstance(msg.get("timestamp"), (int, float)) else 0
            for action in actions:
                if action["kind"] == "move":
                    moves.append({"from": action["from"], "to": action["to"]})
                    touches.append({"path": action["to"], "operation": "move", "timestamp": timestamp})
                else:
                    touches.append({"path": action["path"], "operation": action["operation"], "timestamp": timestamp})
            continue

        if role not in ("toolResult", "tool"):
            continue
        if msg.get("isError") is True or msg.get("is_error") is True:
            continue

        tool_call_id = _get_tool_call_id(msg)
        if not tool_call_id:
            continue

        resolved_actions: list[dict[str, object]] | None = tool_calls.get(tool_call_id)
        tool_result_text = _extract_text_from_content(msg.get("content"))
        is_noop_edit = bool(_NOOP_EDIT_RE.search(tool_result_text))
        tool_name = msg.get("toolName")
        if not isinstance(tool_name, str):
            tool_name = msg.get("tool_name")
            if not isinstance(tool_name, str):
                tool_name = ""

        if (not resolved_actions) and not is_noop_edit:
            # Anchor-based edit tools carry no path in args — recover it from the
            # result text.
            resolved_actions = _extract_touch_actions_from_result_text(tool_name, tool_result_text)
        if not resolved_actions:
            continue

        timestamp = msg.get("timestamp") if isinstance(msg.get("timestamp"), (int, float)) else 0
        for action in resolved_actions:
            if action["kind"] == "move":
                moves.append({"from": action["from"], "to": action["to"]})
                touches.append({"path": action["to"], "operation": "move", "timestamp": timestamp})
                continue
            if is_noop_edit and action.get("operation") == "edit":
                continue
            touches.append({"path": action["path"], "operation": action["operation"], "timestamp": timestamp})

    current_root = _get_current_root_info(cwd)
    root_mappings = _build_root_mappings(
        [cast(str, t["path"]) for t in touches] + [cast(str, m[k]) for m in moves for k in ("from", "to")],
        current_root,
    )
    sorted_root_keys = sorted(root_mappings.keys(), key=len, reverse=True)

    redirects: dict[str, str] = {}
    for move in moves:
        from_path = _normalize_tracked_path(str(move["from"]), root_mappings, current_root, sorted_root_keys)
        to_path = _normalize_tracked_path(str(move["to"]), root_mappings, current_root, sorted_root_keys)
        if from_path and to_path and from_path != to_path:
            redirects[from_path] = to_path

    merged: dict[str, dict[str, object]] = {}
    for touch in touches:
        normalized_path = _normalize_tracked_path(
            str(touch["path"]), root_mappings, current_root, sorted_root_keys
        )
        canonical_path = _resolve_move_redirect(normalized_path, redirects)
        if not canonical_path:
            continue
        existing = merged.get(canonical_path)
        if existing:
            cast(set[str], existing["operations"]).add(cast(str, touch["operation"]))
            if cast(int, touch["timestamp"]) >= cast(int, existing["last_timestamp"]):
                existing["last_timestamp"] = touch["timestamp"]
                existing["last_operation"] = touch["operation"]
            continue
        merged[canonical_path] = {
            "operations": {touch["operation"]},
            "last_timestamp": touch["timestamp"],
            "last_operation": touch["operation"],
        }

    prepared = [
        {
            "path": _resolve_canonical_path(canonical_path, root_mappings, current_root),
            "operations": value["operations"],
            "last_operation": value["last_operation"],
            "last_timestamp": value["last_timestamp"],
        }
        for canonical_path, value in merged.items()
    ]
    prepared.sort(key=lambda item: cast(int, item["last_timestamp"]), reverse=True)
    return [
        FilesTouchedEntry(
            path=str(item["path"]),
            operations=set(cast(list[str], item["operations"])),
            last_operation=str(item["last_operation"]),
            last_timestamp=cast(int, item["last_timestamp"]),
        )
        for item in prepared
    ]


# ── section building (upstream core/build-sections.ts) ──────────────────────


def _format_file_activity(input: BuildSectionsInput) -> list[str]:
    # Lazy: the touch collector only runs at compaction time, never per tool call.
    touched = collect_files_touched(input.messages, input.cwd) if input.messages else []
    act = extract_files(input.blocks, input.file_ops, touched, input.git_tags, input.cwd)
    # Dedup: if already Modified, drop from Created (file existed before)
    for p in list(act.modified):
        act.created.discard(p)
    lines: list[str] = []

    def tag_of(p: str) -> str:
        tag = input.git_tags.get(p) if input.git_tags else None
        return f" ({tag})" if tag else ""

    # Modified/Created render as one-per-line lists (up to 20 — the touched
    # set is the session's ground truth, worth preserving); Read stays a
    # comma-joined bullet capped at 10.
    def paths_list(paths: set[str]) -> list[str]:
        return [f"{p}{tag_of(p)}" for p in paths]

    if act.modified:
        lines.append(format_file_list("Modified", paths_list(act.modified), 20))
    if act.created:
        lines.append(format_file_list("Created", paths_list(act.created), 20))
    if act.read:
        arr = paths_list(act.read)
        lines.append(f"Read: {', '.join(arr[:10])}{' (+%d more)' % (len(arr) - 10) if len(arr) > 10 else ''}")
    return lines


def build_sections(input: BuildSectionsInput) -> SectionData:
    """Parse normalized blocks into structured sections (upstream ``buildSections``)."""
    blocks = input.blocks
    brief_sections = build_brief_sections(blocks)
    session_goal = extract_goals(blocks)
    user_preferences = dedup_preferences_against_goals(extract_preferences(blocks), session_goal)
    return SectionData(
        session_goal=session_goal,
        outstanding_context=_extract_outstanding_context(blocks),
        files_and_changes=_format_file_activity(input),
        commits=format_commits(extract_commits(blocks)),
        user_preferences=user_preferences,
        brief_transcript=stringify_brief(brief_sections),
    )
