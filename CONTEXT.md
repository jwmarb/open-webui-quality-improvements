# CONTEXT — open-webui-quality-improvements

Domain language for the four Open WebUI extensions in this repo, plus the names of the seams the
architecture work is aiming at.

Design vocabulary — **module, interface, implementation, depth, deep, shallow, seam, adapter,
leverage, locality** — comes from the `/codebase-design` skill and is used with those exact meanings
everywhere in this repo's docs. Never substitute *component*, *service*, *unit*, *API*, *signature*
(for interface), *boundary*, *layer* or *wrapper* for *module*.

Terms tagged **target** name modules that do not exist yet. They are the object of
[docs/DEEPENING-PLAN.md](docs/DEEPENING-PLAN.md) — do not use them for code that has not landed.

## Host domain

The vocabulary Open WebUI itself imposes. Existing, load-bearing, unchanged by any plan.

- **Extension** — one self-contained folder: its own `install.py`, `run_tests.sh`, `tests/`,
  `README.md`, `AGENTS.md`. Work scoped to one folder does not reach into the others.
- **Plugin** — a single uploadable Python file that Open WebUI discovers by name: a *function*
  (`filter.py`, `action.py`, `event.py`) or a *tool* (`tool.py`). Open WebUI re-execs a changed
  plugin into a fresh module, which is why nothing durable may live at a plugin's module level.
- **Global filter** — the plugin form that runs on every chat request for every model, with no
  `toggle`. Both Subagents and Thinking Slider depend on this: in 0.12.3 only filters that define
  `toggle` are gated, so omitting it is what makes a filter global.
- **Valves** — a plugin's declared settings, surfaced in the admin panel. In Blackhole they live
  **only** in the Filter's Valves; the Action reads the copy the Filter persisted.
- **Workspace model** — an Open WebUI model record created by an installer. Subagents agents are
  workspace models carrying `params.system` (the prompt) and `meta.subagent`.
- **Agent** — a workspace model marked `meta.subagent.enabled: true`, addressed by its short name
  (the model id minus the `subagent-` prefix). Tuned by editing `agents/<name>.md` and re-running
  the installer, not by changing code.
- **Compaction** — Blackhole replacing the head of a long chat with a deterministic brief. Not the
  host's built-in context compaction, which must stay off while Blackhole is on.
- **Ledger** — Blackhole's append-only record of what happened to a chat, stored in Open WebUI's own
  database so it survives restarts and image upgrades.
- **Observational memory** — Blackhole's worker pipeline (observer → reflector → dropper) that turns
  a chat into durable facts.
- **Bundle** — the compressed copy of Blackhole's core package spliced into each plugin at install
  time so the plugin runs on a stock image with no `pip install`.

## Subagents domain

- **Run** — one delegated subagent execution. Identified by a run id (`sub-` + 4 hex), and holding
  an agent, a child chat, a status, and eventually an answer.
- **Parent chat** — the chat that delegated. It is woken later, not blocked.
- **Child chat** — the separate Open WebUI chat a run executes in, marked internal.
- **Briefing** — the coalesced message that wakes the parent with one or more run answers.
- **Answer gate** — the rule that a run's text counts as an answer only if it satisfies the agent's
  result contract (`<result>…</result>`), with a salvage ladder behind it.
- **Health check** — a read-only diagnosis spawned for a run that stalled or ended answerless.
- **Lineage** — the chain of agents that delegated to this one, which decides what it may call.

## Seams this repo already has

Named here so future reviews stop rediscovering them:

- **`fx` (host effects)** — every `Runtime` method already receives the host-effects object as a
  parameter. The seam exists; today one duck-typed stand-in replaces its whole surface, so the
  shipping write half never executes offline.
- **`LedgerStore`** — two production adapters (SQLite, Open WebUI database) make it a real seam. Its
  schema bootstrap currently sits outside the interface.
- **`ChatAdapter`** — one method, one production adapter, eleven test adapters. The model of what
  works in the Blackhole core, and the counter-example the worker contract above it ignores.
- **`sys.modules["owui_subagents_shared"]`** — the only channel between `tool.py` and `filter.py`,
  which may not import each other. Assumes a single server process.

## Target seams

Names for the deepened modules in [docs/DEEPENING-PLAN.md](docs/DEEPENING-PLAN.md). **Target** —
none of these exists yet.

- **Run registry** — the single owner of what the system remembers about a run: its record, its live
  task and locks, and the parent-side index persisted in chat meta. Replaces seven helpers,
  `Runtime.index`, `Runtime.prune`'s index branch, the child-side meta twin, `_ADOPTED_STATE`, and
  the JavaScript re-parser. *Writes on transition, caps, never deletes except by the cap, projects
  rows.* Reload adopts it whole, by reference.
- **Child session** — owns one run's transcript end to end: open it, append the next turn, retry the
  same turn on another model, read its tail. **Holds the message ids inside**, so they stop being
  parameters a caller threads by hand.
- **Delivery** — "a briefing to this parent, at most once, eventually." Absorbs the notice ledger,
  flush tasks, the single wake task, failure counting, pending retries, and the parent-blob write.
- **Ledger port / Maintenance port** — `LedgerStore` cut along who calls it: four methods for the
  Blackhole core, the lifecycle and settings surface for the plugins, with `ensure_schema()` on the
  interface instead of behind an `isinstance` ladder.
- **Compaction block format** — one module owning the marker, the five section headers, the
  separator, the recall note, and the render/parse pair. Today the header list exists three times
  and render and parse disagree by silence rather than by error.
- **Bundle** — the installer's embed/splice/idempotency seam behind three verbs, so the
  "ignore the blob, trust the digest" rule is stated once.
- **Fill** — the widget document's single placeholder discipline: one token syntax, raises on a
  leftover token, never re-scans inserted content.

## Standing constraints

Recorded so they are not re-litigated per refactor:

- Installers are **vendored copies** of a shared plumbing block, deliberately. See
  [docs/adr/0001](docs/adr/0001-installers-are-vendored-copies.md).
- Persisted state is read **tolerantly and written in one format**. See
  [docs/adr/0002](docs/adr/0002-tolerant-read-single-write.md).
