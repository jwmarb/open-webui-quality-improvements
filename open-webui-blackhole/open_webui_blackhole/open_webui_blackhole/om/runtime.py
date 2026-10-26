"""Observational-memory runtime (Task 9 of the pi-blackhole port).

Ties the three memory workers (Observer, Reflector, Dropper) together. It
decides when each runs, which model it uses, what happens on failure, and what
gets saved — without ever blocking or breaking the user's chat.

Ported behavior (from pi-blackhole ``src/om/runtime.ts`` / ``consolidation.ts``
/ ``cooldown.ts``), reduced to the single-shot machinery this port uses — no
multi-batch, pending, or manual-mode state:

- ``resolve_model_candidates`` — the configured chain, deduped with order
  kept, or ``(chat_model_id,)`` when the chain is empty.
- ``is_cooldown_active`` — reads ``state.cooldowns[worker][model_id]``.
- ``unobserved_entries`` — the transcript at/after the observer checkpoint.
- ``should_observe`` — the Filter's scheduling predicate.
- ``run_cycle`` — runs the Observer stage, then the Reflector stage, then the
  Dropper stage, under a per-chat in-flight guard and a persisted retry gate.

Every store call runs on a worker thread (``asyncio.to_thread``); every state
write re-reads the row, changes only ``last_observer_checkpoint`` /
``cooldowns`` / ``cursors``, and saves — so a concurrent ``force_compact`` set
by the Action plugin is never clobbered. A stage never raises: a stage whose
candidates fail or give no usable output logs one WARNING (worker, models,
reasons) and sets the retry gate; ``asyncio.CancelledError`` always
propagates.

Nothing here imports a host runtime.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Mapping, Sequence, TypeVar, cast

from open_webui_blackhole.compile import estimate_tokens, text_of
from open_webui_blackhole.config import BlackholeConfig
from open_webui_blackhole.ledger import ChatState, LedgerStore
from open_webui_blackhole.om import ModelCallResult, resolve_context_window
from open_webui_blackhole.om.model_call import one_line
from open_webui_blackhole.om.agents.common import observation_summary_line, reflection_summary_line
from open_webui_blackhole.om.agents.dropper import run_dropper as _run_dropper
from open_webui_blackhole.om.agents.observer import (
    ChunkEntry,
    ObserverResult,
    SerializedChunk,
    run_observer as _run_observer,
    serialize_chunk,
)
from open_webui_blackhole.om.agents.reflector import ReflectionDraft, run_reflector as _run_reflector
from open_webui_blackhole.om.records import (
    active_observation_entries,
    entry_to_observation,
    entry_to_reflection,
    observation_entry,
    reflection_entries,
    reflection_entry,
    tombstoned,
)

__all__ = [
    "CHUNK_MAX_TOKENS",
    "DEFAULT_POOL_BUDGET_TOKENS",
    "InFlightGuard",
    "PRIOR_LINES_MAX_TOKENS",
    "RETRY_GATE_SECONDS",
    "RuntimeDependencies",
    "TranscriptEntry",
    "is_cooldown_active",
    "resolve_model_candidates",
    "run_cycle",
    "should_observe",
    "unobserved_entries",
]

# ── Constants ────────────────────────────────────────────────────────────────

#: The retry gate after a non-successful stage, in seconds.
RETRY_GATE_SECONDS = 30
#: The dropper's pool-pressure budget, in tokens.
DEFAULT_POOL_BUDGET_TOKENS = 20_000
#: The per-stage input cap, in tokens (the larger of the two caps below).
CHUNK_MAX_TOKENS = 40_000
#: The per-stage budget for the "prior lines" context, in tokens.
PRIOR_LINES_MAX_TOKENS = 6_000


# ── Data model ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TranscriptEntry:
    """One transcript row already in the recall-index space.

    ``index`` is the ``#N`` recall index; ``message`` is a Chat Completions
    row; ``timestamp`` is epoch seconds (the host shim normalizes it — a
    non-numeric value or a bool becomes ``None``; a value above ``1e11`` is
    milliseconds and is divided by 1000 when the runtime reads it).
    """

    index: int
    message: Mapping[str, object]
    timestamp: float | None


class InFlightGuard:
    """A process-local per-chat in-flight guard.

    A tiny set-based guard: ``begin`` claims a chat id (returning ``False``
    when it is already claimed) and ``end`` releases it. The module default
    instance is shared by the whole process.
    """

    def __init__(self) -> None:
        self._in_flight: set[str] = set()

    def begin(self, chat_id: str) -> bool:
        if chat_id in self._in_flight:
            return False
        self._in_flight.add(chat_id)
        return True

    def end(self, chat_id: str) -> None:
        self._in_flight.discard(chat_id)


#: The process-wide default guard (shared by every runtime that does not
#: supply its own).
_DEFAULT_GUARD = InFlightGuard()


#: The injectable worker callables (their real signatures are wider; ``...``
#: keeps the dependency contract loose and mypy-clean).
RunObserver = Callable[..., Awaitable[ObserverResult | ModelCallResult | None]]
RunReflector = Callable[..., Awaitable[tuple[ReflectionDraft, ...] | ModelCallResult | None]]
RunDropper = Callable[..., Awaitable[tuple[str, ...] | ModelCallResult | None]]


@dataclass
class RuntimeDependencies:
    """Everything ``run_cycle`` needs; the worker callables are injectable for tests."""

    config: BlackholeConfig
    store: LedgerStore
    adapters: Sequence[object]
    models: Mapping[str, Mapping[str, object]]
    clock: Callable[[], float] = time.time
    guard: InFlightGuard = _DEFAULT_GUARD
    run_observer: RunObserver = _run_observer
    run_reflector: RunReflector = _run_reflector
    run_dropper: RunDropper = _run_dropper


# ── Public scheduling helpers ────────────────────────────────────────────────


def resolve_model_candidates(worker: str, config: BlackholeConfig, chat_model_id: str) -> tuple[str, ...]:
    """The worker's configured chain, deduped with order kept.

    When the chain is empty the chat model is inherited: ``(chat_model_id,)``.
    """
    chain = getattr(config.models, worker)
    if not chain:
        return (chat_model_id,)
    seen: set[str] = set()
    candidates: list[str] = []
    for model_id in chain:
        if model_id not in seen:
            seen.add(model_id)
            candidates.append(model_id)
    return tuple(candidates)


def is_cooldown_active(state: ChatState, worker: str, model_id: str, now: float) -> bool:
    """True when ``model_id`` is in cooldown for ``worker`` at ``now``."""
    return state.cooldowns.get(worker, {}).get(model_id, 0) > now


def unobserved_entries(transcript: Sequence[TranscriptEntry], state: ChatState) -> tuple[TranscriptEntry, ...]:
    """The transcript rows at/after the observer checkpoint."""
    checkpoint = state.last_observer_checkpoint or 0
    return tuple(entry for entry in transcript if entry.index >= checkpoint)


def should_observe(state: ChatState, unobserved_tokens: int, config: BlackholeConfig, now: float | None = None) -> bool:
    """The Filter's scheduling predicate for a consolidation cycle."""
    if not config.memory.enabled:
        return False
    if unobserved_tokens < config.memory.observer_threshold_tokens:
        return False
    if now is not None and now < state.cursors.get("retry_gate_until", 0):
        return False
    return True


