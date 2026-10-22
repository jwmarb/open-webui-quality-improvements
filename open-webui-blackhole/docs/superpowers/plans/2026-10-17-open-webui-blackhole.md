# open-webui-blackhole Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Port pi-blackhole’s deterministic conversation compaction, observational memory, persistent session ledger, and raw-history recall into four native Open WebUI plugins backed by an installable Python package.

**Architecture:** Keep normalization, compaction, searching, ledger projections, and worker orchestration in the host-neutral `open_webui_blackhole` package. Four thin standalone plugin shims translate Open WebUI payloads into core calls; the Filter owns canonical Valves persistence, while Tool, Action, and Event read the shared configuration and ledger through guarded host adapters.

**Tech Stack:** Python 3.11+, stdlib, `httpx`, host-provided Open WebUI/SQLAlchemy APIs behind guarded lazy imports, SQLite test storage, pytest, and mypy.

**Spec:** C:\Users\diept\open-webui-blackhole\docs\superpowers\specs\2026-10-17-open-webui-blackhole-design.md

## Global Constraints

- Version target: current stable OWUI release at build time.
- Shared core ships as a small installable package (`open_webui_blackhole`), installed into the backend's Python env (`pip install`), with each plugin file a thin shim that imports it.
- `openwebui.*` imports must be lazily guarded in the core package so unit tests run without an OWUI runtime.
- Keep the core dependency-free (stdlib + httpx only; httpx is already in OWUI's env).
- Worker model calls must not block the event loop and must never break the main chat.
- Every worker stage is fire-and-forget with a 30 s retry gate, a token-budget check against the worker model's context window, and silent skip on failure.
- Compaction must be idempotent: `inlet()` detects an existing blackhole compaction block and rebuilds the view from raw history instead of compacting the compact.
- Compaction is deterministic and uses no LLM call, ever.
- Stored chat history is never rewritten; the model sees a compacted view and the user sees the full transcript.
- The Filter's Valves are canonical; Tool/Action/Event read the merged Valves JSON from `blackhole_config`.
- Empty `models.observer`, `models.reflector`, or `models.dropper` lists inherit the chat's own model.
- Cooldowns are keyed and persisted as `worker → model_id → epoch`.
- Token counting uses the `chars/4` heuristic everywhere.
- Function class names are exactly `Filter`, `Action`, `Event` (loader auto-detects in that order); the Tool class name is exactly `Tools` (loader requirement); the project adds no `Pipe`.
- Each plugin file begins with a `"""..."""` frontmatter docstring (`required_open_webui_version: 0.10.0`) and defines exactly one top-level class; the loader `exec()`s the file as a standalone module.
- Constructor convention: `def __init__(self, config: Mapping[str, object] | None = None)` — current hosts construct the class with no arguments and inject `.valves` as an attribute; older hosts pass a config dict; both must work.
- Host DB module is `open_webui.internal.db` (SQLAlchemy declarative `Base` + sync `engine`); the core package never imports `open_webui` at module top level.
- Context window resolution: `__model__["info"]["meta"]` (`max_tokens`/`context_window`) when present, else `128_000`.
- Tool name is exactly `blackhole_recall`; Python package and module names use `open_webui_blackhole` and `blackhole_*`.
- On any Filter or worker error, return the original body or skip the stage silently: never break chat.

## Review Focus

- Malformed, fenced, or prose-wrapped worker JSON must either parse one valid JSON object or skip the stage without raising — pin with `test_call_model_skips_malformed_worker_json` in Task 5.
- A chat with no assistant messages must compile deterministically without inventing assistant content — pin with `test_compile_chat_without_assistant_messages` in Task 3.
- A `values` list containing mapping/list tool-call shapes, missing text, or malformed parts must normalize defensively without serializing Python representations — pin with `test_normalize_defensively_handles_tool_call_shapes` in Task 3.
- An unknown model ID in Valves must be skipped in favor of the next configured candidate or inherited chat model — pin with `test_run_cycle_skips_unknown_model_and_uses_fallback` in Task 9.
- An old database lacking all blackhole tables must bootstrap before the first read or write, and repeated bootstrap must be harmless — pin with `test_create_all_bootstraps_old_database_idempotently` in Task 2.

---

### Task 1: Package Scaffolding and Typed Configuration

**Files:**
- Create: `open_webui_blackhole/pyproject.toml`
- Create: `open_webui_blackhole/open_webui_blackhole/__init__.py`
- Create: `open_webui_blackhole/open_webui_blackhole/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: `Mapping[str, object] | str | None` supplied by Filter Valves or `blackhole_config`.
- Produces: `CompactionConfig`, `MemoryConfig`, `ModelsConfig`, `BlackholeConfig`; `default_config() -> BlackholeConfig`; `parse_config(value: Mapping[str, object] | str | None) -> BlackholeConfig`; `config_to_dict(config: BlackholeConfig) -> dict[str, object]`; `config_to_json(config: BlackholeConfig) -> str`.

- [ ] **Step 1: Write the failing configuration tests**

```python
def test_default_config_matches_spec():
    cfg = default_config()
    assert cfg.compaction == CompactionConfig(True, 24000, 0.75, 4000, 6)
    assert cfg.memory == MemoryConfig(True, 8000, 40, 12, 25, 1500)
    assert cfg.models == ModelsConfig((), (), ())
    assert cfg.cooldown_seconds == 60
    assert cfg.debug is False

def test_parse_config_keeps_valid_siblings_and_defaults_invalid_fields():
    cfg = parse_config({
        "compaction": {"enabled": False, "keepRecentMessages": -1},
        "memory": {"observerThresholdTokens": 9000},
        "models": {"observer": ["provider/cheap", "", 7]},
        "cooldownSeconds": 10,
    })
    assert cfg.compaction.enabled is False
    assert cfg.compaction.keep_recent_messages == 6
    assert cfg.memory.observer_threshold_tokens == 9000
    assert cfg.models.observer == ("provider/cheap",)
    assert cfg.cooldown_seconds == 30
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_config.py -v`  
Expected: FAIL with `ModuleNotFoundError: open_webui_blackhole.config`.

- [ ] **Step 3: Implement the typed configuration in `open_webui_blackhole/open_webui_blackhole/config.py`**

Use frozen dataclasses, camelCase JSON keys, fresh immutable tuples for model chains, per-field fallback to the exact defaults above, ignored unknown keys, and a `30`-second lower bound for `cooldownSeconds`. Configure `pyproject.toml` with `requires-python = ">=3.11"`, `httpx` as the only runtime dependency, and pytest/mypy development settings.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_config.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole tests/test_config.py
git commit -m "feat: add package configuration"
```

### Task 2: Ledger Storage and Canonical Configuration Persistence

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/ledger.py`
- Test: `tests/test_ledger_store.py`

**Interfaces:**
- Consumes: `BlackholeConfig`, database connection/engine, chat/user IDs, and epoch timestamps.
- Produces: `LedgerEntry`, `ChatState`; `LedgerStore` protocol; `SQLiteLedgerStore(path: str)`; `create_openwebui_store() -> LedgerStore | None`; `create_all(store: LedgerStore) -> None`; `make_entry_id(text: str) -> str`; store methods `append_entry`, `list_entries`, `get_state`, `save_state`, `consume_force_compact`, `write_config`, `read_config`, and `delete_chat`.

- [ ] **Step 1: Write the failing storage tests**

```python
def test_create_all_bootstraps_old_database_idempotently(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "old.db"))
    create_all(store)
    create_all(store)
    assert store.table_names() >= {
        "blackhole_ledger_entry", "blackhole_state", "blackhole_config"
    }

