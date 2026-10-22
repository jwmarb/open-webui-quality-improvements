# open-webui-blackhole — Design

**Date:** 2026-10-17
**Status:** Draft for approval
**Upstream:** [pi-blackhole](https://github.com/k0valik/pi-blackhole) (k0valik) — deterministic
compaction + session-aware observational memory for the Pi coding agent.

## Intent & why

Long Open WebUI conversations degrade: history grows until it overflows the model's
context window, and the built-in Memory feature only stores *cross-conversation user
facts* — it does not compact the conversation itself. pi-blackhole solved this for Pi
with two complementary halves:

1. **Deterministic compaction** — a zero-cost `compile()` pipeline extracts structured
   sections (goal, files, commits, preferences, brief transcript) from the conversation
   and replaces the old history with one compact block. No LLM call, no drift.
2. **Observational memory** — three background workers (Observer → Reflector → Dropper)
   make real (billed, cheap-model) calls during the session, capturing timestamped
   facts and distilling durable reflections into a **session ledger that survives
   every compaction**.

This project ports both halves to Open WebUI as native in-process plugins, keeping
pi-blackhole's scope discipline: compaction stays cheap, memory runs on cheap models,
and failed worker stages degrade silently.

## The plugin-type decision (evidence from the OWUI extensibility docs)

**In-process Python: one Filter + one Tool, with Action and Event functions as
supporting pieces. Not a Pipe. Not MCP/OpenAPI.**

| Doc signal (docs.openwebui.com/features/extensibility/) | Decision |
|---|---|
| "Modify messages going in or out (inject system text, log)" → **Filter** | Compaction rewrites `message.values` in `inlet()` before it reaches the model — Filter's exact job |
| Plugin page cites "context managers that summarize and replace older turns" as a community-plugin use case | Blackhole-for-OWUI is precisely this shape |
| "Let the model call an API or perform an action" → **Tool** | `blackhole_recall` (agent-facing history search) maps 1:1 to a Tool |
| "Runs transparently on existing models", `self.toggle = True` → per-chat toggle | Compaction is user-toggleable per conversation |
| Async backend keeps heavy work from stalling; only GPU / heavy-deps / isolation push work to an external service | Worker model calls run in-process — no MCP sidecar needed |
| Pipe = "add a new model/provider to the model selector" | We add no provider → not a Pipe |

**Positioning vs the built-in Memory:** OWUI Memory is model-managed, cross-conversation,
user/context snippets. Blackhole is **per-conversation**: it compacts the session and
keeps a session ledger that survives compaction. Complementary, not competing — both
can run at once.

## Goals

- G1. Deterministic, zero-cost compaction of long conversations, auto-triggered by a
  token threshold, idempotent, non-destructive (stored chat history is never rewritten;
  the model sees a compacted *view*, the user sees the full transcript).
- G2. Observational memory: Observer/Reflector/Dropper workers on configurable cheap
  models, per-worker fallback chains with persisted cooldowns, silent degradation on
  failure.
- G3. Session ledger in the Open WebUI DB that survives compaction and restarts;
  reflections + visible observations injected as a bounded preamble into `inlet()`.
- G4. `blackhole_recall` tool for the agent: hybrid (BM25 + regex) search over the raw
  chat history, bypassing compaction; entry indexing, drill-down, `touched` mode,
  ledger-ID lookup — same contract as pi-blackhole's `recall`.
- G5. Action buttons per assistant message: *Compact now*, *Memory view*, *Export*,
  *Settings* (the OWUI analogue of `/blackhole`, `/blackhole-memory`,
  `/blackhole-export`, `/blackhole settings`).
- G6. Event hooks: `chat.deleted` → ledger cleanup; `server.startup` → table bootstrap.
- G7. One admin JSON (Valves) for all configuration: thresholds, worker models,
  budgets, toggles — the analogue of `pi-blackhole-config.json`.
- G8. Core package unit-testable without an OWUI runtime (plain pytest).

## Non-goals / anti-goals

- No new model provider (no Pipe).
- No external service / MCP server for v1 (in-process covers it; revisit if a
  deployment needs GPU isolation).
- No replacement of the built-in Memory feature.
- No React UI component / frontend extension — Actions only.
- No i18n, no multi-instance clustering, no per-user config (admin Valves only,
  matching OWUI's Function model).
- No LLM in the compaction path, ever.

## Constraints

- OWUI loads each Function/Tool from a **standalone .py file** executed in isolation;
  shared code is not automatically importable. → Shared core ships as a small
  installable package (`open_webui_blackhole`), installed into the backend's Python
  env (`pip install`), with each plugin file a thin shim that imports it. (Builder's
  call — see "Decided in design".)
- `openwebui.*` imports must be **lazily guarded** in the core package so unit tests
  run without an OWUI runtime.
- Plugins run arbitrary Python on the server (OWUI security model): keep the core
  dependency-free (stdlib + httpx only; httpx is already in OWUI's env).
- Worker model calls must not block the event loop and must never break the main
  chat: every worker stage is fire-and-forget with a 30 s retry gate, a token-budget
  check against the worker model's context window, and silent skip on failure.
- Compaction must be **idempotent**: `inlet()` detects an existing blackhole
  compaction block and rebuilds the view from raw history instead of compacting the
  compact.
- Cost discipline (from pi-blackhole's maintainer note): compaction is free; memory
  workers are billed calls and must default to the chat's own model with a clear
  Valves path to point them at a cheap model.

## Decided in design (user decisions)

| Decision | Choice |
|---|---|
| Plugin type | Filter + Tool (core), Action + Event (supporting). In-process Python |
| Scope | **Full port** — all four plugin types in v1 |
| Ledger persistence | **Open WebUI DB** via `openwebui.db` (SQLModel tables) |
| Worker model | **Valves-configured**: per-worker model IDs with ordered fallback chains; empty list = inherit the chat's own model |

## Architecture

### Repo layout

```
open-webui-blackhole/
├── open_webui_blackhole/        # installable core package (pip install ./open_webui_blackhole)
│   ├── pyproject.toml
│   └── open_webui_blackhole/
│       ├── __init__.py
│       ├── compile/             # deterministic compaction (port of pi src/core + src/extract)
│       │   ├── normalize.py     #   OWUI message.values → NormalizedBlock[]
│       │   ├── sections.py      #   goals / files / commits / preferences extraction
│       │   ├── brief.py         #   compressed transcript + token counting
│       │   └── pipeline.py      #   compile() → compaction block text (idempotent)
│       ├── om/                  # observational memory (port of pi src/om)
│       │   ├── runtime.py       #   worker scheduling, model resolution, cooldowns
│       │   ├── agents/          #   observer / reflector / dropper (prompts + JSON parse)
│       │   └── model_call.py    #   internal model-call helper (pipeline API → HTTP fallback)
│       ├── ledger.py            # SQLModel tables, fold/dedup, projection, preamble render
│       └── search.py            # BM25 + regex hybrid search, entry indexing, drill-down
├── plugins/                     # thin shims — one importable .py each (OWUI loader requirement)
│   ├── blackhole_filter.py      # class Filter
│   ├── blackhole_recall.py      # class Tool   (blackhole_recall)
│   ├── blackhole_action.py      # class Action
│   └── blackhole_event.py       # class Event
├── tests/                       # pytest, no OWUI runtime required
├── config.example.json          # full Valves example
├── README.md                    # what/why, mapping table pi→OWUI, install
└── INSTALL.md                   # import procedure for the four plugins
```

### Plugin 1 — Filter (`blackhole_filter.py`, `class Filter`)

`self.toggle = True` → per-chat on/off switch in the chat input area.

**`inlet(body, user)`** — runs before the model, on every chat request:
1. Read `body["message"]` → `chat_id`, `session_id`, `values` (full message list).
2. Estimate tokens over `values` (≈ chars/4).
3. If compaction enabled AND (tokens ≥ effective threshold OR chat is force-compacted):
   run `compile().values(values)` → deterministic block
   (`GOAL / FILES / DECISIONS / PREFERENCES / BRIEF TRANSCRIPT`) replacing all messages
   older than `keepRecentMessages`; recent tail preserved verbatim.
4. Render the ledger preamble (reflections + visible observations, bounded by
   `preambleTokenBudget`) as a system message inserted before the first user message.
5. Return modified `body`. On any internal error: return `body` untouched (never break chat).

**Effective threshold** (port of pi's trigger math): `compactAfterTokens` if set, else
`context_window × compactAfterRatio − compactReserveTokens` (window looked up from the
model config; fallback constant when unknown).

**`outlet(body, user)`** — runs after each completed assistant response:
1. If memory enabled AND session growth since last checkpoint ≥ `observerThresholdTokens`
   AND worker not in cooldown: `asyncio.create_task(om.runtime.run_cycle(chat_id, user))`.
2. Return `body` untouched.

`run_cycle` = Observer (extract observations from the new transcript slice) → if
observation count crosses `reflectorTriggerObservations` → Reflector (distill
reflections) → if it crosses `dropperTriggerObservations` → Dropper (prune low-value /
superseded observations, tombstones). All stages persist to the ledger; all stages
degrade silently.

### Plugin 2 — Tool (`blackhole_recall.py`, `class Tool`)

`manifest`: name `blackhole_recall`, description mirroring pi's recall contract.
Parameters: `query` (required: text/regex/`#N`/hex-ID), `page` (default 1),
`scope` (`lineage`|`all`, default `lineage`), `mode` (`hybrid`|`file`|`touched`,
default `hybrid`).

Scope semantics (builder's call, settled 2026-10-17): `lineage` = the current chat's
own messages; `all` = the current chat **plus ancestor chats reachable via
`parent_chat_id`** (branched-from history). Both are bounded to chats the requesting
user can access (own + admin-see-all). No cross-tree search in v1.

`_run(params, user, data)`:
- Resolve the chat from `data["chat"]["id"]` (fall back to `data["message_id"]` → chat).
- Read **raw** messages from the DB (bypasses compaction by construction).
- `search.py`: entry indexing (`#N`), hybrid BM25 + regex ranking, frecency-aware
  ordering, character budget with pagination; `#N:path`/`#N:text` drill-down;
  `touched` mode = files-by-path summary; 12-hex IDs resolve to ledger entries
  (observations/reflections) with their source evidence.
- Return JSON string (same shape as pi's recall output).

### Plugin 3 — Action (`blackhole_action.py`, `class Action`)

`render(message, user)`: on assistant messages, emit four buttons. (Builder's call,
settled 2026-10-17: OWUI does not expose the per-chat Filter toggle state to Actions,
so the hiding requirement is relaxed — buttons always render; every operation is
idempotent and a safe no-op with an informative reply when blackhole is off for the
chat.)

| Button | Action payload | Effect |
|---|---|---|
| Compact now | `{"op":"compact"}` | Sets a per-chat force-compaction flag in the DB; next `inlet()` compacts immediately, flag consumed |
| Memory view | `{"op":"memory"}` | Returns the ledger projection (visible observations + reflections) as message content |
| Export | `{"op":"export"}` | Returns ledger as import-ready markdown (port of `/blackhole-export`) |
| Settings | `{"op":"settings"}` | Returns the current effective Valves config as readable content (the in-chat analogue of `/blackhole settings`) |

### Plugin 4 — Event (`blackhole_event.py`, `class Event`)

- `server.startup` → `create_all` ledger tables (belt-and-braces alongside import-time
  creation in `ledger.py`).
- `chat.deleted` → delete ledger rows for the chat ID (and cooldown state).

### Ledger (DB)

SQLModel tables in `ledger.py`, created at import with a guard
(`Model.sqlmetadata.create_all(bind=db.engine)`):

- `blackhole_ledger_entry`: `id` (12-hex), `chat_id`, `user_id`, `kind`
  (`observation`|`reflection`), `text`, `source_entries` (JSON: `#N` lineage refs),
  `created_at`, `tombstoned_at`, `superseded_by`.
- `blackhole_state`: `chat_id`, `last_observer_checkpoint` (message index / token
  offset), `force_compact` (bool), `cooldowns` (JSON: worker → model_id → epoch),
  `updated_at`.
- `blackhole_config`: single-row (or versioned) table holding the merged Valves JSON.
  **The Filter's Valves are canonical** (builder's call, settled 2026-10-17, answering
  the four-plugins-one-JSON problem): the Filter shim writes its Valves to this table
  at load; Tool/Action/Event read from it. The admin configures one place — the
  Filter's Valves in the Admin Panel.
Fold/dedup, projection slicing (`visible`/`full`/`compaction`), and preamble rendering
port pi's `ledger/fold.ts`, `ledger/projection.ts`, `ledger/render-summary.ts`.

### Worker model calls (`om/model_call.py`)

Resolution order per worker: primary model ID from Valves → ordered fallbacks;
each **model candidate** carries a persisted cooldown (builder's call, settled
2026-10-17: cooldowns are keyed `worker → model_id → epoch`, matching pi semantics —
a failed candidate cools down, the chain advances to the next fallback).
check the prompt's token estimate against the model's context window (skip stage if
over budget). Call path (builder's call, in this order of preference):
1. In-process pipeline API (`openwebui.pipelines.pipelines` + model→pipe lookup).
2. HTTP to the internal OpenAI-compatible endpoint
   (`INTERNAL_BASE_URL` + `__OPENAI_API_KEY__` via `openwebui.utils`).
3. On failure: mark cooldown (default `cooldownSeconds`, 30 s minimum retry gate),
   try next fallback, else skip silently.

Non-streaming, `max_tokens` bounded, JSON-only response contract
(agents parse lenient JSON; malformed → stage skipped, not raised).

### Valves (single config JSON)

```json
{
  "compaction": {
    "enabled": true,
    "compactAfterTokens": 24000,
    "compactAfterRatio": 0.75,
    "compactReserveTokens": 4000,
    "keepRecentMessages": 6
  },
  "memory": {
    "enabled": true,
    "observerThresholdTokens": 8000,
    "observerMaxObservations": 40,
    "reflectorTriggerObservations": 12,
    "dropperTriggerObservations": 25,
    "preambleTokenBudget": 1500
  },
  "models": {
    "observer":  [],
    "reflector": [],
    "dropper":   []
  },
  "cooldownSeconds": 60,
  "debug": false
}
```

Empty model lists inherit the chat's own model. `models.*` entries accept
`"provider/model-id"` strings (resolved against the OWUI model registry).

## Mapping table (pi-blackhole → open-webui-blackhole)

| pi-blackhole | open-webui-blackhole |
|---|---|
| `session_before_compact` hook + `compile()` pipeline | Filter `inlet()`: view-level deterministic compaction (stored history untouched) |
| Auto-compaction trigger (`agent_end`, token threshold) | Filter `inlet()` threshold math (same ratio/reserve semantics) |
| OM workers (Observer→Reflector→Dropper) at `agent_start`/`turn_end` | Background tasks fired from Filter `outlet()` after each assistant response |
| Session ledger (JSON file per session) | `blackhole_ledger_entry` + `blackhole_state` DB tables |
| `recall` tool | `blackhole_recall` Tool (raw DB read, same query contract) |
| `/blackhole`, `/blackhole-memory`, `/blackhole-export`, `/blackhole settings` | Action buttons: Compact now / Memory view / Export / Settings |
| `session_compact_failed`, `chat` lifecycle | Event function: `server.startup` bootstrap, `chat.deleted` cleanup |
| Unified config JSON (global→project→env→session) | Valves (admin) + per-chat toggle (`self.toggle`) + per-chat force flag |
| Per-worker model fallback + persisted cooldowns | Valves `models.*` + `blackhole_state.cooldowns` |
| `llms.txt` guided setup | README + INSTALL.md |

## What's left to the builder

- Exact OWUI internal API for worker model calls (pipeline API names drift between
  releases) — implement `model_call.py` with the two-tier fallback above and verify
  against the installed OWUI version at test time.
- Exact DB row shape of OWUI tool-call messages in `values`/chat table — inspect the
  live shape in `normalize.py` (user/assistant text, system, and tool messages with
  `meta` tool info) and normalize defensively.
- Compaction-block message role: use `system` (model-seen, user-hidden in most OWUI
  UIs) — verify against the installed version's renderer; fall back to a
  `meta`-flagged assistant message if a bare system message renders visibly.
- BM25 implementation details (porter stemming, field weights) — port pi's
  `search-entries.ts` behavior, stdlib-only.
- Token counting: chars/4 heuristic everywhere (pi does the same for budget checks);
  no tokenizer dependency.
- **Version target** (builder's call, settled 2026-10-17): current stable OWUI release
  at build time. Action + Event are confirmed in the current docs; if a running
  instance predates Event support, the Event shim degrades to import-time table
  creation only (Filter/Tool/Action unaffected). INSTALL.md states the minimum
  version.

## Acceptance / verification

1. `pytest tests/` green with no OWUI runtime installed (core package import-clean).
2. Manual: OWUI via Docker; `pip install ./open_webui_blackhole` into the backend
   container; import all four plugin files; run a >30-turn conversation; verify:
   compaction block appears in the model-bound `values` once past threshold;
   ledger rows accumulate; `blackhole_recall` returns ranked history; Action buttons
   work; deleting the chat clears the ledger.
3. LSP/type check on the core package; no new third-party deps.
