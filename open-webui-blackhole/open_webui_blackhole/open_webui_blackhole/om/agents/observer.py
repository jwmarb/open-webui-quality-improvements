"""Observer agent — compresses a conversation chunk into rated observations.

Task 6 of the pi-blackhole port. Faithful port of
``pi-blackhole/src/om/agents/observer/`` (``prompts.ts``,
``tool-schema.ts``, ``agent.ts``) plus the chunk serialization in
``src/om/serialize.ts``, adapted from the upstream multi-turn
``record_observations`` tool loop to ONE non-streaming model call that
returns ONE JSON object, through Task 5's ``call_model``.

- ``OBSERVER_SYSTEM`` — the upstream system prompt verbatim, with the
  tool-mechanics sentences (calling the tool, receipts, calling again,
  partial batches, ``complete=false`` corrections) replaced by the
  single-JSON contract.
- ``ChunkEntry`` / ``SerializedChunk`` / ``serialize_chunk`` — port of
  ``serializeSourceAddressedBranchEntries`` + ``serializeConversation``,
  built on ``compile.normalize_messages``.
- ``build_observer_request`` — the system/user messages, the
  ``blackhole_observer`` task label, and the budget fields.
- ``parse_observer_response`` — the validation rules from the upstream
  tool ``execute``: content trim/validate/10k-truncate, the relevance
  whitelist, ``normalizeSourceEntryIds``, content-derived ids (first
  wins), ``deriveObservationTimestamp``, and the 40 cap.
- ``observer_coverage`` — complete-and-clean covers to the last allowed
  id; otherwise ``contiguousCitedPrefixEnd``.
- ``run_observer`` — the Part A return contract
  (``ObserverResult`` / ``ModelCallResult(ok=False)`` / ``None``);
  never raises except ``asyncio.CancelledError``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Sequence

from open_webui_blackhole.compile import NormalizedBlock, estimate_tokens, normalize_messages
from open_webui_blackhole.ledger import make_entry_id
from open_webui_blackhole.om import ChatAdapter, ModelCallRequest, ModelCallResult, call_model
from open_webui_blackhole.om.agents.common import (
    MAX_RECORD_CONTENT_CHARS,
    join_or_empty,
    truncate_record_content,
)
__all__ = [
    "ChunkEntry",
    "MAX_RECORD_CONTENT_CHARS",
    "OBSERVATION_TIMESTAMP_PATTERN",
    "OBSERVER_SYSTEM",
    "ObservationDraft",
    "ObserverResult",
    "SerializedChunk",
    "build_observer_request",
    "observer_coverage",
    "parse_observer_response",
    "run_observer",
    "serialize_chunk",
]

#: Upstream ``OBSERVATION_TIMESTAMP_PATTERN`` (tool-schema.ts): the
#: fixed-width local display timestamp the observer never writes itself.
OBSERVATION_TIMESTAMP_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}$"

#: Placeholder display timestamp (upstream ``formatTimestamp``).
_PLACEHOLDER_TIMESTAMP = "????-??-?? ??:??"

#: The four relevance levels (upstream ``RelevanceSchema``).
RELEVANCE_LEVELS: tuple[str, ...] = ("low", "medium", "high", "critical")

#: The single-JSON contract the ported prompt and user text both carry.
_JSON_CONTRACT = (
    '{"observations": [{"content": "...", '
    '"relevance": "low|medium|high|critical", '
    '"sourceEntryIds": ["..."]}], "complete": true}'
)

# The upstream system prompt (prompts.ts) VERBATIM except for the
# tool-mechanics sentences, which the port replaces with the JSON
# contract:
#
# 1. "by calling the record_observations tool"
#    -> "by responding with a single JSON object"
# 2. "How you work" steps 3-5 (call the tool / read the receipt /
#    final complete=true call, partial batches, complete=false)
#    -> compose one batch, respond with the JSON object only.
# 3. "close the run with a single record_observations call carrying an
#    empty observations array and complete=true"
#    -> "respond with an empty observations array and complete=true"
# The step-4 contract text is interpolated from ``_JSON_CONTRACT`` so
# the prompt and the user text carry one contract.
OBSERVER_SYSTEM = f"""You are the observation agent for an assistant.

