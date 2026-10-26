# open_webui_blackhole — Core package of the Blackhole extension: deterministic compaction pipeline plus the observational-memory worker, host-neutral and stdlib-only at module level.

## OVERVIEW
Inner Python package (22 .py files, v0.1.1 — `__init__.py:31`) of the Blackhole extension. Implements the compaction core (`compile/`), the session-aware observational-memory pipeline (`om/`: observer → reflector → dropper), the persistent ledger (`ledger.py`), the host bridge (`host.py`), typed config (`config.py`), the recall engine (`search.py`), and self-contained HTML panels (`render_html.py`). Module-level imports are stdlib (+httpx) only.

## WHERE TO LOOK
| Task | Path |
| --- | --- |
| Package exports / version | __init__.py:1-31 |
| Compaction entry (`compile_values`), token estimate, thresholds | compile/pipeline.py:128, :74, :88 |
| Section extraction, dedup, noise filtering | compile/sections.py:55 |
| Summary / brief building and formatting | compile/brief.py:294, :523 |
| Message normalization (`normalize_messages`, `text_of`) | compile/normalize.py:365, :132 |
| Model calls / host chat adapter | om/model_call.py:354 (`call_model`), :551 (`OpenWebUIChatAdapter`) |
| Worker entry points | om/agents/observer.py:619, reflector.py:381, dropper.py:398 |
| Ledger store protocol + SQLite impl + OWUI store | ledger.py:102, :219, :852 |
| Host transcript / replay / live chat ids | host.py:77, :97, :258 |
| Config parse / serialize (camelCase ↔ snake_case) | config.py:192, :210, :238 |
| Recall search engine | search.py:164 |
| HTML panels (memory, export, settings) | render_html.py:87, :130, :173 |

## CONVENTIONS
- Absolute imports only (`from open_webui_blackhole.compile import …`) — no relative imports; this is a double-nested package.
- `open_webui` / `sqlalchemy` / `starlette` are imported lazily inside functions with `# type: ignore[import-not-found]` — load-bearing so unit tests run without an OWUI runtime.
- Frozen dataclasses; `runtime_checkable` protocols (`LedgerStore`, `ChatAdapter`).
- Config is a camelCase mapping (`compactAfterTokens` …) parsed by `parse_config` into snake_case fields with per-field fallbacks; unknown keys are ignored.
- Pure functions do not mutate inputs; ledger mutations use copies (`tombstoned`) and a re-read/write pattern.
- Constants carry upstream-port provenance comments (e.g. `MESSAGE_REPLAY_KEYS` mirrors OWUI's, host.py:37-44).

## COMMANDS
None local — no pyproject / Makefile / test config in this directory. Use the project tier: `./run_tests.sh` (pytest + mypy); mypy is run from the outer `open_webui_blackhole/` dir with its pyproject.toml (strict, python 3.11).

## ANTI-PATTERNS
- Never import `open_webui` at module top level — it is a host dependency and must stay lazy.
- Chunk host-DB queries by 500 (`_ORPHAN_CHUNK_SIZE`, ledger.py:54; `_LIVE_CHAT_ID_CHUNK_SIZE`, host.py:44) — never build a large `IN(…)` chat-id list.
- `BACKGROUND_TASKS` is intentionally a strong-reference `set`: Open WebUI re-execs the plugin file into a fresh module on every change (host.py:34).
- `None` from `load_host_replay` / `load_live_chat_ids` means "unknown", not "everything is gone" — do not treat it as empty.
- Do not drop the `# type: ignore[import-not-found]` guards on host imports — host-less test runs break without them.
