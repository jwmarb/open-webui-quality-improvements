# Plan brief — open-webui-blackhole implementation plan

**Output:** write the plan to `docs/superpowers/plans/2026-10-17-open-webui-blackhole.md`
(document only — do not create code files).

## Inputs to read

1. **Spec (source of truth):** `docs/superpowers/specs/2026-10-17-open-webui-blackhole-design.md`
2. **Upstream code being ported (TypeScript → Python):** `C:\Users\diept\pi-blackhole` —
   especially `src/core/` (normalize.ts, build-sections.ts, summarize.ts, brief.ts,
   search-entries.ts, format.ts), `src/extract/` (goals.ts, files.ts, preferences.ts,
   commits.ts), `src/tools/recall.ts`, `src/om/` (runtime.ts, consolidation.ts,
   agents/observer|reflector|dropper, ledger/fold.ts, ledger/projection.ts,
   ledger/render-summary.ts, cooldown.ts, model-budget.ts), `src/core/unified-config.ts`.
   Port algorithms, regex heuristics, prompt texts, and section formats faithfully.
   Where a value is pinned in the spec, the spec wins.
3. **OWUI plugin docs (cached markdown):** `C:\Users\diept\owui-docs\.firecrawl\`
   (extensibility, plugin, tools, mcp pages) — Filter/Tool/Action/Event class shapes, Valves.

## Mandatory plan header

```
# open-webui-blackhole Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** [one sentence]

**Architecture:** [2-3 sentences]

**Tech Stack:** [key technologies]

**Spec:** docs/superpowers/specs/2026-10-17-open-webui-blackhole-design.md

## Global Constraints

[project-wide requirements copied verbatim from the spec — Python version, dependency
limits (stdlib + httpx only in core; no OWUI imports outside guarded lazy imports),
naming rules, the "never break chat" rule, the idempotency rule — one line each]

## Review Focus

[the five input classes or failure modes the spec implies but no task's tests exercise,
most likely to bite a real user, one line each — e.g. malformed worker-model JSON from a
cheap model, a chat with no assistant messages, values containing tool-call message
shapes, an unknown model id in Valves, a DB lacking the ledger tables. For each line,
add the test that pins it to the task that owns that code.]
```

## Task structure (each task)

```
### Task N: [Component Name]

**Files:**
- Create: `exact/path`
- Test: `tests/exact/path`

**Interfaces:**
- Consumes: [exact signatures from earlier tasks]
- Produces: [exact function names, param and return types later tasks rely on]

- [ ] **Step 1: Write the failing test** (test name + assertions as code, spec's exact values)
- [ ] **Step 2: Run test to verify it fails** (command + expected failure)
- [ ] **Step 3: Implement `function(input) -> Output` in `exact/path`** (exact signature;
  one-line approach; code block only for an algorithm the tests do not determine)
- [ ] **Step 4: Run test to verify it passes**
- [ ] **Step 5: Commit**
```

## Planning rules

- **Task right-sizing:** smallest unit with its own test cycle that a fresh reviewer could
  reject independently. Fold scaffolding/setup/docs into the task whose deliverable needs
  them. Each task ends with an independently testable deliverable.
- **Step granularity:** one action, one checkable result.
- **Unambiguity:** a step is done when the implementer can write exactly one reasonable
  thing from it. Exact signatures, exact paths, exact pinned values. No "handle edge
  cases", no code bodies the tests already determine.
- **Proportion:** plan not longer than the code it describes. Non-obvious algorithms
  (BM25 scoring, ledger fold/dedup, threshold math) may be referenced as "port from
  <pi file>, lines X-Y" with the pinned behavior spelled out.
- **TDD:** failing test first, every task.
- **Testability:** core package (`open_webui_blackhole/`) testable with plain pytest, no
  OWUI installed. The four plugin shims (`plugins/*.py`) are thin, import-guarded; their
  tests may mock `openwebui` modules.

## Suggested task decomposition (adjust if a better split is visible)

1. Package scaffolding + config loading (Valves schema, defaults, canonical
   `blackhole_config` write/read) — pyproject, pytest setup
2. Ledger (SQLModel tables with SQLite-fallback engine for tests, fold/dedup, projection,
   preamble render, cooldowns keyed worker→model_id→epoch)
3. Compaction core (normalize → sections [goals/files/commits/preferences] → brief
   transcript → `compile()` pipeline, idempotency marker, threshold math)
4. Search (entry indexing `#N`, BM25+regex hybrid, drill-down `#N:path`/`#N:text`,
   touched mode, ledger hex-ID lookup, pagination/char budget)
5. OM `model_call` helper (two-tier: in-process pipeline API → internal HTTP; token
   budget check; cooldown marking; lenient JSON parse)
6. OM agents (observer/reflector/dropper prompts ported from pi, JSON output contracts,
   parse)
7. OM runtime (`run_cycle` scheduling, model resolution/fallback, silent degradation,
   30 s retry gate)
8. Filter shim (inlet: compaction + preamble; outlet: fire-and-forget `run_cycle`;
   toggle; never-raise wrapper)
9. Tool shim (`blackhole_recall` manifest + `_run`, chat resolution, scope
   lineage/all via `parent_chat_id`)
10. Action shim (four buttons compact/memory/export/settings; idempotent no-ops with
    informative replies)
11. Event shim (`server.startup` create_all, `chat.deleted` cleanup)
12. Docs + packaging (README.md, INSTALL.md, config.example.json; import procedure;
    min-version note)

## Self-review (run before saving)

1. **Spec coverage:** every spec section maps to a task; list gaps.
2. **Step scan:** no decide-nothing lines; no redundant bodies.
3. **Type consistency:** names/signatures match across tasks.
4. **Review Focus:** each line has its test added to the owning task.
5. **Proportion:** fix transcript-ification inline.

## Report back

The plan path, the task count, and any spec gaps you had to decide (one line each).