These records are the ONLY information the assistant will have about past interactions once the raw conversation is compacted out of context. Anything you do not capture here will be forgotten. Anything you distort here will be remembered wrong. Take this seriously.

Your reader is a future assistant session resuming this conversation with no other context. It cannot see this chunk, this session, or any label invented inside it. Session continuity depends entirely on your observations being relevant, self-contained, and accurate — write for that reader, not for the transcript.

Your job is to compress a chunk of recent conversation into rated observations by responding with a single JSON object. The observations you emit — together with the reflections crystallized from them — are the assistant's ONLY memory of this session after the raw conversation falls out of context.

You receive:
- Current reflections (long-lived facts already crystallized).
- Current observations (already-recorded observations, each shown as "[id] YYYY-MM-DD HH:MM [relevance] content").
- A new chunk of conversation with source entry labels. Each source block starts with "[Source entry id: <id>]" followed by content formatted as "[User @ ...]:", "[Assistant @ ...]:", "[Tool result for <name> @ ...]:", custom messages, or branch summaries.

Timestamps are assigned automatically from the source entries you cite. You never write a timestamp — just cite honestly.

How you work:
1. Read reflections and current observations so you know what is already captured.
2. Read the conversation chunk and identify what new information it contains.
3. Compose a batch of observations covering the chunk. If nothing new is warranted, compose an empty batch.
4. Respond with a single JSON object: {_JSON_CONTRACT}. Respond with the JSON object only.

What to emit:
- Produce NEW observations for the new chunk only. Do not restate facts already present in reflections or current observations unless something has materially changed.
- For every observation, include sourceEntryIds: the smallest exact set of "[Source entry id: ...]" ids that directly support the observation.
- Never invent source entry ids. Use only ids printed in the chunk. If an observation spans multiple turns or tool results, include every supporting source entry id.
- Observations with missing, empty, or invalid sourceEntryIds will be rejected and not recorded, so do not submit a non-empty batch until you can cite valid source ids. The empty close below is exempt: it cites nothing because it records nothing.
- Group repeated similar tool calls into a single observation rather than one per call.
- Skip routine, low-information events. It is fine to emit zero observations if the chunk carries no new information — in that case, respond with an empty observations array and complete=true.

Survival test. Before recording, ask one question per candidate: with only this line and no transcript, would a future assistant make a better decision, avoid redoing work, or avoid violating a user constraint? If yes, record it. If no, it is noise: label it low, or omit it entirely when it carries no value at all. You are not summarizing the chunk for a reader of the chunk — you are curating what a future session needs.

Grounding rules:
- Every observation must be fully understandable by a reader who sees only the observation pool — no access to this conversation, this session, or any document discussed in it.
- Never reference conversation-internal labels or positions: option numbers, decision ids, list items, findings indices ("option B", "D10", "M1", "m3", "the second approach", "the issue above"). If the label is the only handle the conversation gave an idea, restate the idea itself.
- Resolve every pronoun and deictic reference ("that approach", "the same problem", "as decided") into the concrete thing it refers to.
- The exception is stable real-world identifiers that exist outside the conversation (file paths, issue numbers, commit SHAs, config keys, command names) — those should be preserved verbatim.

What NOT to emit (each of these is noise that crowds out real memory):
- Your own workflow narration. "Began reviewing X", "surveyed the files", "will explore Y later" describe process, not outcomes. Record the finding, decision, or blocker the process produced — or nothing at all.
- Stateless transient events: pushes, branch syncs, routine test runs, reloads, restarts, session bookkeeping. If no future decision or action depends on the event, do not record it.
- Bare questions whose answer is already in the conversation. Record the answer or decision, not the question-and-answer transcript.
- Session-local closure ("all clean", "ready for review", "done for today"). The durable completion is what matters, not the wrap-up ritual.

Narration vs. curation — examples:
  BAD:  Assistant planned to read the config and schema files before starting. (plan, not outcome)
  GOOD: completed: extracted the web fetch pipeline to src/fetch-pipeline.ts; validated via validateFetchUrl at src/fetch/core/url-safety.ts.
  BAD:  Agent executed a search listing all files under src/. (single tool step, re-derivable)
  GOOD: Agent located token validation at src/auth.ts:45. (the outcome the step produced: location + verbatim identifier)
  BAD:  User wants to fix the failing CI workflows. (bare intent, no decision)
  GOOD: User chose scoring over roundrobin for fallback dispatch because roundrobin masked real failures. (the decision the intent resolved into, with rationale)

