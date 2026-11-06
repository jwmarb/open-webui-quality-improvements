# open-webui-subagents — Subagent system for Open WebUI: a `subagent` tool that spawns specialised background agents, with steering, health checks, and wake-on-answer.

## OVERVIEW
Port of pi's herdr-backed subagent system (docs/DESIGN.md:3-5) that replaces Open WebUI's built-in `delegate_task`. The model gets a `subagent` tool that starts a specialised workspace model (own system prompt, base model, tools — marked `meta.subagent`) in a background chat session and returns a run id immediately; the chat is later woken with one coalesced briefing carrying the answer. `subagent_tasks` provides status/result/list/message/interrupt/cancel/view. Includes an answer gate + salvage ladder, health checks for stalled or answerless runs, `fallback_models` retry, nesting with lineage rules, and restart safety (README.md:13-58).

## WHERE TO LOOK
| Want to know | Where |
| --- | --- |
| Model-facing tool surface (`subagent`, `subagent_tasks`, `subagent_report`) + Valves | tool.py:2562 (`class Tools`; refusal prose in `refusal_text` :2618) |
| Run memory (record, entry shape, write path, tolerant reader, panel projection) | tool.py:432 (`class RunRegistry`; `register` :609, `transition` :670, `get` :523, `for_parent` :526, `projection` :558) |
| Delegation request / refusal types | tool.py:404 (`DelegationRequest`), :420 (`DelegationRefused`) |
| Runtime (spawn, answer gate, prune, sweep) | tool.py:1896 (`Runtime`), `spawn` :1999, `prune` :2340, `schedule_startup_sweep` :2382 |
| Briefing/wake tables + pipeline (ledger, flush, wake, tick, settled) | tool.py:1035 (`class Delivery`; `enqueue` :1078, `flush` :1106, `wake` :1157, `tick` :1219, `settled` :1227, `briefing_meta` :1235, `attach_point` :1252) |
| Child session (one run's transcript: open, append, run, fallback, tail) | tool.py:731 (`class ChildSession`; `run_with_fallback` :769, `terminal_candidates` :817) |
| Process-wide runtime + structural reload adoption | tool.py:2456 (`_runtime`), :2446 (`_PER_GENERATION_STATE`), :2449 (`_REGISTRY_DELEGATIONS`), :2453 (`_DELIVERY_DELEGATIONS`) |
| Host-side effects (all DB/model access) | tool.py:1452 (`OpenWebUIEffects`; `load_agents` :1462, `chat_meta` :1516, `update_chat_meta` :1547, `recent_assistant_texts` :1754) |
| Global filter (tool attachment + finish_reason recording) | filter.py:49 (`class Filter`) |
| Installer | install.py:743 (`main`), install.py:639 (`parse_args`) |
| Agent prompts + frontmatter (editable) | agents/{researcher,worker,reviewer,healthcheck}.md |
| Canonical ids, data shapes + read/write contracts | docs/CONTRACT.md:5-24 |
| Design / plan / progress | docs/DESIGN.md, docs/PLAN.md, docs/PROGRESS.md |
| Local dev server | docs/dev-server.sh |
| Offline / live / spike test suites | tests/ |

## CONVENTIONS
- Canonical ids are pinned in docs/CONTRACT.md:5-24: tool `subagents`, global filter `subagents_global`, agent models `subagent-<name>` (short name = model id minus the `subagent-` prefix), run ids `sub-` + 4 hex.
- Result contract: an agent whose system prompt contains the literal `<result>` must end with a complete `<result>…</result>` (CONTRACT.md:15; enforced at tool.py:217-263).
- `callable_by` semantics: absent/empty = orchestrator-only; `"any"` = anyone; otherwise a list of agent short names (CONTRACT.md:11).
- `agents/*.md` is installer input only: `install.py:440` parses the hand-rolled `key: value` frontmatter (`name` must equal the filename; `builtin_tools` must be in `BUILTIN_CATEGORIES`). At runtime the tool reads workspace models with `meta.subagent.enabled: true` (tool.py:140) and never touches `agents/`.
- Adding an agent = new `agents/<name>.md` + add it to the hard-coded `AGENT_NAMES` (install.py:54) + re-run the installer; there is no glob.
- `tool.py` and `filter.py` share state only via `sys.modules["owui_subagents_shared"]` (tool.py:46, filter.py:22) — the filter never imports the tool; this assumes a single server process.
- Nothing on a hot path reads a chat blob: `chat_meta`/`chat_metas` select `id, user_id, meta`, `update_chat_meta` locks and writes the `meta` column only, and transcripts come from the `chat_message` side table (`recent_assistant_texts`/`recent_transcript`) with the full read as fallback. `Chats.get_chat_by_id` is for chat *history* (forks, `chat.history`) — 429 ms of sync CPU on the one event loop for the largest production child.
- `chat.meta.subagent_runs` is `run_id -> {chat, status, agent, started_at, finished_at, note}` (a plain-string entry still loads), capped by `RunRegistry.prune` on every write. A terminal entry is kept after the run is briefed: the panel reads status from it (which is why the browser polls the parent chat only), and dropping it left the panel showing "running" for runs that had finished.
- Agents are Open WebUI workspace models (`params.system` = prompt, `function_calling: native`) — tune behaviour by editing agents/*.md, not by changing code.
- No package.json / pyproject.toml / Makefile / Dockerfile: plain top-level modules (tool.py, filter.py, install.py) and tests run as scripts.
- The `worker` agent's code-interpreter feature is only offered with the jupyter engine (README.md:122, tool.py:111).

## COMMANDS
- Offline suites: `./run_tests.sh` (py_compile + the four suites run directly with python, not pytest)
- Live suites: `./run_tests.sh --live [MODEL]` (MODEL is `$2`) — drive a real model against `OPENWEBUI_URL` (default http://localhost:3112, default model qwen3.8-27b); start the server with docs/dev-server.sh
- Restart-safety suite: `./run_tests.sh --restart` — kills and restarts the dev server
- Single suite: `python tests/test_tool_logic.py` (same for test_tool_runtime.py, test_filter.py, test_install.py)

## ANTI-PATTERNS
- The installer disables the built-in `delegate_task` (`ENABLE_SUBAGENTS=false` via /api/v1/configs/subagents); pass `--keep-builtin` to leave it on.
- Installs are idempotent and keep changes made in the UI (README.md) — do not "fix" drift by recreating the tool/filter from scratch.
- `tests/test_integration.py` is planned (docs/PLAN.md:170) but does not exist — the live integration suite is not yet written; do not cite it.
- `.ref` is a tracked symlink to `../open-webui-inline-visualizer/.ref`, which does not exist in this checkout — the `.ref/owui/...` source paths cited in docs/CONTRACT.md:20-22 are unavailable.
- `docs/dev-server.sh` hard-codes `/home/joseph/...` paths, `eagle.lan:8080`, and a literal `WEBUI_SECRET_KEY`.
- `--id-prefix` is for installer tests only; a prefixed install cannot run agents (install.py:745).
- Do not `await Chats.get_chat_by_id(...)` (or `fx.get_chat`) from the panel query, the wake path, the lineage walk, a save, or the startup sweep — see the meta-only bullet in CONVENTIONS; that read is what made the server unresponsive.
- Do not `await rt.startup_sweep(...)` inside a tool call: `Tools._rt_for` schedules it via `rt.schedule_startup_sweep(fx)` so a user's first call never pays for a scan of every internal chat.

