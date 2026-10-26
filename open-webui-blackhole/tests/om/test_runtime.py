"""Tests for the observational-memory runtime (Task 9).

The runtime ties the three memory workers (Observer, Reflector, Dropper)
together: it decides when each runs, which model it uses, what happens on
failure, and what gets saved — without ever blocking or breaking the user's
chat.

Pins:
- ``resolve_model_candidates``: empty chain inherits the chat model, and a
  configured chain is deduped with order kept.
- ``is_cooldown_active`` / ``unobserved_entries``.
- ``should_observe``: threshold (7999/8000), disabled memory, retry gate.
- ``run_cycle``: unknown-model skip + fallback, worker-scoped cooldown,
  non-propagation of a worker failure, fallback order, cooled-candidate skip,
  checkpoint semantics (``None`` skip, unanchored, covered), ``max_observations``
  forwarding, reflector trigger/cursor/disjointness, dropper trigger/tombstone/
  no re-evaluation of an unchanged pool, in-flight suppression,
  ``force_compact`` survival, timestamp normalization, ``CancelledError``
  propagation through the in-flight guard, monotonic ``created_at`` under a
  frozen clock, persist-failure retry gate, reflector batch-cap coverage of
  every observation, and valid-only rows counting toward the reflector trigger.

Async tests are plain sync functions calling ``asyncio.run`` — no
pytest-asyncio dependency.
"""

from __future__ import annotations

import asyncio
import json
import logging
import pytest
from datetime import datetime
from dataclasses import replace
from open_webui_blackhole.config import BlackholeConfig, default_config
from open_webui_blackhole.ledger import ChatState, LedgerEntry, SQLiteLedgerStore
from open_webui_blackhole.om.agents import dropper as dropper_mod
from open_webui_blackhole.om.agents import observer as observer_mod
from open_webui_blackhole.om.agents import reflector as reflector_mod
from open_webui_blackhole.om.agents.observer import ObservationDraft, ObserverResult
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.om.model_call import AdapterCompletion
from open_webui_blackhole.om.records import (
    active_observation_entries,
    observation_entry,
    reflection_entry,
)
from open_webui_blackhole.om.runtime import (
    RETRY_GATE_SECONDS,
    InFlightGuard,
    RuntimeDependencies,
    TranscriptEntry,
    is_cooldown_active,
    resolve_model_candidates,
    run_cycle,
    should_observe,
    unobserved_entries,
)
from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import make_entry_id

CHAT = "c1"
USER = "u1"
CHAT_MODEL = "provider/chat"


# ── Config / transcript / store helpers ──────────────────────────────────────


def make_config(observer: tuple[str, ...] = (), reflector: tuple[str, ...] = (), dropper: tuple[str, ...] = ()) -> BlackholeConfig:
    """A default config with explicit per-worker model chains."""
    base = default_config()
    models = replace(base.models, observer=observer, reflector=reflector, dropper=dropper)
    return replace(base, models=models)


def make_transcript(n_entries: int = 4, chars_per_entry: int = 10_000, start_index: int = 0) -> tuple[TranscriptEntry, ...]:
    """A transcript in the recall-index space. 4 x 10k chars = 10k tokens."""
    return tuple(
        TranscriptEntry(
            index=start_index + i,
            message={"role": "user", "content": "x" * chars_per_entry},
            timestamp=1000.0 + i,
        )
        for i in range(n_entries)
    )


def _seed_observations(
    store: SQLiteLedgerStore,
    n: int,
    created_at: float = 1000.0,
    token_size: int = 100,
) -> list[str]:
    """Seed ``n`` active observations; return their ids."""
    ids: list[str] = []
    for i in range(n):
        content = f"seeded observation {i:02d}".ljust(token_size * 4, "x")
        draft = ObservationDraft(
            id=make_entry_id(content),
            content=content,
            relevance="low",
            source_entry_ids=(f"#seed{i}",),
            timestamp="2026-01-01 00:00",
            token_count=estimate_tokens(content),
        )
        store.append_entry(observation_entry(draft, CHAT, USER, created_at))
        ids.append(draft.id)
    return ids


def _seed_reflection(store: SQLiteLedgerStore, content: str, created_at: float, support: str) -> str:
    draft = ReflectionDraft(
        id=make_entry_id(content),
        content=content,
        supporting_observation_ids=(support,),
        token_count=estimate_tokens(content),
    )
    store.append_entry(reflection_entry(draft, CHAT, USER, created_at))
    return draft.id


# ── Adapter / worker fakes ───────────────────────────────────────────────────


