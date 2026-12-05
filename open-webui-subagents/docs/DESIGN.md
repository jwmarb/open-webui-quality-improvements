# Open WebUI Subagents (herdr-style) — design

Replaces Open WebUI's built-in `delegate_task` (v0.12.3, `backend/open_webui/utils/subagents.py`) with a
port of pi's `subagent-herdr` extension (`~/.pi/agent/extensions/subagent-herdr/`, read its `AGENTS.md`).
Same packaging as the sibling `../deprecated/open-webui-inline-visualizer` (tool.py + filter.py + install.py + tests,
README, `docs/PROGRESS.md`, `run_tests.sh`). Reference source: `.ref/owui` (Open WebUI 0.12.3).

## User decisions (binding)

1. **Agents are Open WebUI workspace models.** A model preset (base model + system prompt + toolIds +
   skillIds) marked as a subagent is an agent. Its name/id is the agent name.
2. **Viewer = inline live panel + open full session.** Every subagent run is a real (internal) chat;
   the user can open it at `/c/<child_chat_id>`. A rich-UI embed panel in the parent chat lists runs.
3. **The built-in is disabled** by the installer (`POST /api/v1/configs/subagents` with
   `ENABLE_SUBAGENTS=false`); ours is supplied to every model by a global filter.
4. **Nesting allowed**, guarded by pi's lineage rules (cycle rule first, then `callable_by`;
   absent `callable_by` = orchestrator-only; `any` = public).
5. Lives in `~/open-webui-quality-improvements/open-webui-subagents`, its own git repo.

## Capability map (pi → Open WebUI)

| pi subagent-herdr | Here |
| --- | --- |
| `subagent(agent, task, cwd?, model?)` returns a task id, no blocking wait | tool `subagent(agent, task, context?, model?)` → returns `sub-xxxx` + open-session link immediately; child runs as a background asyncio task |
| herdr tab running the child | an internal chat (`Chats.insert_new_chat(..., internal_meta={internal:True, type:'subagent', ...})`) driven by `request.app.state.CHAT_COMPLETION_HANDLER` with an internal request — same mechanism as the built-in |
| wake notice → steering briefing | a pending internal user message (`meta.internal=True, type='subagent'`) in the parent chat, then `process_pending_internal_messages` — OWUI's own idle-wake path (main.py calls it after every non-internal completion). It does NOT coalesce siblings that finish apart (PROGRESS row 9), so the tool runs pi's 1.2 s ledger itself |
| `subagent_tasks` status/result/list/cancel/message/interrupt | pi's six actions plus `view` (seven) (render the panel) |
| `message` (queue, don't abort) | per-run inbox; delivered as the child's next user turn when its current completion ends |
| `interrupt` (Escape → idle → prompt) | stop the child's task (`stop_item_tasks(redis, child_chat_id)`), wait bounded for it to end, then run a new completion in the child chat with the replacement prompt |
| `cancel` | persist cancelled, then stop tasks |
| child `report` notice (mid-run) | child-only tool `subagent_report(message)` → pending internal message to the parent (wakes it if idle) |
| answer gate (`qualifiesAsAnswer`, `<result>` contract read off the system prompt) | after a child completion: visible text required; under a `<result>` contract (agent system prompt contains `<result>`) a complete `<result>…</result>`; one nudge turn, then finish |
| truncation continuation (`stopReason:"length"`, ≤3) | if the final message ends mid-`<result>` or the backend reports length finish, continue up to 3 turns |
| salvage ladder (strict → done args → substantial earlier text ≥400 → any text, labelled) | same ladder over the child chat's messages; label in briefing |
| health check (stall watchdog, ended-without-result, deferral of target block, one-check-per-target, never recursive) | a `healthcheck` workspace model; task = target metadata + transcript excerpt pasted in (it cannot read files); target block deferred until it ends, delivered together |
| `fallback_models` chain | agent model meta lists fallbacks; on a completion error, retry the turn on the next model |
| lineage / `callable_by` | lineage stored in child chat meta; a child's `subagent` call reads its own chat's lineage |
| ownership per pane; legacy unsweepable | ownership = parent chat id + user id; a user can only see/steer their own runs |
| 60 s liveness tick, revival, stranded release | module-level asyncio tick: stall detection, orphan detection after restart (run marked running but no live task → failed with evidence kept) |
| concurrency/iteration/output caps | valves (defaults from built-in: max_concurrent 20, max_iterations 30, max_output 30000) |

## Known differences (document, don't hide)

- OWUI cannot inject into a parent that is mid-turn; briefings land when the parent's turn ends
  (equivalent to pi's follow-up, not steer). Recorded as a platform limit.
- Live panel updates need *iframe Sandbox Allow Same Origin* (to fetch `/api/v1/chats/<id>` with the
  user's token); without it the panel is a snapshot plus working open-session links.
- Depends on OWUI internals (`process_pending_internal_messages`, `CHAT_COMPLETION_HANDLER`,
  `Chats._chat_transaction`, `create_task`); pin `required_open_webui_version` and re-verify on upgrade.
- Model presets' `toolIds` are applied by the frontend, not the backend, so the run must pass the
  agent's `meta.toolIds` / `meta.skillIds` / `filterIds` explicitly in form_data.