# ── Timestamp normalization ──────────────────────────────────────────────────


def _normalize_timestamp(value: object) -> float | None:
    """A non-numeric value or a bool becomes ``None``; a value above ``1e11``
    is milliseconds and is divided by 1000."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e11:
            return v / 1000
        return v
    return None


# ── State writes (re-read, change only the allowed fields, save) ────────────


async def _update_state(store: LedgerStore, chat_id: str, change: Callable[[ChatState], None]) -> None:
    """Re-read the row, apply ``change`` to the state, and save — in one thread
    call, so a concurrent writer is never clobbered by a stale copy."""

    def _apply() -> None:
        state = store.get_state(chat_id)
        change(state)
        store.save_state(state)

    await asyncio.to_thread(_apply)


async def _set_retry_gate(deps: RuntimeDependencies, chat_id: str, now: float) -> None:
    gate = now + RETRY_GATE_SECONDS

    def change(state: ChatState) -> None:
        state.cursors["retry_gate_until"] = gate

    await _update_state(deps.store, chat_id, change)


async def _cool_candidate(deps: RuntimeDependencies, chat_id: str, worker: str, model_id: str, now: float) -> None:
    until = now + deps.config.cooldown_seconds

    def change(state: ChatState) -> None:
        state.cooldowns.setdefault(worker, {})[model_id] = until

    await _update_state(deps.store, chat_id, change)


# ── Sizing helpers ───────────────────────────────────────────────────────────


def _stage_cap(context_window: int) -> int:
    """``min(CHUNK_MAX_TOKENS, context_window // 2)`` — the per-candidate input cap."""
    return min(CHUNK_MAX_TOKENS, context_window // 2)


def _build_chunk(unobserved: Sequence[TranscriptEntry], context_window: int) -> SerializedChunk:
    """The oldest-first prefix of ``unobserved`` that fits the stage cap, always
    at least one entry, serialized into a chunk."""
    cap = _stage_cap(context_window)
    selected: list[TranscriptEntry] = []
    total = 0
    for entry in unobserved:
        t = estimate_tokens(text_of(entry.message.get("content")))
        if selected and total + t > cap:
            break
        selected.append(entry)
        total += t
    chunks = [
        ChunkEntry(source_id=f"#{entry.index}", message=entry.message, timestamp=_normalize_timestamp(entry.timestamp))
        for entry in selected
    ]
    return serialize_chunk(chunks)


def _build_batch(pairs: Sequence[tuple[int, int]], context_window: int) -> list[int]:
    """The oldest-first prefix of ``(position, line_tokens)`` that fits the stage
    cap, always at least one entry. Returns the selected entry positions."""
    cap = _stage_cap(context_window)
    selected: list[int] = []
    total = 0
    for position, t in pairs:
        if selected and total + t > cap:
            break
        selected.append(position)
        total += t
    return selected

_EntryT = TypeVar("_EntryT")
_DraftT = TypeVar("_DraftT")


def _prior_lines(
    entries: Sequence[_EntryT],
    draft_fn: Callable[[_EntryT], _DraftT | None],
    line_fn: Callable[[_DraftT], str],
    max_tokens: int,
) -> list[str]:
    """The newest entries whose summary lines fit ``max_tokens`` in total,
    rendered oldest-first."""
    ordered = sorted(entries, key=lambda entry: _created_at(entry), reverse=True)
    lines: list[str] = []
    total = 0
    for entry in ordered:
        draft = draft_fn(entry)
        if draft is None:
            continue
        line = line_fn(draft)
        t = estimate_tokens(line)
        if lines and total + t > max_tokens:
            break
        lines.append(line)
        total += t
    lines.reverse()
    return lines


def _created_at(entry: object) -> float:
    return float(getattr(entry, "created_at", 0.0) or 0.0)


# ── Shared candidate loop ────────────────────────────────────────────────────


#: Longest provider error kept per candidate in the stage warning. Short on
#: purpose: provider 4xx bodies can echo fragments of the (chat-derived) prompt.
_WARN_REASON_CHARS = 160

_log = logging.getLogger(__name__)


def _reason(text: str) -> str:
    """A log-safe reason: one line, bounded."""
    return one_line(text, _WARN_REASON_CHARS)


def _warn_stage(worker: str, chat_id: str, failures: Sequence[tuple[str, str]], succeeded_with: str | None) -> None:
    """One WARNING for a stage whose model candidates failed.

    Bounded and single-line: each reason is flattened and truncated, so a
    provider error body or a long model chain cannot produce an oversized or
    multi-line record.
    """
    if not failures:
        return
    attempts = "; ".join(f"{model_id}: {_reason(reason)}" for model_id, reason in failures)
    if succeeded_with:
        _log.warning("blackhole %s: %d candidate(s) failed for chat %s (recovered with %s): %s",
                     worker, len(failures), chat_id, succeeded_with, attempts)
    else:
        _log.warning("blackhole %s produced no usable output for chat %s: %s", worker, chat_id, attempts)


async def _run_worker_stage(
    *,
    deps: RuntimeDependencies,
    chat_id: str,
    chat_model_id: str,
    worker: str,
    chain: tuple[str, ...],
    state: ChatState,
    now: float,
    call: Callable[[str, int], Awaitable[object]],
    persist: Callable[[object], Awaitable[None]],
) -> bool:
    """Drive the worker over its model candidates. Returns ``True`` on a
    successful (persisted) stage; ``False`` when the stage is skipped, fails,
    or throws (all of which set the retry gate).

    Emits at most one WARNING per invocation, naming the worker and every
    candidate whose model call failed, with the reason. A worker that skips
    (returns ``None``: nothing to observe, or output that parsed but held
    nothing valid) logs at INFO instead, since it is usually a permanent
    property of the chunk rather than a model fault. Unknown models, cooled
    candidates and a successful first candidate log nothing.
    """
    failures: list[tuple[str, str]] = []
    for model_id in resolve_model_candidates(worker, deps.config, chat_model_id):
        model = deps.models.get(model_id)
        if model is None:
            continue
        if is_cooldown_active(state, worker, model_id, now):
            continue
        context_window = resolve_context_window(model)
        try:
            result = await call(model_id, context_window)
            if result is None:
                _warn_stage(worker, chat_id, failures, None)
                # call_model logs the specific cause (over budget / no JSON) at INFO
                # just before; a skip with no model call has an empty chunk.
                _log.info("blackhole %s skipped for chat %s (candidate %s): nothing recordable", worker, chat_id, model_id)
                await _set_retry_gate(deps, chat_id, now)
                return False
            if isinstance(result, ModelCallResult) and not result.ok:
                failures.append((model_id, result.error or "model call failed"))
                # A configured candidate cools on any failure; the inherited chat
                # model only when the failure is cooldown-worthy (a truncated or
                # reasoning-only answer is).
                if chain or result.cooldown_worthy:
                    await _cool_candidate(deps, chat_id, worker, model_id, now)
                continue
            # Persist inside the same try/except so a persist failure sets the
            # retry gate too; CancelledError still propagates.
            await persist(result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Class name only: persistence and agent exceptions can embed
            # chat-derived text (e.g. SQL parameters).
            failures.append((model_id, f"{type(exc).__name__} (see debug log)"))
            _log.debug("blackhole %s stage error for chat %s on %s", worker, chat_id, model_id, exc_info=True)
            _warn_stage(worker, chat_id, failures, None)
            await _set_retry_gate(deps, chat_id, now)
            return False
        _warn_stage(worker, chat_id, failures, model_id)
        return True
    _warn_stage(worker, chat_id, failures, None)
    await _set_retry_gate(deps, chat_id, now)
    return False


# ── Stages ───────────────────────────────────────────────────────────────────


async def _observer_stage(
    chat_id: str,
    user_id: str | None,
    chat_model_id: str,
    transcript: Sequence[TranscriptEntry],
    state: ChatState,
    now: float,
    deps: RuntimeDependencies,
) -> None:
    unobserved = unobserved_entries(transcript, state)
    tokens = sum(estimate_tokens(text_of(entry.message.get("content"))) for entry in unobserved)
    if not should_observe(state, tokens, deps.config, now):
        return

    entries = await asyncio.to_thread(deps.store.list_entries, chat_id)
    prior_observations = _prior_lines(
        active_observation_entries(entries), entry_to_observation, observation_summary_line, PRIOR_LINES_MAX_TOKENS
    )
    prior_reflections = _prior_lines(
        reflection_entries(entries), entry_to_reflection, reflection_summary_line, PRIOR_LINES_MAX_TOKENS
    )
    max_observations = deps.config.memory.observer_max_observations

    async def call(model_id: str, context_window: int) -> object:
        chunk = _build_chunk(unobserved, context_window)
        return await deps.run_observer(
            model_id,
            chunk,
            prior_observations,
            prior_reflections,
            deps.adapters,
            context_window,
            max_observations=max_observations,
        )

    async def persist(result: object) -> None:
        await _persist_observations(deps, chat_id, user_id, now, result)

    await _run_worker_stage(
        deps=deps,
        chat_id=chat_id,
        chat_model_id=chat_model_id,
        worker="observer",
        chain=deps.config.models.observer,
        state=state,
        now=now,
        call=call,
        persist=persist,
    )


async def _persist_observations(deps: RuntimeDependencies, chat_id: str, user_id: str | None, now: float, result: object) -> None:
    assert isinstance(result, ObserverResult)
    # Persist the ledger entries FIRST, then advance the checkpoint.
    # Appended observations get strictly increasing created_at values so a
    # same-timestamp group can never straddle the reflector's created_at
    # cursor: base = max(now, latest + 1e-3) where latest is the max
    # created_at among the chat's existing entries (0 when none), and the
    # i-th appended observation is stamped base + i * 1e-3. The max matters:
    # now + i * 1e-3 alone still collides when two observer runs happen
    # within one clock tick.
    entries = await asyncio.to_thread(deps.store.list_entries, chat_id)
    latest = max((entry.created_at for entry in entries), default=0.0)
    base = max(now, latest + 1e-3)
    for i, draft in enumerate(result.observations):
        entry = observation_entry(draft, chat_id, user_id, created_at=base + i * 1e-3)
        await asyncio.to_thread(deps.store.append_entry, entry)
    if result.covers_up_to_id is not None:
        checkpoint = int(result.covers_up_to_id.lstrip("#")) + 1

        def change(state: ChatState) -> None:
            state.last_observer_checkpoint = checkpoint

        await _update_state(deps.store, chat_id, change)


async def _reflector_stage(
    chat_id: str,
    user_id: str | None,
    chat_model_id: str,
    state: ChatState,
    now: float,
    deps: RuntimeDependencies,
) -> None:
    entries = await asyncio.to_thread(deps.store.list_entries, chat_id)
    active_obs_entries = active_observation_entries(entries)
    reflection_entries_rows = reflection_entries(entries)
    reflector_cursor = state.cursors.get("reflector", 0)
    new_entries = [entry for entry in active_obs_entries if entry.created_at > reflector_cursor]
    # Only rows that convert to a valid observation count toward the trigger:
    # invalid rows must never trigger a stage that then skips.
    new_observations = [draft for draft in (entry_to_observation(entry) for entry in new_entries) if draft is not None]
    if len(new_observations) < deps.config.memory.reflector_trigger_observations:
        return

    active_observations = [draft for draft in (entry_to_observation(entry) for entry in active_obs_entries) if draft is not None]
    reflections = [draft for draft in (entry_to_reflection(entry) for entry in reflection_entries_rows) if draft is not None]
    # (position, summary-line tokens) for the batch sizing, oldest first.
    new_pairs = []
    for position, entry in enumerate(new_entries):
        draft = entry_to_observation(entry)
        if draft is not None:
            new_pairs.append((position, estimate_tokens(observation_summary_line(draft))))
    batch_max_created = [0.0]

    async def call(model_id: str, context_window: int) -> object:
        positions = _build_batch(new_pairs, context_window)
        batch_entries = [new_entries[position] for position in positions]
        batch_max_created[0] = max((entry.created_at for entry in batch_entries), default=0.0)
        batch = [draft for draft in (entry_to_observation(entry) for entry in batch_entries) if draft is not None]
        batch_ids = {draft.id for draft in batch}
        # Disjointness Task 7 requires: existing observations are the active
        # pool minus the batch; existing reflections are the full reflection set.
        existing_observations = [draft for draft in active_observations if draft.id not in batch_ids]
        return await deps.run_reflector(
            model_id,
            batch,
            new_reflections=(),
            adapters=deps.adapters,
            context_window=context_window,
            existing_reflections=reflections,
            existing_observations=existing_observations,
        )

    async def persist(result: object) -> None:
        for draft in _as_reflection_tuple(result):
            entry = reflection_entry(draft, chat_id, user_id, created_at=now)
            await asyncio.to_thread(deps.store.append_entry, entry)

        def change(state: ChatState) -> None:
            state.cursors["reflector"] = batch_max_created[0]

        await _update_state(deps.store, chat_id, change)

    await _run_worker_stage(
        deps=deps,
        chat_id=chat_id,
        chat_model_id=chat_model_id,
        worker="reflector",
        chain=deps.config.models.reflector,
        state=state,
        now=now,
        call=call,
        persist=persist,
    )


def _as_reflection_tuple(result: object) -> tuple[ReflectionDraft, ...]:
    if isinstance(result, tuple):
        return cast(tuple[ReflectionDraft, ...], result)
    return ()


async def _dropper_stage(
    chat_id: str,
    user_id: str | None,
    chat_model_id: str,
    state: ChatState,
    now: float,
    deps: RuntimeDependencies,
) -> None:
    entries = await asyncio.to_thread(deps.store.list_entries, chat_id)
    active_obs_entries = active_observation_entries(entries)
    reflection_entries_rows = reflection_entries(entries)
    if len(active_obs_entries) < deps.config.memory.dropper_trigger_observations:
        return
    dropper_cursor = state.cursors.get("dropper", 0)
    if not any(entry.created_at > dropper_cursor for entry in active_obs_entries):
        return

    active_observations = [draft for draft in (entry_to_observation(entry) for entry in active_obs_entries) if draft is not None]
    reflections = [draft for draft in (entry_to_reflection(entry) for entry in reflection_entries_rows) if draft is not None]
    pool_max_created = max((entry.created_at for entry in active_obs_entries), default=0.0)

    async def call(model_id: str, context_window: int) -> object:
        return await deps.run_dropper(
            model_id,
            active_observations,
            reflections,
            deps.adapters,
            context_window,
            budget_tokens=DEFAULT_POOL_BUDGET_TOKENS,
        )

    async def persist(result: object) -> None:
        dropped = set(result) if isinstance(result, tuple) else set()
        for entry in active_obs_entries:
            if entry.id in dropped:
                await asyncio.to_thread(deps.store.append_entry, tombstoned(entry, now))

        def change(state: ChatState) -> None:
            state.cursors["dropper"] = pool_max_created

        await _update_state(deps.store, chat_id, change)

    await _run_worker_stage(
        deps=deps,
        chat_id=chat_id,
        chat_model_id=chat_model_id,
        worker="dropper",
        chain=deps.config.models.dropper,
        state=state,
        now=now,
        call=call,
        persist=persist,
    )


# ── run_cycle ────────────────────────────────────────────────────────────────


async def run_cycle(
    chat_id: str,
    user_id: str | None,
    chat_model_id: str,
    transcript: Sequence[TranscriptEntry],
    dependencies: RuntimeDependencies,
) -> None:
    """Run one consolidation cycle for ``chat_id``; never raises.

    Order: bail on disabled memory; bail when the chat is already in flight;
    load the state and bail on the retry gate; then run the Observer, Reflector
    and Dropper stages. Every store call runs on a thread; a failed model call logs
    one WARNING per stage (a plain skip logs at INFO) and sets the retry gate; ``asyncio.CancelledError``
    propagates.
    """
    if not dependencies.config.memory.enabled:
        return
    if not dependencies.guard.begin(chat_id):
        return
    try:
        now = dependencies.clock()
        state = await asyncio.to_thread(dependencies.store.get_state, chat_id)
        if now < state.cursors.get("retry_gate_until", 0):
            return
        await _observer_stage(chat_id, user_id, chat_model_id, transcript, state, now, dependencies)
        await _reflector_stage(chat_id, user_id, chat_model_id, state, now, dependencies)
        await _dropper_stage(chat_id, user_id, chat_model_id, state, now, dependencies)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a worker must never break the chat
        logging.getLogger(__name__).debug("run_cycle(%s) failed: %s", chat_id, exc)
    finally:
        dependencies.guard.end(chat_id)