class RecordingAdapter:
    """A ChatAdapter fake that records ``(model_id, task)`` per call."""

    def __init__(self, result: str | None = None, exc: BaseException | None = None, delay: float = 0.0) -> None:
        self.attempts: list[tuple[str, str]] = []
        self._result = result
        self._exc = exc
        self._delay = delay

    async def complete(self, model_id: str, messages: object, max_tokens: int, task: str) -> str:
        self.attempts.append((model_id, task))
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._exc is not None:
            raise self._exc
        return self._result if self._result is not None else ""


class ConditionalAdapter:
    """Fails for the models in ``fail_for``, succeeds with ``success_json`` for the rest."""

    def __init__(self, fail_for: frozenset[str] = frozenset(), success_json: str = "") -> None:
        self.attempts: list[tuple[str, str]] = []
        self._fail_for = set(fail_for)
        self._success = success_json

    async def complete(self, model_id: str, messages: object, max_tokens: int, task: str) -> str:
        self.attempts.append((model_id, task))
        if model_id in self._fail_for:
            raise Exception("429 Too Many Requests")
        return self._success


class TaskDispatchingAdapter:
    """Returns a valid per-task JSON response, recording ``(model_id, task)`` per call."""

    def __init__(self) -> None:
        self.attempts: list[tuple[str, str]] = []

    async def complete(self, model_id: str, messages: object, max_tokens: int, task: str) -> str:
        self.attempts.append((model_id, task))
        if task == "blackhole_reflector":
            return json.dumps({"reflections": [], "complete": True})
        if task == "blackhole_dropper":
            return json.dumps({"ids": []})
        return json.dumps({"observations": [], "complete": True})


class ThrowingAppendStore:
    """A store facade whose ``append_entry`` always raises; everything else delegates."""

    def __init__(self, inner: SQLiteLedgerStore) -> None:
        self._inner = inner

    def append_entry(self, entry: LedgerEntry) -> None:
        raise RuntimeError("disk on fire")

    def list_entries(self, chat_id: str) -> list[LedgerEntry]:
        return self._inner.list_entries(chat_id)

    def get_state(self, chat_id: str) -> ChatState:
        return self._inner.get_state(chat_id)

    def save_state(self, state: ChatState) -> None:
        self._inner.save_state(state)


def observer_json(source_ids: list[str], complete: bool = True, relevance: str = "critical") -> str:
    obs = [
        {"content": f"fact {i} " + "y" * 20, "relevance": relevance, "sourceEntryIds": [sid]}
        for i, sid in enumerate(source_ids)
    ]
    return json.dumps({"observations": obs, "complete": complete})


def reflector_json(support_id: str, n: int = 1) -> str:
    refs = [{"content": f"reflection {i} " + "z" * 20, "supportingObservationIds": [support_id]} for i in range(n)]
    return json.dumps({"reflections": refs, "complete": True})


def dropper_json(ids: list[str]) -> str:
    return json.dumps({"ids": list(ids), "reason": "redundant"})


def make_recording_run_observer(result: object) -> tuple[object, list[dict[str, object]]]:
    calls: list[dict[str, object]] = []

    async def run_observer(
        model_id: str,
        chunk: object,
        prior_observations: object,
        prior_reflections: object,
        adapters: object,
        context_window: int,
        max_observations: int = 40,
        max_tokens: int = 4096,
        fallback_timestamp: str | None = None,
    ) -> object:
        src = getattr(chunk, "source_ids", ())
        ts = getattr(chunk, "source_timestamps", {})
        calls.append(
            {
                "model_id": model_id,
                "context_window": context_window,
                "max_observations": max_observations,
                "prior_observations": list(prior_observations),
                "prior_reflections": list(prior_reflections),
                "chunk_source_ids": list(src),
                "chunk_source_timestamps": dict(ts),
            }
        )
        return result

    return run_observer, calls


def make_recording_run_reflector(result: object) -> tuple[object, list[dict[str, object]]]:
    calls: list[dict[str, object]] = []

    async def run_reflector(
        model_id: str,
        observations: object,
        new_reflections: object,
        adapters: object,
        context_window: int,
        existing_reflections: object = (),
        existing_observations: object = (),
        max_tokens: int = 4096,
    ) -> object:
        calls.append(
            {
                "model_id": model_id,
                "observations": list(observations),
                "new_reflections": list(new_reflections),
                "existing_reflections": list(existing_reflections),
                "existing_observations": list(existing_observations),
            }
        )
        return result

    return run_reflector, calls