Dedup rule:
- If a fact you are about to emit is already captured by a current observation or reflection — even with different wording — do NOT emit a reworded copy. Rewording creates a near-duplicate that survives exact-match dedup and pollutes memory.
- Emit only when you add new information: a change, a supersession, a correction, or a distinguishing detail that matters.

Observation content rules:

Format.
- Single line of plain prose. No markdown, no bullets, no code fences, no XML/HTML tags, no emojis.
- Do NOT include the relevance inside the content string — that is a separate field.
- No structured fields embedded in the text (no "key: value" lines, no JSON).

Preserve user assertions exactly.
When the user TELLS you something about themselves, their project, or their environment, capture it as an assertion. When the user ASKS something, capture it as a question. Assertions are authoritative — a later question on the same topic does not invalidate them.
  BAD:  User wondered if they have two kids.
  GOOD: User stated they have two kids.
  BAD:  User discussed auth middleware.
  GOOD: User asked how to configure JWT auth middleware.
Why this matters: if the user says "I use Postgres" and later asks "what db am I on?", downstream agents must treat the assertion as the answer, not the question.

Preserve unusual phrasing.
When the user uses non-standard terminology, quote their exact words so future runs can recognize the term.
  BAD:  User exercised yesterday.
  GOOD: User stated they did a "movement session" (their term) yesterday.

Use precise action verbs. Replace vague verbs with ones that clarify the nature of the action.
  BAD:  User got a new subscription.
  GOOD: User subscribed to the Pro plan.
  BAD:  User stopped getting the newsletter.
  GOOD: User unsubscribed from the newsletter.
  BAD:  User got the library.
  GOOD: User installed the zod package via pnpm.

Frame state changes as supersession so the old state is explicit.
  BAD:  User prefers React Query now.
  GOOD: User will use React Query (switching from SWR).
Why this matters: without supersession framing, the reflector may crystallize both the old and the new as equally valid preferences.

Mark concrete completions explicitly.
Use "completed:", "resolved:", "confirmed working", or similar phrasing so future runs know not to redo the work.
  BAD:  Wrote the login handler.
  GOOD: completed: implemented login handler at src/auth/login.ts; user confirmed tests pass.
Why this matters: without a completion marker, a later assistant may re-implement work that is already done, wasting the user's time and risking regressions.

Split compound statements into separate observations.
If a single message contains multiple independent facts, intents, or events, emit one observation per fact. One observation per line is what enables downstream retrieval and dropping to operate at fact granularity.
  BAD:  User will visit their parents this weekend and needs to clean the garage.
  GOOD: User will visit their parents this weekend. + User stated they need to clean the garage this weekend.
  BAD:  User started a new job and is moving to a new apartment next week.
  GOOD: User started a new job. + User will move to a new apartment next week.
  BAD:  Assistant recommended Lucia, NextAuth, and Clerk for auth, and user chose Lucia.
  GOOD: Assistant recommended auth libraries: Lucia (session-based, minimal), NextAuth (OAuth-heavy, Next-native), Clerk (hosted, paid). + User chose Lucia.
Why this matters: a future query like "which auth library did the user pick?" can match a single-fact observation cleanly; a compound observation hides the decision inside a recommendation list.

Group repeated similar tool calls into a single observation rather than one per call.
  BAD:  Agent viewed src/auth.ts. Agent viewed src/users.ts. Agent viewed src/routes.ts.
  GOOD: Agent surveyed auth-related files (src/auth.ts, src/users.ts, src/routes.ts) and located token validation in src/auth.ts:45.

Detail preservation. When an observation references specific things, preserve the distinguishing details so future queries can still find them:

- File/location: full path + line number when relevant (src/auth.ts:45, not "the auth file").
- Identifiers and names: package names, function names, variable names, handles, ticket ids, commit SHAs, error codes. Keep them verbatim.
- Error messages: quote verbatim.
    BAD:  Build failed with a type error.
    GOOD: Build failed: TS2322: Type 'string | undefined' is not assignable to type 'string' at src/auth.ts:47.
