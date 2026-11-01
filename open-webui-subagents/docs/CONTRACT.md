# Shared contract (both workers MUST follow this exactly)

Ids, names and metadata shared between `tool.py`, `filter.py`, `install.py` and the tests.

| Thing | Value |
| --- | --- |
| Tool id (Workspace → Tools) | `subagents` |
| Global filter id (Functions) | `subagents_global` |
| Tool methods offered to models | `subagent`, `subagent_tasks`, `subagent_report` |
| Agent marker on a workspace model | `meta.subagent = {"enabled": true, "callable_by": [...], "fallback_models": [...]}` |
| `callable_by` semantics | absent/empty = orchestrator-only; `"any"` = anyone; otherwise agent short names (e.g. `"worker"`). Cycle rule first: an agent already in the caller's lineage is refused |
| Agent short name | model id with the `subagent-` prefix stripped (`subagent-reviewer` → `reviewer`). The tool accepts either form |
| Starter agents (installer) | `subagent-healthcheck`, `subagent-researcher`, `subagent-reviewer`, `subagent-worker` |
| Starter graph | researcher, worker, healthcheck: orchestrator-only (`[]`); reviewer: `["worker"]` |
| Result contract | an agent whose system prompt contains the literal `<result>` must end with a complete `<result>…</result>`; healthcheck uses `<result>` too |
| Child chat internal meta | `{"internal": true, "type": "subagent", "parent_chat_id", "parent_message_id", "delegation_id": "<run id>", "mode": "background", "subagent_run": {...}}` |
| Parent chat index (panel data) | `chat.meta.subagent_runs = {"<run id>": {"chat": "<child chat id>", "status", "agent", "started_at", "finished_at", "note"}}` — `note` is one line ≤ 160 chars, never the answer. An older chat may hold the bare `"<run id>": "<child chat id>"` string form; both are read, new writes use the dict. Every write keeps at most the newest 200 entries; a terminal entry stays after the briefing, because the panel reads it |
| Meta-only DB access | `chat_meta` / `chat_metas` / `update_chat_meta` name only the `id, user_id, meta` COLUMNS (`chat_metas` chunks ids by 500; `update_chat_meta` locks the row and writes the `meta` column). `Chats.get_chat_by_id` — the full JSON blob plus its Pydantic validation — is for chat *history* only |
| Transcript reads | answers and health-check excerpts come from the `chat_message` side table (`recent_assistant_texts` / `recent_transcript`, `order_by(created_at desc).limit(n)`, oldest-first out); the full-chat read is the fallback when the side table has no rows |
| Panel polling | exactly ONE request per refresh tick: `GET /api/v1/chats/<parent_chat_id>`. A child chat is never polled — its blob is the multi-MB document |

| Run id | `sub-` + 4 lowercase hex |
| Built-in disable | GET `/api/v1/configs/subagents`, set `ENABLE_SUBAGENTS=false`, POST the full object back |


Performance numbers behind these choices (production-shaped DB, Open WebUI 0.12.5, single worker):
`Chats.get_chat_by_id` on the 7.6 MB child 429 ms; `chat_meta` on the same row 1.4 ms; 51-run
`chat_metas` batch 15.5 ms against 51 full reads 146 ms; `SELECT meta … FOR UPDATE` 7.7 ms against
`SELECT * … FOR UPDATE` 243.6 ms; `Models.get_all_models()` (289 rows) 179 ms, so the agent roster is
cached per process for 30 s and force-refreshed when an id misses. A 4-way fan-out of child polls from
the browser went 1.8 s → 2.6 s per request (was 23.6 s once runs were live), and the panel's own
request load went 1 request/3 s/panel to 1 request/8 s/chat.

Model preset payload (POST `/api/v1/models/create`, update via `/api/v1/models/model/update`, delete via
`/api/v1/models/model/delete` `{"id"}`, list via GET `/api/v1/models/all`; verified for 0.12.3 in
`.ref/owui/backend/open_webui/routers/models.py`):

```json
{"id": "subagent-reviewer", "base_model_id": "qwen3.8-27b", "name": "Subagent: reviewer",
 "meta": {"description": "...", "toolIds": ["subagents"], "skillIds": [], "filterIds": [],
          "subagent": {"enabled": true, "callable_by": ["worker"], "fallback_models": []},
          "tags": [{"name": "subagent"}]},
 "params": {"system": "<agent system prompt>", "function_calling": "native"},
 "access_grants": [], "is_active": true}
```
