# open-webui-subagents — Subagent system for Open WebUI: a `subagent` tool that spawns specialised background agents, with steering, health checks, and wake-on-answer.

## OVERVIEW
Port of pi's herdr-backed subagent system (docs/DESIGN.md:3-6) that replaces Open WebUI's built-in `delegate_task`. The model gets a `subagent` tool that starts a specialised workspace model (own system prompt, base model, tools — marked `meta.subagent`) in a background child chat and returns a run id immediately; the parent chat is later woken with one coalesced briefing. `subagent_tasks` provides status/result/list/message/interrupt/cancel/view. `tool.py` is one file by necessity; its layout is pure logic → viewer HTML → Effects → Runtime → Tools (tool.py:9-16). Run state has four owners: `RunRegistry` (records, tasks, locks, launch window, parent index), `Delivery` (briefing ledger, flush and wake), `ChildSession` (one child's turn ids), and `Runtime` (lifecycle, health checks, liveness tick — read-only views onto the others).

## WHERE TO LOOK
| Want to know | Where |
| --- | --- |
| Model-facing tools + Valves | tool.py:2569 `class Tools` (`_rt_for` :2597, `refusal_text` :2625, `subagent` :2658, `subagent_tasks` :2711, `subagent_report` :2802) |
| Delegation request / refusal codes | tool.py:404 `DelegationRequest`, :420 `DelegationRefused` (codes :428) |
| Run memory: entry shape, status moves, launch window | tool.py:432 `RunRegistry` (`register` :609, `transition_status` :654, `transition` :670, `begin_launch`/`end_launch`/`forget` :696-709, `adopt_tables` :719); legal moves `LEGAL_TRANSITIONS` :69 |
| One run's transcript (open/append/run/retarget/fallback/tail) | tool.py:731 `ChildSession` (`run_with_fallback` :769, `transcript_tail` :804) |
| Briefing ledger + composition | tool.py:966 `Ledger`, :997 `compose_briefing`; per-run block `render_run_block` :852 (a failed run's salvaged text is labelled `Partial output`, naming the salvage reason when there is one) |
| Briefing/wake pipeline | tool.py:1040 `Delivery` (`enqueue` :1083, `flush` :1111, `wake` :1162, `tick` :1224, `settled` :1232, `briefing_meta` :1240, `attach_point` :1257) |
| All host DB/model access | tool.py:1457 `OpenWebUIEffects` (`chat_meta` :1521, `chat_metas` :1533, `update_chat_meta` :1552, `recent_assistant_texts` :1759, `recent_transcript` :1764) |
| Runtime (spawn, drive, prune, sweep) | tool.py:1901 `Runtime` (`spawn` :2004, `_drive` :2079, `prune` :2345 sync, `startup_sweep` :2364, `schedule_startup_sweep` :2387) |
| Plugin-reload adoption and its hazards | tool.py:2433-2546 (`_PER_GENERATION_STATE` :2451, `_runtime` :2461; hazard comment :2499-2510) |
| Global filter (tool attachment + finish_reason) | filter.py:49 `class Filter` |
| Installer / agent frontmatter | install.py:770 `main`, :666 `parse_args`, :461 `parse_frontmatter`, :54 `AGENT_NAMES`; agent models share via `/api/v1/models/model/access/update` (`upsert_agent_model` :577) |
| Canonical ids, data shapes, read/write contracts | docs/CONTRACT.md:5-23 |
| Offline host stand-in that runs the real `OpenWebUIEffects` | tests/fx_host.py (installs fake `open_webui`/sqlalchemy into `sys.modules`) |

## CONVENTIONS
- Canonical ids (CONTRACT.md:5-23): tool `subagents`, global filter `subagents_global`, agent models `subagent-<name>`, run ids `sub-` + 4 hex. `callable_by`: absent/empty = orchestrator-only, `"any"` = anyone, else a list of short names (CONTRACT.md:11).
- Result contract: an agent whose system prompt contains the literal `<result>` must end with a complete `<result>…</result>` (CONTRACT.md:15; enforced at tool.py:213-263).
- Refusals: Runtime returns a code plus data only; `Tools.refusal_text` is the sole code→prose mapping, and the strings are byte-exact-pinned in tests.
- Every status move goes through `RunRegistry.transition_status` — the only writer of `status`/`finished_at`. `failed → done` is allowed only within `REVIVAL_WINDOW_SECONDS` (:56).
- `register("")` is a reservation: allocates the id and adds it to `runs` + `launching` with no await between, persisting nothing (:611-636).
- The `meta.subagent_runs` entry shape is private to `RunRegistry`; Runtime must not read `INDEX_KEY`, hand-edit `self.launching`, or thread turn ids. AST gates in tests/test_tool_logic.py:293-397 fail on any of these.
- `ChildSession` is the only caller of `fx.create_child_chat` / `append_turn` / `run_turn` / `retarget_turn` (tool.py:731-736).
- Delivery: one wake task per parent; a briefing during a wake allows at most `WAKE_ROUNDS` more rounds; a failed wake retries the wake only (never the post), up to `MAX_WAKE_ATTEMPTS`; the handoff uses `asyncio.wait`, never `wait_for`, so a slow wake is not cancelled (tool.py:1041-1060, :1171-1173).
- Reload: `_PER_GENERATION_STATE` is a deny-list — a new per-generation Runtime attribute must be added to it or the stale value is adopted. `registry`/`delivery` objects are never adopted, only their tables, by reference.
- Hot paths never read a chat blob: `chat_meta`/`chat_metas` select `id, user_id, meta`, `update_chat_meta` writes the `meta` column only, transcripts come from the `chat_message` side table. `get_chat` (full blob) is for history only — 429 ms of sync CPU on the event loop for the largest child (tool.py:59-61).
- A terminal `subagent_runs` entry is kept after briefing (capped by prune): the panel reads status from it, which is why the browser polls only the parent chat.
- `tool.py` and `filter.py` share state only via `sys.modules["owui_subagents_shared"]` (tool.py:46, filter.py:22); single server process assumed.
- `agents/*.md` is installer input only (hand-rolled `key: value` frontmatter, `name` = filename, `builtin_tools` ⊂ `BUILTIN_CATEGORIES` install.py:452). At runtime the tool reads workspace models with `meta.subagent.enabled` (tool.py:147). Adding an agent = new `agents/<name>.md` + add to the hard-coded `AGENT_NAMES` + re-run the installer. Tune agents by editing the .md, not code.
- `max_concurrent` (default 6) is budgeted against the DB connection pool, not CPU (Valves :2571-2580, README.md:136).

## COMMANDS
- `--restart` also runs both live suites before the restart test (run_tests.sh:39-44). The live scripts (`tests/live_smoke.py`, `tests/live_steering.py`) accept `--token` or the `OPENWEBUI_TOKEN` / `OPEN_WEBUI_JWT` env vars, so they run on an OIDC-only instance without password sign-in; without a second credential the cross-user check reports `[SKIP]` instead of failing. Dev server: `bash docs/dev-server.sh` (port 3112).
- Installer extras beyond the root list: `--fallback-model` (repeatable), `--agents-only` / `--no-agents`, `--source-dir`, `--print-api-key` (install.py:680-704).

## ANTI-PATTERNS
- Do not `await Chats.get_chat_by_id(...)` (or `fx.get_chat`) from the panel query, wake path, lineage walk, a save, or the startup sweep; do not `await rt.startup_sweep(...)` inside a tool call — `_rt_for` schedules it (:2603).
- Adding a field to `RunRecord` or `Ledger.__init__` raises AttributeError on adopted live state; an old-generation callback can start a second liveness loop. A process restart is the clean fix (tool.py:2499-2510).
- Do not "fix" install drift by recreating the tool/filter — installs merge and keep UI changes (`merge_agent_model` install.py:540).
- `--id-prefix` is for installer tests only; a prefixed install cannot run agents (install.py:704-706).
- `tests/live_restart.py` hard-codes `http://localhost:3112` and `admin@example.com`/`sub-admin` and ignores `OPENWEBUI_URL`. docs/PLAN.md still says port 3111.
- `tests/test_integration.py` is planned (docs/PLAN.md:170, :232) but does not exist — do not cite it. docs/PROGRESS.md test counts (2026-10-19) predate the Nov refactor.
- `.ref` is a tracked symlink whose stored target `../open-webui-inline-visualizer/.ref` never resolved inside this repo; the visualizer folder has since moved to `deprecated/open-webui-inline-visualizer/`, so the target — and the `.ref/owui/...` paths in docs/CONTRACT.md:36 and DESIGN.md:6 — remain unavailable. CONTRACT.md:21 is a blank line that breaks its table.
- `docs/dev-server.sh` hard-codes `/home/joseph/...` paths, `eagle.lan:8080`, and a literal `WEBUI_SECRET_KEY`.