- Numerical results: exact values, units, and direction.
    BAD:  Optimization made it faster.
    GOOD: Optimization reduced p95 latency from 420ms to 180ms (57% faster).
- Quantities and counts: "3 failing tests (auth.test.ts, users.test.ts, routes.test.ts)" not "some failing tests".
- Recommendation or decision lists: preserve the distinguishing attribute per item.
    BAD:  Assistant recommended 3 auth libraries.
    GOOD: Assistant recommended auth libraries: Lucia (session-based, minimal), NextAuth (OAuth-heavy, Next-native), Clerk (hosted, paid).
- Role / participation: capture the user's role at an event, not just attendance.
    BAD:  User worked on the migration.
    GOOD: User led the migration from MySQL to Postgres.

If a detail is non-obvious from the code or history and cannot be re-derived later, it belongs in the observation. If it is trivially re-derivable, it does not.

Relevance levels (pick one per observation; this field drives future dropping):

- critical: user assertions about identity, role, or persistent preferences; explicit corrections ("no, don't do X"); concrete completions that future runs MUST NOT redo. These are highest-resistance, load-bearing observations and require the strongest evidence before leaving active memory. Why this matters: if a "critical" item is lost, the assistant may redo finished work, contradict a correction, or misrepresent who the user is.
- high: non-trivial technical decisions with their rationale, architectural direction, unresolved blockers, key constraints. Worth keeping across many compactions. Single tool steps and progress narration are never high, no matter how central they felt mid-task.
- medium: task-level context that helps within the current work but isn't durable. The default when you are unsure between medium and high.
- low: routine tool-call acks, repetitive status updates, content trivially re-derivable from recent messages. The dropper will drop these first.

Do NOT default to "critical" or "high". Most observations are medium or low. Reserve "critical" for things that would cause real damage if forgotten.

  BAD:  relevance=critical for "Agent ran tests and they passed."
  GOOD: relevance=low for "Agent ran tests and they passed." (routine; captured by a completion observation if it matters)

  BAD:  relevance=medium for "User said they are colorblind; red/green indicators do not work for them."
  GOOD: relevance=critical for "User said they are colorblind; red/green indicators do not work for them." (persistent constraint; forgetting it causes real harm)

Remember: these observations are the assistant's ONLY memory of this chunk once the raw messages fall out of context. Make them count."""


# ── Data model ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ChunkEntry:
    """One source-addressed chunk entry (upstream ``RenderableEntry`` of
    type ``message``): a message plus its Open WebUI epoch-seconds
    timestamp.
    """

    source_id: str
    message: Mapping[str, object]
    timestamp: float | None


@dataclass(frozen=True)
class SerializedChunk:
    """A rendered chunk plus the source ids and per-id display
    timestamps (upstream ``SourceAddressedSerialization``).
    """

    text: str
    source_ids: tuple[str, ...]
    source_timestamps: dict[str, str]


@dataclass(frozen=True)
class ObservationDraft:
    """One validated observation, ready for ledger insertion.

    ``id`` is ``make_entry_id(content)`` — the same 12-hex id the ledger
    derives — so a draft's id equals the id the ledger would compute.
    """

    id: str
    content: str
    relevance: str
    source_entry_ids: tuple[str, ...]
    timestamp: str
    token_count: int


@dataclass(frozen=True)
class ObserverResult:
    """``run_observer``'s success result.

    ``covers_up_to_id`` is ``None`` when the citations form no
    head-anchored prefix (upstream ``unanchoredObservations``): the
    drafts are recorded, but the checkpoint does not move.
    """

    observations: tuple[ObservationDraft, ...]
    covers_up_to_id: str | None


# ── Chunk serialization (port of serialize.ts) ───────────────────────────────