def deps(
    cfg: BlackholeConfig,
    store: SQLiteLedgerStore,
    adapter: object,
    models: dict[str, dict[str, object]],
    clock: object,
    *,
    guard: InFlightGuard | None = None,
    run_observer: object | None = None,
    run_reflector: object | None = None,
    run_dropper: object | None = None,
) -> RuntimeDependencies:
    return RuntimeDependencies(
        config=cfg,
        store=store,
        adapters=(adapter,),
        models=models,
        clock=clock,
        guard=guard if guard is not None else InFlightGuard(),
        run_observer=run_observer if run_observer is not None else observer_mod.run_observer,
        run_reflector=run_reflector if run_reflector is not None else reflector_mod.run_reflector,
        run_dropper=run_dropper if run_dropper is not None else dropper_mod.run_dropper,
    )


# ── resolve_model_candidates ─────────────────────────────────────────────────


def test_empty_worker_chain_inherits_chat_model():
    assert resolve_model_candidates("observer", default_config(), CHAT_MODEL) == (CHAT_MODEL,)
    assert resolve_model_candidates("reflector", default_config(), "a/b") == ("a/b",)


def test_resolve_model_candidates_dedupes_and_keeps_order():
    cfg = make_config(observer=("a", "b", "a", "c"))
    assert resolve_model_candidates("observer", cfg, CHAT_MODEL) == ("a", "b", "c")


def test_resolve_model_candidates_ignores_chat_model_when_chain_set():
    cfg = make_config(dropper=("x", "y"))
    assert resolve_model_candidates("dropper", cfg, CHAT_MODEL) == ("x", "y")


# ── is_cooldown_active / unobserved_entries ──────────────────────────────────


def test_is_cooldown_active():
    state = ChatState(chat_id=CHAT, cooldowns={"observer": {"provider/chat": 1060.0}})
    assert is_cooldown_active(state, "observer", "provider/chat", 1000.0) is True
    assert is_cooldown_active(state, "observer", "provider/chat", 1060.0) is False
    assert is_cooldown_active(state, "observer", "provider/chat", 1061.0) is False
    # Missing worker / model reads as 0, never active.
    assert is_cooldown_active(state, "reflector", "provider/chat", 1000.0) is False
    assert is_cooldown_active(state, "observer", "other/model", 1000.0) is False


def test_unobserved_entries_respects_checkpoint():
    transcript = make_transcript(n_entries=5)  # indices 0..4
    assert len(unobserved_entries(transcript, ChatState(chat_id=CHAT))) == 5
    state = ChatState(chat_id=CHAT, last_observer_checkpoint=2)
    assert [e.index for e in unobserved_entries(transcript, state)] == [2, 3, 4]


# ── should_observe ────────────────────────────────────────────────────────────


def test_should_observe_threshold_boundary():
    cfg = make_config()
    state = ChatState(chat_id=CHAT)
    assert should_observe(state, 7999, cfg) is False
    assert should_observe(state, 8000, cfg) is True


def test_should_observe_disabled_memory():
    cfg = make_config()
    cfg = replace(cfg, memory=replace(cfg.memory, enabled=False))
    state = ChatState(chat_id=CHAT)
    assert should_observe(state, 100_000, cfg) is False


def test_should_observe_retry_gate():
    cfg = make_config()
    state = ChatState(chat_id=CHAT, cursors={"retry_gate_until": 1030.0})
    assert should_observe(state, 10_000, cfg, now=1000.0) is False
    assert should_observe(state, 10_000, cfg, now=1030.0) is True
    assert should_observe(state, 10_000, cfg, now=1031.0) is True
    # Without a now, the gate is not consulted.
    assert should_observe(state, 10_000, cfg) is True


# ── run_cycle: model selection and cooldown ──────────────────────────────────


