# open_webui_blackhole — Core package of the Blackhole extension: deterministic compaction pipeline plus the observational-memory worker, host-neutral and stdlib-only at module level.

## OVERVIEW
Inner Python package (22 .py files, v0.1.1 — `__init__.py:31`) of the Blackhole extension. Implements the compaction core (`compile/`), the session-aware observational-memory pipeline (`om/`: observer → reflector → dropper), the persistent ledger (`ledger.py`), the host bridge (`host.py`), typed config (`config.py`), the recall engine (`search.py`), and self-contained HTML panels (`render_html.py`). Module-level imports are stdlib-only (the `httpx` dependency in pyproject is never imported). Tests live in `open-webui-blackhole/tests/`, not here.

## WHERE TO LOOK
| Task | Path |
| --- | --- |
| Package exports / version | __init__.py:1-31 |
| Compaction entry (`compile_values`), token estimate, thresholds | compile/pipeline.py:128, :74, :88 |
| Section extraction, dedup, noise filtering | compile/sections.py:55 |
| Summary / brief building and formatting | compile/brief.py:294, :523 |
| Message normalization (`normalize_messages`, `text_of`) | compile/normalize.py:365, :132 |
| Model calls / host chat adapter | om/model_call.py:356 (`call_model`), :562 adapter, :699 `create_openwebui_adapter` |
| Worker entry points | om/agents/observer.py:619, reflector.py:381, dropper.py:398 |
| Ledger store protocol + SQLite impl + OWUI store | ledger.py:101, :219, :852 |
| Memory cycle orchestrator (`run_cycle`, never raises) | om/runtime.py:634; agent wiring via `RuntimeDependencies` :141 |
| Projection / preamble injected per request | om/projection.py:194, :282 |
| Host transcript / replay / live chat ids | host.py:77, :97, :258 |
| Config parse / serialize (camelCase ↔ snake_case) | config.py:191, :215, :244 |
| Recall search engine | search.py:810 (`search_entries`), :958 drill-down, :1181 memory-id |
| HTML panels (memory, export, settings) | render_html.py:87, :130, :173 |

## CONVENTIONS
- Absolute imports (`from open_webui_blackhole.compile import …`), except the two `from .config import` lines (`__init__.py:8`, `ledger.py:32`); no `sys.path` hacks.
- `open_webui` / `sqlalchemy` / `starlette` are imported lazily inside functions with `# type: ignore[import-not-found]` — load-bearing so unit tests run without an OWUI runtime.
- Value types are frozen dataclasses. State/IO types are mutable (`LedgerEntry`, `ChatState`, `BriefLine`, `RuntimeDependencies`). `LedgerStore` and `ChatAdapter` are `runtime_checkable` protocols. Message shapes use `Mapping[str, object]`; `Any` is reserved for host interop.
- Each `om/agents/` worker is a flat module with no base class or registry: a `<WORKER>_SYSTEM` prompt constant, `build_<w>_request`, `parse_<w>_response` (returns `None` on rejection), and `async run_<w>`. Workers answer in JSON-in-prose, not tool calls. To add one, add it to `om/agents/__init__.__all__` and wire it in `om/runtime.py:44-52` and `RuntimeDependencies`.
- Modules open with a docstring that lists the public API and define `__all__`; large modules are split by `# ── Section ──` banners.
- Config is a camelCase mapping (`compactAfterTokens` …) parsed by `parse_config` into snake_case fields with per-field fallbacks; unknown keys are ignored.
- Pure functions do not mutate inputs; ledger mutations use copies (`tombstoned`) and a re-read/write pattern.
- Constants carry upstream-port provenance comments (e.g. `MESSAGE_REPLAY_KEYS` mirrors OWUI's, host.py:37-44).

## COMMANDS
Build config is one level up, in `../pyproject.toml`: distribution `open-webui-blackhole` 0.1.0, Python >=3.11, pytest `-q`, mypy `strict` with `warn_unused_ignores`, and no ruff. Type-check this package with `cd open-webui-blackhole/open_webui_blackhole && python -m mypy open_webui_blackhole`; the full suite runs through the blackhole `./run_tests.sh`.

## ANTI-PATTERNS
- Never import `open_webui` at module top level — it is a host dependency and must stay lazy.
- Chunk host-DB queries by 500 (`_ORPHAN_CHUNK_SIZE`, ledger.py:54; `_LIVE_CHAT_ID_CHUNK_SIZE`, host.py:44) — never build a large `IN(…)` chat-id list.
- `BACKGROUND_TASKS` is intentionally a strong-reference `set`: Open WebUI re-execs the plugin file into a fresh module on every change (host.py:34).
- `None` from `load_host_replay` / `load_live_chat_ids` means "unknown", not "everything is gone" — do not treat it as empty.
- Do not drop the `# type: ignore[import-not-found]` guards on host imports — host-less test runs break without them.
- Private names that are used across modules are de facto public API, so do not rename them without checking callers: `om.runtime._update_state` (imported by the parent's `action.py:20`) and `compile.normalize._assistant_tool_call_ids` (imported by `search.py:50`).
- Version skew: `__version__ = "0.1.1"` (`__init__.py:31`) but pyproject says 0.1.0. `SECTION_HEADERS`/`_SEPARATOR` are duplicated in `compile/pipeline.py:52-54` and `compile/brief.py:510-513`, so keep them in sync.
- Token math is `ceil(len/4)` (`compile/pipeline.py:74-84`), an approximation and not a tokenizer.