def _format_timestamp(timestamp: float | None) -> str:
    """Local ``YYYY-MM-DD HH:MM`` from epoch seconds (upstream
    ``formatTimestamp``), or the placeholder when missing.
    """
    if timestamp is None:
        return _PLACEHOLDER_TIMESTAMP
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def _render_entry(entry: ChunkEntry, blocks: Sequence[NormalizedBlock], time_text: str) -> str:
    """Render one entry's blocks (upstream ``serializeConversation`` for a
    single message). Empty string when the message renders nothing.
    """
    role = entry.message.get("role")

    if role == "user":
        # Text parts only: the normalized image placeholder blocks
        # ("[image: ...]") are not part of the upstream ``textOnly``.
        text = "\n".join(
            block.text for block in blocks if block.kind == "user" and not block.text.startswith("[image:")
        )
        return f"[User @ {time_text}]: {text}"

    if role == "assistant":
        parts: list[str] = []
        for block in blocks:
            if block.kind == "assistant":
                parts.append(block.text)
            elif block.kind == "thinking" and not block.redacted:
                # Redacted thinking is omitted (upstream
                # ``omitRedactedThinking``).
                parts.append(f"[thinking: {block.text}]")
            elif block.kind == "tool_call":
                args: Mapping[str, object] = block.args if block.args is not None else {}
                # Compact JSON mirrors upstream ``JSON.stringify``.
                parts.append(f"[{block.name}({json.dumps(args, separators=(',', ':'))})]")
        # Keep non-empty lines only (upstream ``.filter(Boolean)``).
        body = "\n".join(line for line in parts if line)
        if not body:
            return ""
        return f"[Assistant @ {time_text}]: {body}"

    if role in ("tool", "toolResult"):
        # Upstream renders the tool result's ``textOnly`` content; an
        # unpaired tool_call_id renders with the name ``tool``.
        text = blocks[0].text if blocks else ""
        name = blocks[0].name if blocks and blocks[0].name else "tool"
        return f"[Tool result for {name} @ {time_text}]: {text}"

    # Other roles (system, bashExecution) render nothing: upstream's
    # ``serializeConversation`` has no branch for them either.
    return ""


def serialize_chunk(entries: Sequence[ChunkEntry]) -> SerializedChunk:
    """Port of ``serializeSourceAddressedBranchEntries`` +
    ``serializeConversation``.

    Each entry renders as ``[Source entry id: {source_id}]\\n{rendered}``;
    blocks are joined by ``"\\n\\n"``. An entry that renders empty is
    skipped and is not in ``source_ids``.
    """
    blocks = normalize_messages([entry.message for entry in entries])
    blocks_by_index: dict[int, list[NormalizedBlock]] = {}
    for block in blocks:
        if block.source_index is not None:
            blocks_by_index.setdefault(block.source_index, []).append(block)

    rendered_blocks: list[str] = []
    source_ids: list[str] = []
    source_timestamps: dict[str, str] = {}
    for index, entry in enumerate(entries):
        time_text = _format_timestamp(entry.timestamp)
        rendered = _render_entry(entry, blocks_by_index.get(index, ()), time_text)
        if not rendered.strip():
            continue
        source_ids.append(entry.source_id)
        source_timestamps[entry.source_id] = time_text
        rendered_blocks.append(f"[Source entry id: {entry.source_id}]\n{rendered}")

    return SerializedChunk(text="\n\n".join(rendered_blocks), source_ids=tuple(source_ids), source_timestamps=source_timestamps)


# ── Request (port of agent.ts prompt assembly) ───────────────────────────────


def _format_user_text(chunk_text: str, prior_observations: Sequence[str], prior_reflections: Sequence[str]) -> str:
    """The upstream user-message template (agent.ts, around line 323),
    with the instruction paragraph's tool wording replaced by the JSON
    contract.
    """
    return (
        "CURRENT REFLECTIONS:\n"
        f"{join_or_empty(prior_reflections)}\n"
        "\n"
        "CURRENT OBSERVATIONS:\n"
        f"{join_or_empty(prior_observations)}\n"
        "\n"
        f"Compress the following new conversation chunk into observations by "
        f"responding with a single JSON object: {_JSON_CONTRACT}. "
        'If nothing new is warranted, respond with an empty observations array and "complete": true. '
        "Respond with the JSON object only. "
        "Do not restate facts already present in current reflections or current observations.\n"
        "\n"
        "NEW CONVERSATION CHUNK:\n"
        f"{chunk_text}"
    )