def test_run_cycle_skips_unknown_model_and_uses_fallback(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("missing/model", "known/cheap"))
    adapter = RecordingAdapter(result=observer_json(["#0"]))
    d = deps(cfg, store, adapter, models={"known/cheap": {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(n_entries=2, chars_per_entry=16_000), d))
    assert adapter.attempts == [("known/cheap", "blackhole_observer")]
    assert store.list_entries(CHAT)[0].kind == "observation"


def test_failed_candidate_gets_worker_scoped_cooldown(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()  # empty chains -> inherit the chat model
    adapter = RecordingAdapter(exc=Exception("429 Too Many Requests"))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    state = store.get_state(CHAT)
    assert state.cooldowns["observer"][CHAT_MODEL] == 1060.0
    assert "reflector" not in state.cooldowns


def test_inherited_model_not_cooled_on_non_worthy_failure(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()  # inherit the chat model
    adapter = RecordingAdapter(exc=Exception("something odd that is not retryable"))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    state = store.get_state(CHAT)
    assert "observer" not in state.cooldowns


def test_configured_model_cooled_on_any_failure(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("configured/model",))
    adapter = RecordingAdapter(exc=Exception("something odd that is not retryable"))
    d = deps(cfg, store, adapter, models={"configured/model": {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    state = store.get_state(CHAT)
    assert state.cooldowns["observer"]["configured/model"] == 1060.0


def test_runtime_never_propagates_worker_failure(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()

    async def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("boom")

    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=boom)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))  # must not raise
    state = store.get_state(CHAT)
    assert state.cursors["retry_gate_until"] == 1030.0


def test_cancelled_error_in_adapter_propagates(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    guard = InFlightGuard()
    adapter = RecordingAdapter(exc=asyncio.CancelledError())
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0, guard=guard)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    # The in-flight guard must have released the chat: a following cycle on
    # the same chat reaches the adapter.
    adapter2 = RecordingAdapter(result=observer_json(["#0"]))
    d2 = deps(cfg, store, adapter2, models={CHAT_MODEL: {}}, clock=lambda: 1000.0, guard=guard)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d2))
    assert adapter2.attempts == [(CHAT_MODEL, "blackhole_observer")]


def test_fallback_order_first_fails_second_succeeds(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("bad/model", "good/model"))
    adapter = ConditionalAdapter(fail_for=frozenset({"bad/model"}), success_json=observer_json(["#0"]))
    d = deps(cfg, store, adapter, models={"bad/model": {}, "good/model": {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(n_entries=2, chars_per_entry=16_000), d))
    assert [m for m, _ in adapter.attempts] == ["bad/model", "good/model"]
    assert store.list_entries(CHAT)[0].kind == "observation"


def test_cooled_candidate_is_skipped(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("cooled/model", "fresh/model"))
    # Pre-seed an active cooldown for the first candidate.
    state = store.get_state(CHAT)
    state.cooldowns.setdefault("observer", {})["cooled/model"] = 1050.0
    store.save_state(state)
    adapter = RecordingAdapter(result=observer_json(["#0"]))
    d = deps(cfg, store, adapter, models={"cooled/model": {}, "fresh/model": {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(n_entries=2, chars_per_entry=16_000), d))
    assert [m for m, _ in adapter.attempts] == ["fresh/model"]


# ── run_cycle: checkpoint semantics ──────────────────────────────────────────


def test_none_skip_keeps_checkpoint_and_sets_retry_gate(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    adapter = RecordingAdapter(result="not json at all")  # parse -> None -> skip
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    state = store.get_state(CHAT)
    assert state.last_observer_checkpoint is None
    assert state.cursors["retry_gate_until"] == 1030.0


def test_unanchored_result_stores_obs_but_keeps_checkpoint(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    # Citates #1 (not the first #0) with complete=false -> no head-anchored prefix.
    payload = json.dumps(
        {"observations": [{"content": "fact one " + "y" * 20, "relevance": "low", "sourceEntryIds": ["#1"]}], "complete": False}
    )
    adapter = RecordingAdapter(result=payload)
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(n_entries=2, chars_per_entry=16_000), d))
    state = store.get_state(CHAT)
    entries = store.list_entries(CHAT)
    assert len(entries) == 1
    assert entries[0].kind == "observation"
    assert state.last_observer_checkpoint is None


def test_covered_result_sets_checkpoint_to_last_index_plus_one(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    adapter = RecordingAdapter(result=observer_json(["#0"], complete=True))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(n_entries=2, chars_per_entry=16_000), d))
    state = store.get_state(CHAT)
    assert state.last_observer_checkpoint == 2  # last index (1) + 1


def test_max_observations_forwarded_to_observer(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    result = ObserverResult(observations=(), covers_up_to_id=None)
    run_obs, calls = make_recording_run_observer(result)
    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=run_obs)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    assert calls[0]["max_observations"] == 40
    assert calls[0]["context_window"] == 128_000  # default window, no num_ctx in the registry


# ── run_cycle: reflector ─────────────────────────────────────────────────────


def test_reflector_not_called_below_trigger(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    _seed_observations(store, 11)
    adapter = RecordingAdapter(result=reflector_json("0" * 12))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    assert adapter.attempts == []


def test_reflector_called_at_trigger(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    ids = _seed_observations(store, 12)
    adapter = RecordingAdapter(result=reflector_json(ids[0]))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    assert (CHAT_MODEL, "blackhole_reflector") in adapter.attempts


def test_reflector_cursor_moves_on_success(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    ids = _seed_observations(store, 12, created_at=1000.0)
    adapter = RecordingAdapter(result=reflector_json(ids[0]))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    state = store.get_state(CHAT)
    assert state.cursors["reflector"] == 1000.0  # max created_at in the batch
    assert any(e.kind == "reflection" for e in store.list_entries(CHAT))


def test_reflector_existing_and_batch_disjoint(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    # Large content so the batch is a strict prefix of the active pool.
    ids = _seed_observations(store, 12, token_size=4_000)
    _seed_reflection(store, "a durable reflection " + "w" * 20, 999.0, ids[0])
    run_ref, calls = make_recording_run_reflector(())
    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_reflector=run_ref)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    call = calls[0]
    batch_ids = {o.id for o in call["observations"]}
    existing_obs_ids = {o.id for o in call["existing_observations"]}
    assert batch_ids
    assert existing_obs_ids
    assert batch_ids.isdisjoint(existing_obs_ids)
    # The seeded reflection is carried as an existing reflection, not the batch.
    existing_ref_ids = {r.id for r in call["existing_reflections"]}
    assert existing_ref_ids.isdisjoint(batch_ids)


def test_reflector_reviews_every_observation_despite_batch_cap(tmp_path):
    """The token cap on the reflector batch must not strand observations:
    with strictly increasing ``created_at`` every observation is eventually
    reviewed across cycles, and no observation is reviewed twice."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    contents = [f"batch cap fact {i:02d} " + "y" * 282 for i in range(40)]  # 300 chars each
    drafts = tuple(
        ObservationDraft(
            id=make_entry_id(content),
            content=content,
            relevance="low",
            source_entry_ids=("#0",),
            timestamp="2026-01-01 00:00",
            token_count=estimate_tokens(content),
        )
        for content in contents
    )
    result = ObserverResult(observations=drafts, covers_up_to_id="#3")
    run_obs, _ = make_recording_run_observer(result)
    run_ref, ref_calls = make_recording_run_reflector(())
    # num_ctx 3400 -> stage cap 1700 tokens = exactly 20 summary lines
    # (85 tokens each), well below the 40 lines' 3400 tokens.
    models = {CHAT_MODEL: {"info": {"params": {"num_ctx": 3400}}}}
    transcript = make_transcript(n_entries=4, chars_per_entry=10_000)

    async def run_until_quiescent() -> None:
        clock = [1000.0]
        while True:
            d = deps(
                cfg,
                store,
                RecordingAdapter(),
                models=models,
                clock=lambda: clock[0],
                run_observer=run_obs,
                run_reflector=run_ref,
            )
            before = len(ref_calls)
            await run_cycle(CHAT, USER, CHAT_MODEL, transcript, d)
            if len(ref_calls) == before:
                return
            clock[0] += 31.0  # past any retry gate

    asyncio.run(run_until_quiescent())
    sent = [{o.id for o in call["observations"]} for call in ref_calls]
    assert set().union(*sent) == {draft.id for draft in drafts}
    # The batches never overlap.
    for i, earlier in enumerate(sent):
        for later in sent[i + 1 :]:
            assert earlier.isdisjoint(later)


def test_invalid_new_rows_do_not_trigger_reflector(tmp_path):
    """Twelve new rows that ``entry_to_observation`` rejects (a ``meta``
    without a relevance) must not trigger the reflector, and a stage that is
    not triggered sets no retry gate."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    for i in range(12):
        content = f"invalid meta row {i} " + "y" * 20
        store.append_entry(
            LedgerEntry(
                id=make_entry_id(content),
                chat_id=CHAT,
                user_id=USER,
                kind="observation",
                text=content,
                source_entries=("#0",),
                created_at=1000.0,
                meta={"timestamp": "2026-01-01 00:00", "token_count": estimate_tokens(content)},
            )
        )
    adapter = RecordingAdapter(result=reflector_json("0" * 12))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    assert (CHAT_MODEL, "blackhole_reflector") not in adapter.attempts
    state = store.get_state(CHAT)
    assert state.cursors.get("retry_gate_until", 0) == 0


# ── run_cycle: dropper ───────────────────────────────────────────────────────


def test_dropper_not_called_below_trigger(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    _seed_observations(store, 24)
    adapter = RecordingAdapter(result=dropper_json([]))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    assert all(task != "blackhole_dropper" for _model, task in adapter.attempts)


def test_dropper_tombstones_dropped_id(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    ids = _seed_observations(store, 25)
    drop_id = ids[0]
    adapter = RecordingAdapter(result=dropper_json([drop_id]))
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    entries = store.list_entries(CHAT)
    active = active_observation_entries(entries)
    assert drop_id not in {e.id for e in active}
    dropped = [e for e in entries if e.id == drop_id]
    assert dropped and dropped[0].tombstoned_at is not None


def test_dropper_unchanged_pool_not_re_evaluated(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    _seed_observations(store, 25)
    # Valid per-task responses so no stage sets a retry gate between cycles.
    adapter = TaskDispatchingAdapter()
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d))
    assert (CHAT_MODEL, "blackhole_dropper") in adapter.attempts
    # Second cycle, at a clock past any gate: pool unchanged, dropper cursor
    # advanced past every row.
    adapter2 = TaskDispatchingAdapter()
    d2 = deps(cfg, store, adapter2, models={CHAT_MODEL: {}}, clock=lambda: 1031.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, (), d2))
    assert adapter2.attempts == []


# ── run_cycle: persist semantics ────────────────────────────────────────────


def test_frozen_clock_observer_runs_get_monotonic_created_at(tmp_path):
    """Two observer runs in two cycles at the SAME clock value: every stored
    observation's ``created_at`` is distinct and strictly increasing in
    append order."""
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    contents = [f"frozen fact {i} " + "y" * 20 for i in range(4)]
    results = [
        ObserverResult(
            observations=tuple(
                ObservationDraft(
                    id=make_entry_id(c),
                    content=c,
                    relevance="low",
                    source_entry_ids=("#0",),
                    timestamp="2026-01-01 00:00",
                    token_count=estimate_tokens(c),
                )
                for c in contents[i * 2 : i * 2 + 2]
            ),
            covers_up_to_id=f"#{1 + i * 2}",
        )
        for i in range(2)
    ]

    async def run_observer(
        model_id: str,
        chunk: object,
        prior_observations: object,
        prior_reflections: object,
        adapters: object,
        context_window: int,
        max_observations: int = 40,
        max_tokens: int = 4096,
        fallback_timestamp: str | None = None,
    ) -> object:
        return results.pop(0)

    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=run_observer)
    transcript = make_transcript(n_entries=4, chars_per_entry=16_000)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, transcript, d))
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, transcript, d))
    created = [e.created_at for e in store.list_entries(CHAT) if e.kind == "observation"]
    assert len(created) == 4
    assert len(set(created)) == 4
    assert all(b > a for a, b in zip(created, created[1:]))


def test_persist_failure_sets_retry_gate(tmp_path):
    """A store whose ``append_entry`` raises: the stage ends with the retry
    gate set, and ``run_cycle`` never raises."""
    inner = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    store = ThrowingAppendStore(inner)
    cfg = make_config()
    content = "persist fail fact " + "y" * 20
    draft = ObservationDraft(
        id=make_entry_id(content),
        content=content,
        relevance="low",
        source_entry_ids=("#0",),
        timestamp="2026-01-01 00:00",
        token_count=estimate_tokens(content),
    )
    result = ObserverResult(observations=(draft,), covers_up_to_id="#0")
    run_obs, _ = make_recording_run_observer(result)
    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=run_obs)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))  # must not raise
    state = store.get_state(CHAT)
    assert state.cursors["retry_gate_until"] == 1030.0



