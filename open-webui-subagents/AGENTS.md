# open-webui-subagents — Subagent system for Open WebUI: a `subagent` tool that spawns specialised background agents, with steering, health checks, and wake-on-answer.

## OVERVIEW
Port of pi's herdr-backed subagent system (docs/DESIGN.md:3-5) that replaces Open WebUI's built-in `delegate_task`. The model gets a `subagent` tool that starts a specialised workspace model (own system prompt, base model, tools — marked `meta.subagent`) in a background chat session and returns a run id immediately; the chat is later woken with one coalesced briefing carrying the answer. `subagent_tasks` provides status/result/list/message/interrupt/cancel/view. Includes an answer gate + salvage ladder, health checks for stalled or answerless runs, `fallback_models` retry, nesting with lineage rules, and restart safety (README.md:13-58).

## WHERE TO LOOK
| Want to know | Where |
| --- | --- |
| Model-facing tool surface (`subagent`, `subagent_tasks`, `subagent_report`) + Valves | tool.py:1714 (`class Tools`) |
| Runtime (spawn, answer gate, wake) | tool.py:1067 (`Runtime`), `spawn` :1155 |
| Host-side effects | tool.py:765 (`OpenWebUIEffects`; `load_agents` :775) |
| Global filter (tool attachment + finish_reason recording) | filter.py:49 (`class Filter`) |
| Installer | install.py:739 (`main`), install.py:635 (`parse_args`) |
| Agent prompts + frontmatter (editable) | agents/{researcher,worker,reviewer,healthcheck}.md |
| Canonical ids + contracts | docs/CONTRACT.md:5-18 |
| Design / plan / progress | docs/DESIGN.md, docs/PLAN.md, docs/PROGRESS.md |
| Local dev server | docs/dev-server.sh |
| Offline / live / spike test suites | tests/ |

## CONVENTIONS
- Canonical ids are pinned in docs/CONTRACT.md:5-18: tool `subagents`, global filter `subagents_global`, agent models `subagent-<name>` (short name = model id minus the `subagent-` prefix), run ids `sub-` + 4 hex.
- Result contract: an agent whose system prompt contains the literal `<result>` must end with a complete `<result>…</result>` (CONTRACT.md:15; enforced at tool.py:207-243).
- `callable_by` semantics: absent/empty = orchestrator-only; `"any"` = anyone; otherwise a list of agent short names (CONTRACT.md:11).
- `agents/*.md` is installer input only: `install.py:463` parses the hand-rolled `key: value` frontmatter (`name` must equal the filename; `builtin_tools` must be in `BUILTIN_CATEGORIES`). At runtime the tool reads workspace models with `meta.subagent.enabled: true` (tool.py:130-138) and never touches `agents/`.
- Adding an agent = new `agents/<name>.md` + add it to the hard-coded `AGENT_NAMES` (install.py:50) + re-run the installer; there is no glob.
- `tool.py` and `filter.py` share state only via `sys.modules["owui_subagents_shared"]` (tool.py:46, filter.py:22) — the filter never imports the tool; this assumes a single server process.
- Agents are Open WebUI workspace models (`params.system` = prompt, `function_calling: native`) — tune behaviour by editing agents/*.md, not by changing code.
- No package.json / pyproject.toml / Makefile / Dockerfile: plain top-level modules (tool.py, filter.py, install.py) and tests run as scripts.
- The `worker` agent's code-interpreter feature is only offered with the jupyter engine (README.md:122, tool.py:96).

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
- `--id-prefix` is for installer tests only; a prefixed install cannot run agents (install.py:672-674).
