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
| Run id | `sub-` + 4 lowercase hex |
| Built-in disable | GET `/api/v1/configs/subagents`, set `ENABLE_SUBAGENTS=false`, POST the full object back |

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