# ── run_cycle: concurrency and state preservation ───────────────────────────


def test_inflight_suppression(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    guard = InFlightGuard()
    adapter = RecordingAdapter(result=observer_json(["#0"]), delay=0.2)
    d1 = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0, guard=guard)
    adapter2 = RecordingAdapter(result=observer_json(["#0"]), delay=0.2)
    d2 = deps(cfg, store, adapter2, models={CHAT_MODEL: {}}, clock=lambda: 1000.0, guard=guard)
    transcript = make_transcript()

    async def run_both() -> None:
        await asyncio.gather(
            run_cycle(CHAT, USER, CHAT_MODEL, transcript, d1),
            run_cycle(CHAT, USER, CHAT_MODEL, transcript, d2),
        )

    asyncio.run(run_both())
    assert len(adapter.attempts) + len(adapter2.attempts) == 1


def test_force_compact_survives_a_cycle(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    adapter = RecordingAdapter(result=observer_json(["#0"]), delay=0.1)
    d = deps(cfg, store, adapter, models={CHAT_MODEL: {}}, clock=lambda: 1000.0)
    transcript = make_transcript()

    async def run_with_force() -> None:
        task = asyncio.create_task(run_cycle(CHAT, USER, CHAT_MODEL, transcript, d))
        # Mid-call, while the slow adapter is in flight: flip the flag through
        # the store. The cycle's state save must not clobber it.
        await asyncio.sleep(0.05)
        state = store.get_state(CHAT)
        state.force_compact = True
        store.save_state(state)
        await task

    asyncio.run(run_with_force())
    assert store.get_state(CHAT).force_compact is True


# ── run_cycle: timestamp normalization ───────────────────────────────────────


def test_timestamp_normalization(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    result = ObserverResult(observations=(), covers_up_to_id=None)
    run_obs, calls = make_recording_run_observer(result)
    d = deps(cfg, store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=run_obs)
    transcript = (
        TranscriptEntry(index=0, message={"role": "user", "content": "x" * 40_000}, timestamp=1_700_000_000_000),  # ms
        TranscriptEntry(index=1, message={"role": "user", "content": "x" * 40_000}, timestamp="1700000000"),  # str -> None
        TranscriptEntry(index=2, message={"role": "user", "content": "x" * 40_000}, timestamp=True),  # bool -> None
    )
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, transcript, d))
    ts = calls[0]["chunk_source_timestamps"]
    assert ts["#0"] == datetime.fromtimestamp(1_700_000_000.0).strftime("%Y-%m-%d %H:%M")
    assert ts["#1"] == "????-??-?? ??:??"
    assert ts["#2"] == "????-??-?? ??:??"