def test_config_round_trips_through_canonical_row(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    store.write_config(default_config())
    assert store.read_config() == default_config()

def test_cooldowns_and_force_flag_are_persisted_per_chat(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    state = ChatState(
        chat_id="c1",
        last_observer_checkpoint=7,
        force_compact=True,
        cooldowns={"observer": {"provider/model": 1000.0}},
    )
    store.save_state(state)
    assert store.consume_force_compact("c1") is True
    assert store.consume_force_compact("c1") is False
    assert store.get_state("c1").cooldowns == state.cooldowns
```

Also assert IDs match `^[0-9a-f]{12}$`, deleting a chat removes its entries/state/cooldowns, and importing the package without Open WebUI installed does not fail.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ledger_store.py -v`  
Expected: FAIL because `open_webui_blackhole.ledger` does not exist.

- [ ] **Step 3: Implement ledger storage in `open_webui_blackhole/open_webui_blackhole/ledger.py`**

Create stdlib SQLite tables matching the spec exactly. Implement `create_openwebui_store()` with guarded imports inside the function for `open_webui.internal.db` (SQLAlchemy declarative `Base` and sync `engine`), registering the three `blackhole_*` tables on `Base.metadata` and calling `Base.metadata.create_all(bind=engine)` when available; return `None` rather than raising when the host API is absent or incompatible.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_ledger_store.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/ledger.py tests/test_ledger_store.py
git commit -m "feat: add persistent ledger storage"
```

### Task 3: Deterministic Compaction Core

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/compile/__init__.py`
- Create: `open_webui_blackhole/open_webui_blackhole/compile/normalize.py`
- Create: `open_webui_blackhole/open_webui_blackhole/compile/sections.py`
- Create: `open_webui_blackhole/open_webui_blackhole/compile/brief.py`
- Create: `open_webui_blackhole/open_webui_blackhole/compile/pipeline.py`
- Test: `tests/compile/test_pipeline.py`

**Interfaces:**
- Consumes: `Sequence[Mapping[str, object]]`, `CompactionConfig`, context-window size, and `force: bool`.
- Produces: `NormalizedBlock`, `SectionData`, `CompiledView`; `normalize_messages(values, source_indices=None) -> tuple[NormalizedBlock, ...]`; `estimate_tokens(value: str | Sequence[Mapping[str, object]]) -> int`; `effective_threshold(config: CompactionConfig, context_window: int) -> int`; `compile_values(values, config, context_window=128_000, force=False) -> CompiledView`; `is_compaction_message(message) -> bool`.

- [ ] **Step 1: Write the failing compaction tests**

```python
def test_effective_threshold_uses_spec_math():
    cfg = replace(default_config().compaction, compact_after_tokens=None)
    assert effective_threshold(cfg, 128_000) == 92_000
    assert estimate_tokens("x" * 17) == 5

def test_compile_preserves_six_recent_messages_and_exact_sections():
    result = compile_values(FIXTURE_VALUES, default_config().compaction, force=True)
    assert result.compacted is True
    assert result.values[0]["role"] == "system"
    assert list(section_headers(result.values[0]["content"])) == [
        "GOAL", "FILES", "DECISIONS", "PREFERENCES", "BRIEF TRANSCRIPT"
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
        "assistant", "tool_call", "tool_result", "system"
    ]
    assert all("{" not in block.text for block in blocks if block.kind == "assistant")

def test_recompaction_uses_raw_values_instead_of_compacting_marker():
    first = compile_values(FIXTURE_VALUES, default_config().compaction, force=True)
    second = compile_values(first.values, default_config().compaction, force=True)
    assert second.block.count("OPEN_WEBUI_BLACKHOLE_COMPACTION_V1") == 1
    assert second.block == first.block
```

Add fixtures pinning regex behavior from `src/extract/goals.ts`, `files.ts`, `preferences.ts`, and `commits.ts`, including scope changes, quoted paths with line suffixes, CJK preferences, successful `git commit`, and “nothing to commit”.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/compile/test_pipeline.py -v`  
Expected: FAIL because the compile package does not exist.

- [ ] **Step 3: Implement the compaction pipeline**

Port `normalize`, `buildSections`, `extractGoals`, `extractFiles`, `extractPreferences`, `extractCommits`, `buildBriefSections`, `capBrief`, and formatting behavior from the verified upstream files. Use the stable marker `OPEN_WEBUI_BLACKHOLE_COMPACTION_V1`; calculate `ceil(chars / 4)`; threshold precedence is positive `compactAfterTokens`, otherwise `max(1, floor(context_window * compactAfterRatio) - compactReserveTokens)`; never mutate input values.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/compile/test_pipeline.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/compile tests/compile
git commit -m "feat: port deterministic compaction"
```

### Task 4: Raw-History Recall Search

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/search.py`
- Test: `tests/test_search.py`

**Interfaces:**
- Consumes: raw message mappings, ledger entries, and `SearchRequest(query: str, page: int = 1, scope: Literal["lineage", "all"] = "lineage", mode: Literal["hybrid", "file", "touched"] = "hybrid")`.
- Produces: `SearchEntry`, `SearchHit`, `SearchPage`; `index_entries(messages, chat_id) -> tuple[SearchEntry, ...]`; `search_entries(entries, messages, request, char_budget=48_000) -> SearchPage`; `resolve_drill_down(entries, query, char_budget) -> SearchPage`; `resolve_ledger_id(ledger_entries, memory_id, char_budget) -> SearchPage`; `render_search_page(page) -> str`.

- [ ] **Step 1: Write the failing search tests**

```python
def test_bm25_plus_constants_and_ranking():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("login auth"))
    assert page.results[0].index == 3
    assert page.results[0].match_count == 2

def test_invalid_regex_falls_back_to_literal():
    page = search_entries(ENTRIES, MESSAGES, SearchRequest("[broken"))
    assert [hit.index for hit in page.results] == [4]

def test_drill_down_and_touched_mode():
    assert "src/auth.py" in resolve_drill_down(ENTRIES, "#3:path", 48_000).results[0].summary
    touched = search_entries(ENTRIES, MESSAGES, SearchRequest("", mode="touched"))
    assert touched.results[0].files == ("src/auth.py",)

def test_ledger_hex_id_returns_source_evidence():
    page = resolve_ledger_id(LEDGER, "012345abcdef", 48_000)
    assert page.results[0].memory_id == "012345abcdef"
    assert page.results[0].source_entries == ("#2", "#3")

def test_search_page_respects_character_budget():
    rendered = render_search_page(search_entries(
        ENTRIES, MESSAGES, SearchRequest("auth"), char_budget=300
    ))
    assert len(rendered) <= 300
    assert "truncated" in rendered.lower()
```

Also pin page size `5`, search cap `50`, relative floor `0.2` for multi-term queries, BM25 constants `k1=1.2`, `b=0.75`, `delta=0.5`, `#N:text`, dotted filenames as literals, exclusion of prior recall results, and out-of-range page messages.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_search.py -v`  
Expected: FAIL because `open_webui_blackhole.search` does not exist.

- [ ] **Step 3: Implement recall indexing and search**

Port `queryTerms`, safe regex compilation, BM25+, snippets, file indicators, touched aggregation, drill-down, memory-ID lookup, and character capping from `src/core/search-entries.ts` and `src/tools/recall.ts`. Preserve global zero-based `#N` indices and return the agreed JSON envelope from `render_search_page`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_search.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/search.py tests/test_search.py
git commit -m "feat: add raw-history recall search"
```

### Task 5: Worker Model-Call Helper

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/om/__init__.py`
- Create: `open_webui_blackhole/open_webui_blackhole/om/model_call.py`
- Test: `tests/om/test_model_call.py`

**Interfaces:**
- Consumes: `ModelCallRequest(model_id: str, messages: tuple[dict[str, object], ...], max_tokens: int, context_window: int)`, optional in-process and HTTP adapters, and `LedgerStore`.
- Produces: `ModelCallResult`; `parse_json_lenient(text: str) -> object | None`; `prompt_fits_budget(request) -> bool`; `async call_model(request, adapters) -> ModelCallResult | None`; `mark_cooldown(store, chat_id, worker, model_id, until_epoch) -> None`.

- [ ] **Step 1: Write the failing model-call tests**

```python
async def test_pipeline_precedes_internal_http():
    result = await call_model(REQUEST, adapters=ADAPTERS_WITH_BOTH)
    assert result.data == {"observations": []}
    assert PIPELINE_CALLS == ["provider/model"]
    assert HTTP_CALLS == []

async def test_prompt_budget_rejects_before_io():
    request = replace(REQUEST, messages=({"role": "user", "content": "x" * 8000},),
                      context_window=1000)
    assert await call_model(request, adapters=ADAPTERS_WITH_BOTH) is None
    assert PIPELINE_CALLS == HTTP_CALLS == []

def test_lenient_json_accepts_fences_and_prefix():
    assert parse_json_lenient('Result:\n```json\n{"ids":["abc"]}\n```') == {"ids": ["abc"]}

async def test_call_model_skips_malformed_worker_json():
    result = await call_model(REQUEST, adapters=adapters_returning("not { json"))
    assert result is None
```

Also assert HTTP uses `INTERNAL_BASE_URL`, `__OPENAI_API_KEY__`, `stream=False`, bounded positive `max_tokens`, ordinary failures return `None`, and `asyncio.CancelledError` propagates.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/om/test_model_call.py -v`  
Expected: FAIL because `om.model_call` does not exist.

- [ ] **Step 3: Implement model calls**

Try guarded `openwebui.pipelines.pipelines` model-to-pipe lookup first, then an async `httpx.AsyncClient` request to the internal OpenAI-compatible endpoint. Parse only the first balanced JSON object/array outside optional prose or fences; do not cool a model for prompt-size rejection; let the runtime cool candidates after provider/API failure.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/om/test_model_call.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/om tests/om/test_model_call.py
git commit -m "feat: add worker model calls"
```

### Task 6: Observer Agent

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/om/agents/__init__.py`
- Create: `open_webui_blackhole/open_webui_blackhole/om/agents/observer.py`
- Test: `tests/om/test_observer.py`

**Interfaces:**
- Consumes: transcript chunk, source IDs/timestamps, prior observations/reflections, maximum `40`, and `call_model`.
- Produces: `ObservationDraft`; `build_observer_request(...) -> ModelCallRequest`; `parse_observer_response(value, allowed_source_ids, max_observations=40) -> tuple[ObservationDraft, ...] | None`; `async run_observer(...) -> tuple[ObservationDraft, ...] | None`.

- [ ] **Step 1: Write the failing observer tests**

Snapshot the complete observer prompt ported from `src/om/agents/observer/prompts.ts`, then assert:

```python
def test_observer_parses_and_filters_source_ids():
    result = parse_observer_response({
        "observations": [{
            "content": "completed: implemented auth.",
            "relevance": "critical",
            "sourceEntryIds": ["m2", "invented", "m2"],
        }],
        "complete": True,
    }, ("m1", "m2"))
    assert result[0].source_entry_ids == ("m2",)
    assert result[0].relevance == "critical"

def test_observer_rejects_unanchored_or_multiline_records():
    assert parse_observer_response(BAD_RESPONSE, ("m1",)) is None
```

Pin `low|medium|high|critical`, single-line content, empty complete response as `()`, deterministic 12-hex IDs from content, source-derived latest timestamp, and truncation to the first `40` valid observations.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/om/test_observer.py -v`  
Expected: FAIL because `om.agents.observer` does not exist.

- [ ] **Step 3: Implement the observer**

Port the upstream prompt and normalization rules, replacing `record_observations` tool instructions only with the equivalent JSON contract `{"observations":[...],"complete":true}`. Deduplicate by content-derived ID and never accept an observation without at least one allowed source ID.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/om/test_observer.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/om/agents tests/om/test_observer.py
git commit -m "feat: port observer agent"
```

### Task 7: Reflector Agent

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/om/agents/reflector.py`
- Test: `tests/om/test_reflector.py`

**Interfaces:**
- Consumes: active observations/reflections and `call_model`.
- Produces: `ReflectionDraft`; `build_reflector_request(...) -> ModelCallRequest`; `parse_reflector_response(value, allowed_observation_ids) -> tuple[ReflectionDraft, ...] | None`; `async run_reflector(...) -> tuple[ReflectionDraft, ...] | None`.

- [ ] **Step 1: Write the failing reflector tests**

Snapshot `REFLECTOR_SYSTEM` from `src/om/agents/reflector/prompts.ts` with only the JSON-contract adaptation, then assert valid support IDs are required, unknown support IDs reject that proposal, duplicates use first-valid-record-wins, content is single-line, and an empty response returns `()`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/om/test_reflector.py -v`  
Expected: FAIL because `om.agents.reflector` does not exist.

- [ ] **Step 3: Implement the reflector**

Use JSON contract `{"reflections":[{"content":str,"supportingObservationIds":[str]}],"complete":bool}`. Preserve input observation order when normalizing support IDs, derive each reflection’s 12-hex ID from content, and reject rather than partially accepting a proposal containing an unknown support ID.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/om/test_reflector.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/om/agents/reflector.py tests/om/test_reflector.py
git commit -m "feat: port reflector agent"
```

### Task 8: Dropper Agent

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/om/agents/dropper.py`
- Test: `tests/om/test_dropper.py`

**Interfaces:**
- Consumes: active observations/reflections, pool token budget, and `call_model`.
- Produces: `build_dropper_request(...) -> ModelCallRequest`; `normalize_drop_ids(ids, observations) -> tuple[str, ...]`; `select_drop_candidates(ids, observations, reflections, max_drops) -> tuple[str, ...]`; `async run_dropper(...) -> tuple[str, ...] | None`.

- [ ] **Step 1: Write the failing dropper tests**

Snapshot `DROPPER_SYSTEM` from `src/om/agents/dropper/prompts.ts`. Assert unknown and duplicate IDs are filtered; critical/load-bearing observations rank behind low/covered duplicates; the maximum drop count is a hard cap rather than a target; empty/no-safe-drop output returns `()`; and selected IDs never exceed the caller-provided observation set.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/om/test_dropper.py -v`  
Expected: FAIL because `om.agents.dropper` does not exist.

- [ ] **Step 3: Implement the dropper**

Use JSON contract `{"ids":[str,...]}` and port normalization, reflection-coverage ranking, relevance resistance, recency preference, and global cap behavior from `src/om/agents/dropper/agent.ts` and its selection helpers. Default action remains keep.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/om/test_dropper.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/om/agents/dropper.py tests/om/test_dropper.py
git commit -m "feat: port dropper agent"
```

### Task 9: Observational-Memory Runtime

**Files:**
- Create: `open_webui_blackhole/open_webui_blackhole/om/runtime.py`
- Test: `tests/om/test_runtime.py`

**Interfaces:**
- Consumes: `BlackholeConfig`, `LedgerStore`, worker callables, model registry, chat model ID, raw transcript slice, and clock.
- Produces: `RuntimeDependencies`; `resolve_model_candidates(worker, config, chat_model_id) -> tuple[str, ...]`; `is_cooldown_active(state, worker, model_id, now_epoch) -> bool`; `should_observe(state, transcript_tokens, config) -> bool`; `async run_cycle(chat_id, user_id, chat_model_id, transcript, dependencies) -> None`.

- [ ] **Step 1: Write the failing runtime tests**

```python
def test_empty_worker_chain_inherits_chat_model():
    assert resolve_model_candidates("observer", default_config(), "provider/chat") == (
        "provider/chat",
    )

async def test_run_cycle_skips_unknown_model_and_uses_fallback():
    cfg = replace_models(default_config(), observer=("missing/model", "known/cheap"))
    await run_cycle("c1", "u1", "provider/chat", TRANSCRIPT, deps(cfg, registry={"known/cheap"}))
    assert MODEL_ATTEMPTS == ["known/cheap"]
    assert STORE.list_entries("c1")[0].kind == "observation"

async def test_failed_candidate_gets_worker_scoped_cooldown():
    await run_cycle("c1", "u1", "provider/chat", TRANSCRIPT, FAILING_DEPS)
    state = STORE.get_state("c1")
    assert state.cooldowns["observer"]["provider/chat"] == 1060.0
    assert "reflector" not in state.cooldowns

async def test_runtime_never_propagates_worker_failure():
    await run_cycle("c1", "u1", "provider/chat", TRANSCRIPT, deps_raising(RuntimeError("boom")))
```

Also pin observer threshold `8000`, maximum `40` observations, reflector trigger `12`, dropper trigger `25`, 30-second retry gate, per-chat in-flight suppression, fallback order, successful-checkpoint-only advancement, and malformed worker output as a skipped stage.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/om/test_runtime.py -v`  
Expected: FAIL because `om.runtime` does not exist.

- [ ] **Step 3: Implement the runtime**

Port the relevant scheduling, fallback, cooldown, and budget behavior from `src/om/runtime.ts`, `consolidation.ts`, `cooldown.ts`, and `model-budget.ts`. Run Observer, then Reflector only at `12` active observations, then Dropper only at `25`; persist each successful stage before advancing its checkpoint; catch every non-cancellation stage failure; use a process-local per-chat task guard plus persisted cooldowns.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/om/test_runtime.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/om/runtime.py tests/om/test_runtime.py
git commit -m "feat: add observational memory runtime"
```

### Task 10: Ledger Folding, Projections, Preamble, and Export

**Files:**
- Modify: `open_webui_blackhole/open_webui_blackhole/ledger.py`
- Test: `tests/test_ledger_projection.py`

**Interfaces:**
- Consumes: `Sequence[LedgerEntry]` and a token budget.
- Produces: `LedgerProjection`; `fold_entries(entries) -> FoldedLedger`; `project_ledger(entries, view: Literal["visible", "full", "compaction"]) -> LedgerProjection`; `render_preamble(projection, token_budget) -> str`; `render_export(chat_id, projection) -> str`.

- [ ] **Step 1: Write the failing projection tests**

```python
def test_fold_is_first_valid_record_wins_and_applies_tombstones():
    folded = fold_entries(DUPLICATE_AND_TOMBSTONE_FIXTURE)
    assert folded.observations_by_id["aaaaaaaaaaaa"].text == "first"
    assert [o.id for o in folded.active_observations] == ["bbbbbbbbbbbb"]

def test_preamble_is_bounded_and_uses_exact_section_format():
    text = render_preamble(PROJECTION, 100)
    assert text.startswith("## Reflections")
    assert "\n\n## Observations\n" in text
    assert len(text) <= 400

def test_export_is_import_ready_markdown():
    text = render_export("chat-1", PROJECTION)
    assert text.startswith("# Blackhole Memory Export")
    assert "## Reflections" in text
    assert "## Observations" in text
```

Pin unknown/invalid records as ignored, `visible/full/compaction` slicing, relevance-tier plus recency observation selection, newest-first reflection selection, and exact footer text from `src/om/ledger/render-summary.ts` with `recall` renamed `blackhole_recall`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ledger_projection.py -v`  
Expected: FAIL because the projection functions are absent.

- [ ] **Step 3: Implement folding and rendering**

Port first-valid-record-wins, persistent tombstones, projection selection, and whole-record budget enforcement from `fold.ts`, `projection.ts`, and `render-summary.ts`. Preserve chronological order after selection and never truncate a record in the middle.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_ledger_projection.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add open_webui_blackhole/open_webui_blackhole/ledger.py tests/test_ledger_projection.py
git commit -m "feat: add ledger projections and rendering"
```

### Task 11: Filter Plugin Shim

**Files:**
- Create: `plugins/blackhole_filter.py`
- Test: `tests/plugins/test_filter.py`

**Interfaces:**
- Consumes: `parse_config`, `compile_values`, `render_preamble`, `run_cycle`, `LedgerStore`, and Open WebUI Filter payloads.
- Produces: `class Filter` with nested `Filter.Valves` (Pydantic `BaseModel`); `Filter.__init__(self, config: Mapping[str, object] | None = None)`; `async Filter.inlet(self, body: dict[str, object], __user__: Mapping[str, object] | None = None, __metadata__: Mapping[str, object] | None = None, __model__: Mapping[str, object] | None = None, **kwargs) -> dict[str, object]`; `async Filter.outlet(self, body: dict[str, object], __user__=None, __metadata__=None, __model__=None, **kwargs) -> dict[str, object]`.

**Verified host contracts (OWUI main, verified against source):**
- The loader execs the file and requires a top-level `Filter` class; it constructs it with no arguments and then sets the `.valves` attribute (so `__init__` must be callable with zero arguments and also accept an optional `config` dict).
- `inlet(body)` receives `form_data`; the conversation lives in `body["messages"]` (a list of `{id, role, content|output, meta, ...}` dicts). `chat_id` and `session_id` arrive via `__metadata__`; `__model__` is the model dict.
- `outlet(body)` receives `{model, messages, filter_ids, chat_id, session_id, id}` where `id` is the new assistant message ID.
- Reserved kwargs are injected by signature matching; unknown reserved names must be absorbed by `**kwargs`.
- The built-in LLM context compaction (`chat.context_compaction.enable`, default off) runs before this Filter and injects a `[CONVERSATION SUMMARY]` system message with `contextSummary` checkpoints; the compile treats those as ordinary history, and the README instructs users to switch it off when using blackhole.

- [ ] **Step 1: Write the failing Filter tests**

Assert `self.toggle is True`; exact nested Valves defaults; canonical config write; extraction of `body["messages"]` plus `chat_id`/`session_id` from `__metadata__`; threshold and one-shot force compaction; preamble insertion before the first user message; unchanged recent tail; the raw `body["messages"]` is not mutated in place (the model view is a new list); context-window lookup prefers `__model__["info"]["meta"]` and falls back to `128_000`; outlet schedules exactly one `asyncio.create_task(run_cycle(...))` only after an assistant response and `8000` tokens of growth; and every injected failure returns the original body object unchanged.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/plugins/test_filter.py -v`  
Expected: FAIL because `plugins.blackhole_filter` does not exist.

- [ ] **Step 3: Implement `Filter` in `plugins/blackhole_filter.py`**

Use guarded Pydantic/Open WebUI imports with a test fallback BaseModel, `self.toggle = True`, and frontmatter `required_open_webui_version: 0.10.0`. Keep the shim limited to payload extraction, Valves persistence (write canonical `blackhole_config` at `__init__` when a store is available and again at the start of every `inlet()`), core calls, fire-and-forget scheduling, and one outer `try/except` returning the untouched body.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/plugins/test_filter.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugins/blackhole_filter.py tests/plugins/test_filter.py
git commit -m "feat: add Open WebUI filter"
```

### Task 12: Recall Tool Plugin Shim

**Files:**
- Create: `plugins/blackhole_recall.py`
- Test: `tests/plugins/test_recall_tool.py`

**Interfaces:**
- Consumes: Open WebUI chat/message repositories, access checks, `index_entries`, `search_entries`, drill-down, and ledger lookup.
- Produces: `class Tools` (the loader requires exactly this class name) with `__init__(self, config: Mapping[str, object] | None = None)`; `async Tools.blackhole_recall(self, query: str, page: int = 1, scope: str = "lineage", mode: str = "hybrid", __chat_id__: str | None = None, __user__: Mapping[str, object] | None = None, __metadata__: Mapping[str, object] | None = None, **kwargs) -> str`.

**Verified host contract (OWUI main):**
- The tool file is exec'd and must define a top-level `Tools` class; its public instance methods become the tools (name = method name, description = docstring, parameters from type annotations). There is no `manifest`/`_run` in the current contract.
- Reserved kwargs are injected by signature matching: `__chat_id__`, `__user__`, `__metadata__` (carries `chat_id`, `session_id`, `user_message_id`, `model_id`), plus `__request__`, `__id__`, etc.
- The method returns a `str` (JSON envelope from Task 4's `render_search_page`).

- [ ] **Step 1: Write the failing Tool tests**

Assert required `query`; defaults `page=1`, `scope="lineage"`, `mode="hybrid"`; current-chat resolution order `__chat_id__` → `__metadata__["chat_id"]` → `__metadata__["user_message_id"]` → chat lookup; lineage uses current chat only; all walks `parent_chat_id` ancestors with cycle detection; each chat is filtered through owner/admin access; raw DB messages are used; no sibling/cross-tree chat appears; and search, touched, drill-down, and ledger-ID results are JSON strings.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/plugins/test_recall_tool.py -v`  
Expected: FAIL because `plugins.blackhole_recall` does not exist.

- [ ] **Step 3: Implement `Tools` in `plugins/blackhole_recall.py`**

Use the description ported from `src/tools/recall.ts` as the method docstring, replacing `recall` with `blackhole_recall`. Configuration comes from the canonical `blackhole_config` store (Filter Valves are canonical), not from the tool's own Valves. Keep authorization and ancestor traversal in the guarded adapter; reject invalid page/scope/mode as JSON errors; never search outside the authorized ancestor chain.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/plugins/test_recall_tool.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugins/blackhole_recall.py tests/plugins/test_recall_tool.py
git commit -m "feat: add blackhole recall tool"
```

### Task 13: Action and Event Plugin Shims

**Files:**
- Create: `plugins/blackhole_action.py`
- Create: `plugins/blackhole_event.py`
- Test: `tests/plugins/test_action_event.py`

**Interfaces:**
- Consumes: canonical config, `LedgerStore`, projections/export, current message/chat context, and Open WebUI event payloads.
- Produces: `class Action` with class attribute `actions: list[dict[str, str]]` (exactly four sub-actions) and `async Action.action(self, body: Mapping[str, object], __id__: str | None = None, __user__: Mapping[str, object] | None = None, __model__: Mapping[str, object] | None = None, **kwargs) -> dict[str, object]`; `class Event` with `async Event.event(self, event: Mapping[str, object], __event_name__: str | None = None, __request__: object = None, **kwargs) -> None`.

**Verified host contracts (OWUI main):**
- Action buttons are declared in the class attribute `actions = [{"id": ..., "name": ...}]`; the UI invokes `action(body, __id__=button_id, __user__=..., __model__=...)`. There is no `render` method in the current contract.
- `body` contains `chat_id`, `session_id`, `model`, and `id` (target message ID).
- Events arrive as `event(payload, __event_name__=...)` where payload is `{"event": <name>, "subject": {"id": ..., "type": ...}, "actor": ..., ...}`; names used: `system.startup.completed`, `chat.deleted`, `chat.deleted_all`. The chat ID for `chat.deleted` comes from `event["subject"]["id"]`.
- Both files define exactly one top-level class (`Action` / `Event`) and start with the frontmatter docstring.

- [ ] **Step 1: Write the failing Action/Event tests**

```python
def test_action_declares_exact_four_subactions():
    assert [a["name"] for a in Action().actions] == [
        "Compact now", "Memory view", "Export", "Settings",
    ]

async def test_action_operations_are_idempotent():
    assert "next request" in (await ACTION.action(COMPACT_BODY, __id__="compact"))["message"]
    assert "already" in (await ACTION.action(COMPACT_BODY, __id__="compact"))["message"]
    assert "disabled" in (await DISABLED_ACTION.action(COMPACT_BODY, __id__="compact"))["message"]

async def test_event_bootstraps_and_deletes_chat_state():
    await EVENT.event({"event": "system.startup.completed", "subject": {}})
    await EVENT.event({"event": "chat.deleted", "subject": {"id": "c1", "type": "chat"}})
    assert STORE.list_entries("c1") == ()
    assert STORE.get_state("c1") == ChatState.empty("c1")
```

Also assert memory uses the visible projection, export is import-ready markdown, settings displays canonical config, unknown `__id__` is an informative no-op, malformed/unrelated events do not raise, and importing Event without host Event support still attempts guarded table bootstrap.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/plugins/test_action_event.py -v`  
Expected: FAIL because the Action/Event shims do not exist.

- [ ] **Step 3: Implement `Action` and `Event`**

Action `__id__` values are exactly `compact`, `memory`, `export`, `settings`; compact sets `force_compact=True` without rewriting history. `Event` dispatches only `system.startup.completed` (table bootstrap) and `chat.deleted`/`chat.deleted_all` (ledger cleanup); both shims authorize chat operations and catch host/runtime errors so no user request or server lifecycle event fails because of Blackhole.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/plugins/test_action_event.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugins/blackhole_action.py plugins/blackhole_event.py tests/plugins/test_action_event.py
git commit -m "feat: add blackhole actions and events"
```

### Task 14: Documentation, Packaging, and End-to-End Verification

**Files:**
- Create: `README.md`
- Create: `INSTALL.md`
- Create: `config.example.json`
- Create: `tests/test_imports.py`
- Create: `tests/plugins/test_integration.py`

**Interfaces:**
- Consumes: all interfaces from Tasks 1–13.
- Produces: documented installation/import procedure, exact example configuration, import-clean core package, and a verified Filter → ledger → recall → cleanup lifecycle.

- [ ] **Step 1: Write the failing import and integration tests**

```python
def test_core_imports_without_openwebui(monkeypatch):
    monkeypatch.setitem(sys.modules, "openwebui", None)
    import open_webui_blackhole
    assert open_webui_blackhole.__version__

async def test_complete_plugin_lifecycle():
    compacted = await FILTER.inlet(LONG_CHAT_BODY, __user__=USER, __metadata__=CHAT_META)
    assert compacted["messages"][0]["role"] == "system"
    await FILTER.outlet(ASSISTANT_RESPONSE_BODY, __user__=USER, __metadata__=CHAT_META)
    await drain_created_tasks()
    assert STORE.list_entries("chat-1")
    recalled = await TOOL.blackhole_recall("auth", __chat_id__="chat-1", __user__=USER, __metadata__=CHAT_META)
    assert '"total":' in recalled
    await EVENT.event({"event": "chat.deleted", "subject": {"id": "chat-1", "type": "chat"}})
    assert STORE.list_entries("chat-1") == ()
```

Also assert all four shims import with mocked current-stable Open WebUI modules and `config.example.json` round-trips to `default_config()`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_imports.py tests/plugins/test_integration.py -v`  
Expected: FAIL until package exports, documentation artifacts, and all integration seams exist.

- [ ] **Step 3: Write documentation and the exact example configuration**

`README.md` explains deterministic compaction versus built-in cross-conversation Memory, billed worker calls, security implications, four-plugin architecture, and the pi→OWUI mapping table. `INSTALL.md` documents backend-container `pip install ./open_webui_blackhole`, importing the four standalone files, configuring only Filter Valves, Open WebUI `0.10.0+`, restart persistence, and Event fallback. `config.example.json` reproduces the specification’s JSON exactly.

- [ ] **Step 4: Run full automated verification**

Run:

```bash
python -m pytest tests/ -v
python -m pip check
python -m mypy open_webui_blackhole/open_webui_blackhole
```

Expected: all tests pass without Open WebUI installed for core tests, pip reports no broken requirements, and mypy reports no errors.

- [ ] **Step 5: Perform current-stable Open WebUI verification**

Install the package in the Docker backend, import all four plugins, and run a conversation exceeding 30 turns. Verify compaction occurs only after threshold, the database retains raw history, ledger rows accumulate, the preamble stays within `1500 * 4` characters, recall ranks raw history, all four Action operations work, malformed worker output leaves chat unaffected, and chat deletion clears entries/state/cooldowns.

- [ ] **Step 6: Commit**

```bash
git add README.md INSTALL.md config.example.json tests
git commit -m "docs: add installation and integration verification"
```

## New Files
- `docs/superpowers/plans/2026-10-17-open-webui-blackhole.md` — this implementation plan.
- `open_webui_blackhole/pyproject.toml` — package metadata and tooling configuration.
- `open_webui_blackhole/open_webui_blackhole/config.py` — typed canonical configuration.
- `open_webui_blackhole/open_webui_blackhole/ledger.py` — persistence, folding, projections, cooldowns, and exports.
- `open_webui_blackhole/open_webui_blackhole/compile/{__init__,normalize,sections,brief,pipeline}.py` — deterministic compaction.
- `open_webui_blackhole/open_webui_blackhole/search.py` — raw-history recall.
- `open_webui_blackhole/open_webui_blackhole/om/{__init__,model_call,runtime}.py` — worker calls and scheduling.
- `open_webui_blackhole/open_webui_blackhole/om/agents/{__init__,observer,reflector,dropper}.py` — OM prompts and response parsing.
- `plugins/blackhole_{filter,recall,action,event}.py` — standalone Open WebUI shims.
- Test modules named in Tasks 1–14.
- `README.md`, `INSTALL.md`, and `config.example.json`.

## Verification
- **Spec coverage:** Tasks 1–14 cover G1–G8, all four plugin types, Valves, compaction, raw recall, ledger persistence/projections, model calls, workers, lifecycle cleanup, packaging, and the automated/manual acceptance criteria.
- **Step scan:** Every task begins with named failing tests, supplies exact interfaces and pinned values, identifies a single implementation action, gives a passing command, and ends with a commit.
- **Type consistency:** Configuration originates in Task 1; Task 2 provides the store consumed by Tasks 5 and 9–14; Tasks 3–4 provide Filter/Tool operations; Tasks 6–8 provide worker contracts consumed by Task 9.
- **Review Focus:** Each of the five high-risk cases has a named assertion in its owning task.
- **Proportion:** Complex algorithms and prompts are referenced to verified upstream functions/files rather than reproduced as implementation bodies.

Plan path: `C:\Users\diept\open-webui-blackhole\docs\superpowers\plans\2026-10-17-open-webui-blackhole.md`  
Task count: 14

## Risks
- Open WebUI’s internal pipeline, database, Action, and Event APIs may drift even within current stable releases; all host references must remain isolated behind guarded adapters.
- SQLAlchemy is host-provided rather than a declared core dependency; testing both stdlib SQLite and the installed Open WebUI adapter is necessary to catch schema drift.
- Filter outlets can race and schedule duplicate memory cycles; Task 9’s per-chat in-flight guard and transactional checkpoint update must ship together.
- Recall ancestor traversal is authorization-sensitive and must never include sibling branches or inaccessible ancestors.
- Injected system-message visibility varies by Open WebUI renderer; manual verification must use the specified meta-flagged assistant fallback only if a bare system message is visibly rendered.
</result>