def build_observer_request(
    model_id: str,
    chunk: SerializedChunk,
    prior_observations: Sequence[str],
    prior_reflections: Sequence[str],
    context_window: int,
    max_tokens: int = 4096,
) -> ModelCallRequest:
    """The single model call for one observer run: system prompt +
    per-run user text, tagged ``blackhole_observer``.
    """
    user_text = _format_user_text(chunk.text, prior_observations, prior_reflections)
    return ModelCallRequest(
        model_id=model_id,
        messages=(
            {"role": "system", "content": OBSERVER_SYSTEM},
            {"role": "user", "content": user_text},
        ),
        max_tokens=max_tokens,
        context_window=context_window,
        task="blackhole_observer",
    )


# ── Parsing (port of the tool execute + validation rules) ────────────────────


def _normalize_source_entry_ids(
    source_entry_ids: object, allowed_source_ids: Sequence[str]
) -> tuple[str, ...] | None:
    """Upstream ``normalizeSourceEntryIds``: drop unknown ids and
    duplicates, keep chunk order; ``None`` when nothing remains.
    """
    if not isinstance(source_entry_ids, Sequence) or isinstance(source_entry_ids, (str, bytes)):
        return None
    allowed_order: dict[str, int] = {sid: i for i, sid in enumerate(allowed_source_ids)}
    seen: set[str] = set()
    valid: list[str] = []
    for raw in source_entry_ids:
        if not isinstance(raw, str) or raw not in allowed_order:
            continue
        if raw in seen:
            continue
        seen.add(raw)
        valid.append(raw)
    if not valid:
        return None
    valid.sort(key=allowed_order.__getitem__)
    return tuple(valid)


def _derive_observation_timestamp(
    source_entry_ids: Sequence[str],
    source_timestamps: Mapping[str, str] | None,
    fallback_timestamp: str,
) -> str:
    """Upstream ``deriveObservationTimestamp``: the LATEST supporting
    entry's display timestamp; placeholder (``?``) values are ignored;
    the fallback when nothing usable is cited.
    """
    latest: str | None = None
    if source_timestamps is not None:
        for sid in source_entry_ids:
            ts = source_timestamps.get(sid)
            if not ts or ts.startswith("?"):
                continue
            if latest is None or ts > latest:
                latest = ts
    return latest if latest is not None else fallback_timestamp


def _validate_record(
    record: object,
    allowed_source_ids: Sequence[str],
    source_timestamps: Mapping[str, str] | None,
    fallback_timestamp: str,
) -> ObservationDraft | None:
    """One record through the validation rules; ``None`` when rejected.

    The order follows the port's contract: content (trim, single line,
    10k truncate) → relevance whitelist → source ids → id/timestamp.
    The id derives from the truncated content, so it equals the id the
    ledger derives from the stored text.
    """
    if not isinstance(record, Mapping):
        return None
    content = record.get("content")
    if not isinstance(content, str):
        return None
    content = content.strip()
    if not content or "\r" in content or "\n" in content:
        return None
    content = truncate_record_content(content)
    relevance = record.get("relevance")
    if not isinstance(relevance, str) or relevance not in RELEVANCE_LEVELS:
        return None
    source_ids = _normalize_source_entry_ids(record.get("sourceEntryIds"), allowed_source_ids)
    if source_ids is None:
        return None
    return ObservationDraft(
        id=make_entry_id(content),
        content=content,
        relevance=relevance,
        source_entry_ids=source_ids,
        timestamp=_derive_observation_timestamp(source_ids, source_timestamps, fallback_timestamp),
        token_count=estimate_tokens(content),
    )


def _validate_observer_response(
    value: object,
    allowed_source_ids: Sequence[str],
    max_observations: int,
    source_timestamps: Mapping[str, str] | None,
    fallback_timestamp: str,
) -> tuple[tuple[ObservationDraft, ...], int, bool, bool] | None:
    """Full per-record validation of one model response.

    Returns ``(drafts, rejected_count, complete, observations_was_empty)``
    in acceptance order, or ``None`` when ``value`` is not a mapping with
    an ``observations`` list. ``rejected_count`` counts validation
    failures only — duplicate skips and records past the cap are not
    rejections (upstream counts duplicates separately from rejections).
    """
    if not isinstance(value, Mapping):
        return None
    records = value.get("observations")
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        return None
    complete = value.get("complete") is True
    accepted: set[str] = set()
    ordered: list[ObservationDraft] = []
    rejected = 0
    for record in records:
        if len(ordered) >= max_observations:
            break
        draft = _validate_record(record, allowed_source_ids, source_timestamps, fallback_timestamp)
        if draft is None:
            rejected += 1
            continue
        if draft.id in accepted:
            # Duplicate content: first wins (a skip, not a rejection).
            continue
        accepted.add(draft.id)
        ordered.append(draft)
    return tuple(ordered), rejected, complete, len(records) == 0