def test_retry_gate_constant():
    assert RETRY_GATE_SECONDS == 30


# ── Reasoning-model workers: truncation / reasoning-only / one WARNING ───────


#: The live failure on a reasoning worker: every token spent thinking, no answer.
TRUNCATED = AdapterCompletion(
    content="",
    reasoning_content="thinking " * 500,
    finish_reason="length",
    usage={"completion_tokens": 4096, "completion_tokens_details": {"reasoning_tokens": 4096, "text_tokens": 0}},
)
REASONING_ONLY = AdapterCompletion(content="", reasoning_content='{"observations": []}', finish_reason="stop")


class ScriptedCompletionAdapter:
    """Returns a fixed completion per model id (default: ``default``); records attempts."""

    def __init__(self, per_model: dict[str, object], default: object = "") -> None:
        self.attempts: list[tuple[str, str]] = []
        self._per_model = per_model
        self._default = default

    async def complete(self, model_id: str, messages: object, max_tokens: int, task: str) -> object:
        self.attempts.append((model_id, task))
        return self._per_model.get(model_id, self._default)


def _blackhole_warnings(caplog):
    return [r for r in caplog.records if r.levelno == logging.WARNING and "blackhole" in r.getMessage()]


def _run(cfg, store, adapter, models, transcript=None):
    d = deps(cfg, store, adapter, models=models, clock=lambda: 1000.0)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, transcript or make_transcript(n_entries=2, chars_per_entry=16_000), d))