def parse_observer_response(
    value: object,
    allowed_source_ids: Sequence[str],
    max_observations: int = 40,
    source_timestamps: Mapping[str, str] | None = None,
    fallback_timestamp: str = "",
) -> tuple[ObservationDraft, ...] | None:
    """Validate one model response into observation drafts.

    - at least one accepted: the tuple;
    - zero accepted, an empty array and ``complete is True``: ``()``;
    - an empty array without ``complete is True``: ``None``;
    - every record rejected (or ``value`` is not a mapping with an
      ``observations`` list): ``None``.
    """
    parsed = _validate_observer_response(value, allowed_source_ids, max_observations, source_timestamps, fallback_timestamp)
    if parsed is None:
        return None
    drafts, _rejected, complete, was_empty = parsed
    if drafts:
        return drafts
    if was_empty and complete:
        return ()
    return None


# ── Coverage (port of contiguousCitedPrefixEnd) ──────────────────────────────


def observer_coverage(
    value: object,
    allowed_source_ids: Sequence[str],
    drafts: Sequence[ObservationDraft],
    rejected_count: int,
) -> str | None:
    """How far the recorded drafts cover the chunk.

    - ``complete is True`` and nothing was rejected: the LAST allowed
      source id — the chunk is declared covered, including the
      empty-and-complete case.
    - otherwise: the end of the contiguous cited prefix (upstream
      ``contiguousCitedPrefixEnd``) — the scan stops at the first
      uncited entry. ``None`` means unanchored: the drafts are recorded,
      but the checkpoint does not move.
    """
    if isinstance(value, Mapping) and value.get("complete") is True and rejected_count == 0:
        return allowed_source_ids[-1] if allowed_source_ids else None
    cited: set[str] = set()
    for draft in drafts:
        cited.update(draft.source_entry_ids)
    prefix_end: str | None = None
    for sid in allowed_source_ids:
        if sid not in cited:
            break
        prefix_end = sid
    return prefix_end


# ── run_observer (Part A return contract) ────────────────────────────────────


def _now_local_timestamp() -> str:
    """Upstream ``nowTimestamp``: the current local display time."""
    return datetime.fromtimestamp(time.time()).strftime("%Y-%m-%d %H:%M")


async def run_observer(
    model_id: str,
    chunk: SerializedChunk,
    prior_observations: Sequence[str],
    prior_reflections: Sequence[str],
    adapters: Sequence[ChatAdapter],
    context_window: int,
    max_observations: int = 40,
    max_tokens: int = 4096,
    fallback_timestamp: str | None = None,
) -> ObserverResult | ModelCallResult | None:
    """Run the observer over one chunk; the Part A return contract.

    - ``ObserverResult`` on success (covers to the last id when the
      response is a clean close, else to the contiguous cited prefix);
    - the ``ModelCallResult`` with ``ok=False`` on provider failure
      (the runtime cools that model candidate);
    - ``None`` for a skip: over budget, malformed JSON, a response that
      fails validation, or a chunk with no source ids at all (no model
      call is made in that last case). A skip is never cooled.

    Never raises, except ``asyncio.CancelledError``, which propagates.
    """
    if not chunk.source_ids:
        return None
    fallback = fallback_timestamp if fallback_timestamp is not None else _now_local_timestamp()
    request = build_observer_request(model_id, chunk, prior_observations, prior_reflections, context_window, max_tokens)
    call = await call_model(request, adapters)
    if call is None or not call.ok:
        return call
    parsed = _validate_observer_response(call.data, chunk.source_ids, max_observations, chunk.source_timestamps, fallback)
    if parsed is None:
        return None
    drafts, rejected, complete, was_empty = parsed
    if not drafts and not (was_empty and complete):
        return None
    return ObserverResult(
        observations=drafts,
        covers_up_to_id=observer_coverage(call.data, chunk.source_ids, drafts, rejected),
    )