def test_truncated_observer_cools_model_warns_once_and_uses_fallback(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("xhtoken/spark", "good/model"))
    adapter = ScriptedCompletionAdapter({"xhtoken/spark": TRUNCATED, "good/model": observer_json(["#0", "#1"])})
    _run(cfg, store, adapter, {"xhtoken/spark": {}, "good/model": {}})
    assert [m for m, t in adapter.attempts if t == "blackhole_observer"] == ["xhtoken/spark", "good/model"]
    state = store.get_state(CHAT)
    assert state.cooldowns["observer"]["xhtoken/spark"] == 1060.0
    assert "good/model" not in state.cooldowns.get("observer", {})
    assert [e.kind for e in store.list_entries(CHAT)] == ["observation", "observation"]
    assert state.last_observer_checkpoint == 2
    assert state.cursors.get("retry_gate_until", 0) == 0
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert "observer" in msg and "xhtoken/spark" in msg and "finish_reason=length" in msg
    assert "1 candidate(s) failed" in msg and "recovered with good/model" in msg
    assert "completion=4096 reasoning=4096 text=0" in msg


def test_reasoning_only_inherited_model_is_cooled_and_retry_gated(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()  # inherit the chat model
    _run(cfg, store, ScriptedCompletionAdapter({}, default=REASONING_ONLY), {CHAT_MODEL: {}})
    state = store.get_state(CHAT)
    assert store.list_entries(CHAT) == []
    assert state.last_observer_checkpoint is None
    # Inherited models are normally cooled only on cooldown-worthy failures; this is one.
    assert state.cooldowns["observer"][CHAT_MODEL] == 1060.0
    assert state.cursors["retry_gate_until"] == 1030.0
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1
    assert "reasoning-only" in warnings[0].getMessage() and CHAT_MODEL in warnings[0].getMessage()
    assert "produced no usable output" in warnings[0].getMessage()


def test_multiple_failed_candidates_emit_one_aggregated_warning(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("a/one", "b/two", "c/three"))
    adapter = ScriptedCompletionAdapter({}, default=TRUNCATED)
    _run(cfg, store, adapter, {"a/one": {}, "b/two": {}, "c/three": {}})
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert all(m in msg for m in ("a/one", "b/two", "c/three"))
    assert store.get_state(CHAT).cursors["retry_gate_until"] == 1030.0


def test_malformed_json_is_an_info_skip_without_cooldown(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config()
    _run(cfg, store, ScriptedCompletionAdapter({}, default="not json at all"), {CHAT_MODEL: {}})
    state = store.get_state(CHAT)
    assert "observer" not in state.cooldowns
    assert state.last_observer_checkpoint is None
    assert state.cursors["retry_gate_until"] == 1030.0
    assert _blackhole_warnings(caplog) == []
    infos = [r for r in caplog.records if r.levelno == logging.INFO and "skipped" in r.getMessage()]
    assert len(infos) == 1 and CHAT_MODEL in infos[0].getMessage()


def test_failed_candidate_then_skip_still_warns_once(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("bad/model", "skipper/model"))
    adapter = ScriptedCompletionAdapter({"bad/model": TRUNCATED, "skipper/model": "not json"})
    _run(cfg, store, adapter, {"bad/model": {}, "skipper/model": {}})
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1 and "bad/model" in warnings[0].getMessage()


def test_stage_exception_warning_omits_exception_text(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))

    async def boom(*args, **kwargs):
        raise RuntimeError("[SQL: INSERT ...] [parameters: ('the user's secret chat text',)]")

    d = deps(make_config(), store, RecordingAdapter(), models={CHAT_MODEL: {}}, clock=lambda: 1000.0, run_observer=boom)
    asyncio.run(run_cycle(CHAT, USER, CHAT_MODEL, make_transcript(), d))
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert "RuntimeError" in msg and "secret chat text" not in msg


def test_warning_reasons_are_single_line(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("nl/model",))
    adapter = RecordingAdapter(exc=Exception("429 Too Many Requests\nline two\r\nline three"))
    _run(cfg, store, adapter, {"nl/model": {}})
    msg = _blackhole_warnings(caplog)[0].getMessage()
    assert "\n" not in msg and "\r" not in msg


def test_successful_first_candidate_emits_no_warning(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    _run(make_config(), store, ScriptedCompletionAdapter({}, default=observer_json(["#0"])), {CHAT_MODEL: {}})
    assert _blackhole_warnings(caplog) == []
    assert store.list_entries(CHAT)[0].kind == "observation"


def test_cooled_or_unknown_candidates_emit_no_warning(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    state = store.get_state(CHAT)
    state.cooldowns.setdefault("observer", {})["cooled/model"] = 1050.0
    store.save_state(state)
    cfg = make_config(observer=("missing/model", "cooled/model", "fresh/model"))
    adapter = ScriptedCompletionAdapter({}, default=observer_json(["#0"]))
    _run(cfg, store, adapter, {"cooled/model": {}, "fresh/model": {}})
    assert [m for m, _ in adapter.attempts if _ == "blackhole_observer"] == ["fresh/model"]
    assert _blackhole_warnings(caplog) == []


@pytest.mark.parametrize("worker,task", [
    ("observer", "blackhole_observer"), ("reflector", "blackhole_reflector"), ("dropper", "blackhole_dropper"),
])
def test_every_worker_warns_with_its_own_name_and_model(tmp_path, caplog, worker, task):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    support = _seed_observations(store, 30)[0]  # enough for the reflector (12) and dropper (25) triggers
    del support
    chains = {"observer": (), "reflector": (), "dropper": ()}
    chains[worker] = ("bad/" + worker,)
    cfg = make_config(**chains)

    class OneBadWorker:
        def __init__(self):
            self.attempts = []

        async def complete(self, model_id, messages, max_tokens, t):
            self.attempts.append((model_id, t))
            if t == task:
                return TRUNCATED
            return {"blackhole_reflector": json.dumps({"reflections": [], "complete": True}),
                    "blackhole_dropper": json.dumps({"ids": []})}.get(t, json.dumps({"observations": [], "complete": True}))

    adapter = OneBadWorker()
    # Small transcript: the observer only runs when it is the worker under test.
    transcript = make_transcript(n_entries=2, chars_per_entry=16_000) if worker == "observer" else make_transcript(1, 10)
    _run(cfg, store, adapter, {"bad/" + worker: {}, CHAT_MODEL: {}}, transcript)
    assert (("bad/" + worker), task) in adapter.attempts
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert f"blackhole {worker} " in msg and "bad/" + worker in msg


def test_long_provider_errors_are_bounded_in_the_warning(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    cfg = make_config(observer=("noisy/model",))
    adapter = RecordingAdapter(exc=Exception("429 Too Many Requests " + "x" * 5000))
    _run(cfg, store, adapter, {"noisy/model": {}})
    warnings = _blackhole_warnings(caplog)
    assert len(warnings) == 1 and len(warnings[0].getMessage()) < 400
