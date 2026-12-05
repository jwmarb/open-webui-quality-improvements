# Implementation plan (from planner sub-e375; binding unless a spike disproves an assumption)

## Goal
Build an installable Open WebUI 0.12.3 extension that replaces the built-in subagent delegation tool with persistent, background, nestable workspace-model agents, parent wake briefings, lifecycle controls, recovery behavior, and a live inline viewer.

## Assumptions
- **Agent marker:** use structured workspace-model metadata, not tags:
  ```json
  {
    "subagent": {
      "enabled": true,
      "callable_by": ["orchestrator"],
      "fallback_models": ["qwen3.8-27b"]
    }
  }
  ```
  `meta.subagent.enabled` is an unambiguous machine-readable discriminator; `callable_by` and `fallback_models` remain typed configuration rather than overloading user-facing tags. Absence of `callable_by` means orchestrator-only; `any` makes it public.
- Workspace model IDs will be `subagent-healthcheck`, `subagent-researcher`, `subagent-reviewer`, and `subagent-worker`; the tool accepts either that ID or the corresponding short name.
- Starter delegation graph: `researcher` and `worker` are orchestrator-only; `reviewer` is callable by `worker`; `healthcheck` is orchestrator-only and may additionally be spawned internally by the runtime with the callable check bypassed but the cycle check retained.
- The installer's `--base-model` defaults to `qwen3.8-27b`, matching the documented local environment; `--fallback-model` may be repeated and defaults to no additional model.
- Run state is persisted in the child chat's `meta.subagent_run`; the parent chat's `meta.subagent_runs` contains only the ordered child-chat/run-ID index needed for ownership checks and viewer refresh. The child record is authoritative.
- Process-local task maps are acceleration and control state only. After restart, a persisted `running` record with no registered live task is classified as orphaned/failed while retaining its child chat and transcript.
- The single-file Open WebUI tool constraint is satisfied by defining pure dataclasses, predicates, transition functions, renderers, and a thin effectful runtime in `tool.py`; tests import these definitions without starting Open WebUI.
- Open WebUI’s `stop_item_tasks(redis, child_chat_id)` is the cancellation primitive; no attempt will be made to cancel an arbitrary bare `asyncio.Task` without also using the Open WebUI task registry.
- The extension remains pinned to Open WebUI `0.12.3`. Every assumption in Plan step 1 must be proven against the running server before dependent implementation proceeds.

## Plan
1. `docs/PROGRESS.md` → **“Open WebUI 0.12.3 compatibility spikes”** — create a reproducible spike matrix before implementing runtime behavior. Use a temporary minimal Tool and Filter installed through the existing API, then record source location, live result, and captured response shape for each assumption:
   - A database-installed Tool can import `open_webui.models.chats.Chats`, `ChatForm`, `ChatMessages`, `open_webui.tasks.create_task`, `stop_item_tasks`, `has_active_tasks`, `open_webui.utils.subagents._build_request`, and `process_pending_internal_messages`.
   - The exact injected Tool arguments available on ordinary and internal requests: `__request__`, `__user__`, `__metadata__`, `__chat_id__`, `__message_id__`, and `__event_emitter__`.
   - A global Filter’s `inlet` runs, or does not run, for a request with `request.state.internal=True`; capture its input body and whether `tool_ids`, `skill_ids`, and `filter_ids` survive. Runtime correctness must not depend on a positive result because child `form_data` will carry these IDs explicitly.
   - A normal, non-builtin Tool named in an internal child request’s `tool_ids` remains available even though `get_builtin_tools()` suppresses `delegate_task` for `request.state.internal`.
   - `CHAT_COMPLETION_HANDLER` invoked with an internal request returns only after the child turn completes, and determine the exact return/result shape.
   - Determine where the backend records `finish_reason`/length termination in the persisted assistant message and/or handler result; record fixtures for normal stop, length stop, provider error, abort, and tool call.
   - Calling `process_pending_internal_messages()` from a Tool-created background task after inserting a pending internal parent message starts the parent follow-up when idle and waits while the parent has an active task.
   - Confirm that pending messages with the same `parentId` and model coalesce into one parent turn.
   - Confirm that the owner can fetch an internal child with `GET /api/v1/chats/<child_chat_id>`, that `/c/<child_chat_id>` opens it, and that another user cannot fetch it.
   - Confirm the exact workspace-model create/update/list/delete endpoints and payload keys for `meta`, `params`, `toolIds`, `skillIds`, `filterIds`, and system prompt.
   - Confirm the exact Tool/Filter create/update/delete endpoints, global-filter metadata fields, and ID behavior used by `deprecated/open-webui-inline-visualizer/install.py`.
   - Confirm `POST /api/v1/configs/subagents` accepts the complete object returned by `GET /api/v1/configs/subagents` with only `ENABLE_SUBAGENTS` changed.
   - Confirm the chat transaction needed to update both `Chat.chat.history` and `ChatMessages`, including whether calling `Chats._chat_transaction` from dynamically loaded Tool code is safe under SQLite.
   - Confirm that `create_task(redis, coroutine, id=child_chat_id)` registers a task discoverable by `has_active_tasks` and stoppable by `stop_item_tasks`.
   - Confirm that an `embeds` event emitted by this Tool renders under native tool calling and identify whether its iframe receives `allow-same-origin`; record snapshot fallback behavior when it does not.
   - Reuse the documented local server (`http://localhost:3111`), conda interpreter, and real `qwen3.8-27b` model. Do not continue to steps 4–8 if imports, normal tools on internal requests, child completion observation, or idle wake fails; instead document the blocker and the smallest compatible adapter.
   - **Verify:**  
     `OPENWEBUI_URL=http://localhost:3111 /home/joseph/.conda/envs/owui/bin/python tests/compatibility_spike.py`  
     Expected: every required row prints `PASS`; optional filter/same-origin rows may print a documented `LIMITATION`, never `UNKNOWN`.

2. `tests/compatibility_spike.py` → `CompatibilityProbe`, `probe_internal_imports`, `probe_internal_filter`, `probe_internal_tool`, `probe_completion_shape`, `probe_parent_wake`, `probe_task_control`, `probe_internal_chat_access`, and `probe_embed_sandbox` — create the opt-in live-server probe used by step 1. Copy the sibling installer’s `.env`, JWT/API-key/password, CA-bundle, and `--insecure` conventions; create uniquely prefixed temporary Tool/Filter/model/chat objects and remove them in `finally`. Redact credentials and message content from recorded diagnostics.
   - **Verify:**  
     `/home/joseph/.conda/envs/owui/bin/python -m py_compile tests/compatibility_spike.py && OPENWEBUI_URL=http://localhost:3111 /home/joseph/.conda/envs/owui/bin/python tests/compatibility_spike.py`  
     Expected: syntax check succeeds and the live matrix matches `docs/PROGRESS.md`.

3. `tests/test_tool_logic.py` → `load_tool_module`, run-ID, agent metadata, lineage, fallback, answer-gate, salvage, transition, ledger, briefing, health-check, ownership, and viewer tests — write the pure-logic regression suite before `tool.py`. Pin these contracts:
   - Run IDs match `sub-[0-9a-f]{4}` and collision retry checks both the parent index and live registry.
   - Only `meta.subagent.enabled is True` marks an agent; malformed metadata is rejected without crashing.
   - Cycle rejection runs before `callable_by`; empty lineage can call all marked agents; absent/empty `callable_by` is orchestrator-only; `any` and direct-caller names work.
   - Explicit `model` produces a singleton fallback chain; otherwise primary then deduplicated fallbacks; malformed, empty, and self-router-like entries are rejected.
   - Visible answer extraction ignores reasoning; `<result>` in the preset system prompt requires a complete ordered element.
   - One missing-answer nudge is issued; the following clean completion may terminate even if still nonconforming.
   - Length completion continues at most three times; a complete answer prevents another continuation.
   - Salvage order is strict answer → done-call string argument (prefer `message`) → substantial earlier/terminal visible text of at least 400 characters → any visible text; labels are respectively absent, `done-arguments`, `truncated-answer`/`earlier-message`, and `non-conforming`.
   - Legal transitions are `running → done|failed|cancelled` and recent `failed → done` on new completion evidence; cancellation persists before stop; launch failure and restart orphan retain evidence.
   - Sliding notice coalescing uses 1,200 ms; liveness uses 60 seconds; degraded release is retried at most three times; terminal-result cache entries retire when briefed.
   - An unanswered target is deferred behind exactly one health check; a health check is never health-checked; the check and target release in one briefing even when the check fails or is cancelled.
   - Ownership requires both user ID and parent chat ID for status/result/list/message/interrupt/cancel; a foreign or unindexed child ID is rejected.
   - `max_output` truncates only briefing/view copies to 30,000 characters and leaves the child transcript intact.
   - Viewer HTML escapes all stored/model text, emits only same-origin API requests, includes status/agent/elapsed/reports/preview and `/c/<child_chat_id>`, and remains useful without JavaScript refresh.
   - **Verify:**  
     `python tests/test_tool_logic.py`  
     Expected before step 4: failures identify missing `tool.py` interfaces rather than test syntax errors.

4. `tool.py` → constants and pure section: `RunStatus`, `RunRecord`, `AgentDefinition`, `RunResult`, `Notice`, `make_run_id`, `parse_agent_definition`, `parse_lineage`, `lineage_rejection`, `fallback_chain`, `visible_text_of`, `requires_result_block`, `qualifies_as_answer`, `qualifies_as_salvage`, `extract_run_result`, `transition_run`, `coalesce_notices`, `render_run_block`, `render_briefing`, and `render_viewer_html` — implement the side-effect-free contract first.
   - Use constants ported from pi/built-in behavior: `NOTICE_COALESCE_MS=1200`, `LIVENESS_TICK_SECONDS=60`, `SUBSTANTIAL_ANSWER_CHARS=400`, `MAX_CONTINUATIONS=3`, `MAX_ANSWER_NUDGES=1`, `MAX_DEGRADED_RELEASE_ATTEMPTS=3`, defaults `max_concurrent=20`, `max_iterations=30`, and `max_output=30000`.
   - Represent persisted lineage as an ordered list of workspace-model IDs in `meta.subagent_run.lineage`; never accept lineage supplied as a model argument.
   - Keep full answers in child history; apply `max_output` only when rendering tool returns, briefings, and panel previews.
   - Render the viewer as self-contained escaped HTML. Embed initial run JSON for snapshot mode; when same-origin is available, read the bearer token from the same mechanism confirmed in step 1, periodically fetch the parent index and each child chat, update elapsed/status/reports/preview, and stop refreshing terminal-only panels. Links must use `target="_top"` and `/c/<child_chat_id>`.
   - **Verify:**  
     `python tests/test_tool_logic.py`  
     Expected: all pure-logic tests pass.

5. `tests/test_tool_runtime.py` → `FakeChats`, `FakeTaskRegistry`, `FakeCompletionHandler`, `FakeEmitter`, `FakeClock`, and runtime tests — add dependency-injected tests for the effectful seams before implementing them. Assert:
   - Spawn validates owner/parent/agent/caps before creating state.
   - Child chat `internal_meta` contains `internal=True`, `type="subagent"`, run ID, agent ID, parent chat/message IDs, owner ID, lineage, status, timestamps, fallback chain, inbox, reports, continuation/nudge counters, and copied wake context.
   - Parent `meta.subagent_runs` is updated atomically and idempotently.
   - Child `form_data` explicitly contains the agent preset’s `toolIds`, `skillIds`, and `filterIds`, including this Tool and global Filter, even if internal filter execution is absent.
   - `request.state.internal=True` is used for every child completion, including message, interrupt replacement, nudge, continuation, and fallback turns.
   - Provider failure retries the same turn on each fallback model without duplicating the user message; final failure preserves the transcript/error.
   - Inbox `message` queues during a completion and becomes the next child user turn afterward.
   - `interrupt` reconciles first, calls `stop_item_tasks`, waits at most 30 seconds for `has_active_tasks` to become false, then starts one replacement turn; `cancel` marks terminal before stopping.
   - Reports append to the child record and create a parent pending message but do not end the child.
   - Spawn/completion/report/cancel/health-check notices use one ledger, coalesce, and call the wake helper only after the parent becomes idle.
   - The liveness tick marks a post-restart `running` record with no live task failed/orphaned, detects a live run with no persisted activity beyond the configured stall threshold, spawns at most one health check, and does not recursively check `healthcheck`.
   - **Verify:**  
     `python tests/test_tool_runtime.py`  
     Expected before steps 6–8: failures identify missing runtime interfaces.

6. `tool.py` → `OpenWebUIEffects` and `SubagentRuntime` — implement persistence and Open WebUI adapters using only seams proven in step 1:
   - `OpenWebUIEffects.load_agents()` lists workspace models and parses only `meta.subagent.enabled=True`.
   - `load_run`, `save_run`, `index_run`, and `owned_runs` use `Chats._chat_transaction` and the child/parent metadata layouts from step 4; every mutating action rechecks child `user_id`, `parent_chat_id`, and parent index membership.
   - `create_child_chat()` mirrors `open_webui.utils.subagents.delegate()` by creating initial user/assistant history plus `internal_meta`, while substituting the selected agent’s base model and system prompt.
   - `build_child_form_data()` composes the preset system prompt, task/context/files, and explicitly copied `toolIds`, `skillIds`, `filterIds`, params, features, variables, and attached permitted files. Reject requested `file_ids` that are not present in the caller metadata.
   - `run_completion_turn()` creates an internal request, sets `max_tool_call_iterations`, invokes `CHAT_COMPLETION_HANDLER`, then reads the authoritative assistant message and the finish/error shape confirmed by the spike.
   - `stop_child()` and `wait_child_idle()` wrap `stop_item_tasks` and `has_active_tasks`; the latter uses a monotonic 30-second bound.
   - `append_parent_notice()` mirrors the built-in pending-message transaction and `ChatMessages.upsert_message`, preserving a common `parentId`/model so sibling notices coalesce.
   - `wake_parent_if_idle()` invokes `process_pending_internal_messages` with the parent’s persisted model/tool/skill/filter/chat context; failures retain the pending message for Open WebUI’s post-completion wake or the next liveness tick.
   - **Verify:**  
     `python tests/test_tool_runtime.py`  
     Expected: persistence, ownership, request-building, task-control, and wake-adapter tests pass.

7. `tool.py` → `SubagentRuntime.spawn`, `_run_background`, `_drive_turns`, `_finish_run`, `_release_notice`, `_spawn_healthcheck`, `_liveness_tick`, and module-level runtime registry — implement the lifecycle:
   - Reserve concurrency before chat creation and register the child with `create_task(redis, ..., id=child_chat_id)`; return `sub-xxxx` and `/c/<child_chat_id>` immediately.
   - Track process-local tasks by `(user_id, parent_chat_id, run_id)` and start exactly one module-level 60-second liveness task lazily; guard against overlapping ticks.
   - Iterate at most `max_iterations` across ordinary turns, queued inbox turns, answer nudge, continuation, and interrupt replacement turns.
   - On backend/provider error, advance through the persisted fallback chain; do not discard earlier messages or reset iteration accounting.
   - After each completion, read finish reason and visible text. Continue length stops at most three times; otherwise apply the answer gate, issue one nudge, then finish and salvage.
   - Persist result status before publishing notices. Terminal messages retain result text, stop reason, salvage label, reports, error, and timestamps.
   - A stall or ended-without-answer target spawns `healthcheck` with a bounded transcript excerpt and target metadata pasted into its task; defer the target briefing until the health check reaches any terminal state. Record the health-check child ID on the target before launching to enforce one check per target.
   - On restart, the first tick treats persisted `running` records absent from the live registry as orphaned failures with evidence retained, then releases them through the same health-check/briefing path.
   - **Verify:**  
     `python tests/test_tool_logic.py && python tests/test_tool_runtime.py`  
     Expected: both suites pass with no live Open WebUI dependency.

8. `tool.py` → `Tools.Valves`, `Tools.subagent`, `Tools.subagent_tasks`, and `Tools.subagent_report` — expose the Open WebUI Tool surface:
   - `Valves` includes `max_concurrent=20`, `max_iterations=30`, `max_output=30000`, `liveness_seconds=60`, `stall_seconds=300`, `interrupt_timeout_seconds=30`, and `panel_refresh_seconds=3`.
   - `subagent(agent, task, context=None, file_ids=None, model=None, ...)` validates caller metadata, lineage, agent marker, callable graph, cap, and fallback chain; emits the viewer immediately with `__event_emitter__({"type":"embeds","data":{"embeds":[html]}})` and returns structured dispatched status, run ID, child chat ID, and open-session link without awaiting completion.
   - `subagent_tasks(action, ids=None, text=None, ...)` implements `status`, `result`, `list`, `cancel`, `message`, `interrupt`, and `view`. Require `text` for message/interrupt; allow `list`/`view` without IDs; reject empty IDs for other actions; apply ownership checks to every resolved ID.
   - `view` and spawn emit the same panel through a shared `_deliver_viewer`; if no emitter is present, return an inline `HTMLResponse` plus textual context following the sibling visualizer convention.
   - `subagent_report(message, ...)` is child-only by runtime enforcement: require an internal child chat whose authoritative `meta.subagent_run` identifies the current user/chat/run. Parent calls return a clear refusal. Append the report, persist activity, queue a parent notice, and continue the child.
   - Tool descriptions explicitly tell models not to poll and that completions/reports wake the parent automatically.
   - **Verify:**  
     `python tests/test_tool_logic.py && python tests/test_tool_runtime.py`  
     Expected: all tests pass, including method signatures and emitted event shapes.

9. `filter.py` → `Filter.Valves` and `Filter.inlet` — implement a global filter following the sibling extension:
   - Valves: `enabled=True`, `tool_ids="open_webui_subagents"`, and optional comma-separated `only_models`/`exclude_models`.
   - Merge rather than replace `body["tool_ids"]`, preserving order and deduplicating.
   - Do not rely on the inlet for internal child requests; `tool.py:build_child_form_data` explicitly adds the Tool ID. If the step-1 spike proves internal inlets run, retain and test that behavior as defense in depth.
   - Keep the filter free of Open WebUI-internal imports so it can be unit-tested directly.
   - **Verify:**  
     `python tests/test_filter.py`  
     Expected: ordinary, missing-list, duplicate, disabled, model-selection, malformed-body, and spike-confirmed internal cases pass.

10. `tests/test_filter.py` → `test_inlet_*` — cover global injection, deduplication, disabled mode, include/exclude model gates, preservation of unrelated fields, and the internal-request behavior established in `docs/PROGRESS.md`.
    - **Verify:**  
      `python tests/test_filter.py`  
      Expected: all filter assertions pass.

11. `install.py` → `Api`, `load_dotenv`, `choose_credential`, `identify`, `upsert_tool`, `upsert_filter`, `build_agent_models`, `upsert_agent_model`, `set_builtin_subagents`, `uninstall`, and `main` — port the sibling installer’s authentication/TLS/idempotency conventions and adapt the resources:
    - Support `--base-url`, `--token`, `--email`, `--password`, `.env` aliases, `--ca-bundle`, `--insecure`, and admin verification for JWT/API keys.
    - Install/update Tool ID `open_webui_subagents` from `tool.py` and global Filter ID `open_webui_subagents_global` from `filter.py`, merging server-owned metadata/grants instead of overwriting them.
    - `build_agent_models()` creates the four marked presets with the selected base model, system prompts, explicit Tool/Filter IDs, and structured metadata:
      - `healthcheck`: diagnosis-only, no manual child spawning in its prompt, `callable_by=["orchestrator"]`.
      - `researcher`: read/research-oriented, orchestrator-only.
      - `reviewer`: independent review, `callable_by=["worker"]`.
      - `worker`: implementation/general work, orchestrator-only, instructed to delegate final review to `reviewer`.
    - All prompts require a final visible `<result>…</result>` except where deliberately documented otherwise.
    - Preserve existing user edits outside installer-owned metadata/prompt/tool/skill/filter fields; print a diff-style summary of created/updated/unchanged resources.
    - Unless `--keep-builtin` is set, GET the complete subagent config, change only `ENABLE_SUBAGENTS` to `false`, and POST it back.
    - `--uninstall` removes the four installer-owned models, Filter, and Tool idempotently. It must not re-enable the built-in automatically; print the command needed with `--keep-builtin`/UI because the installer cannot know the administrator’s prior preference.
    - **Verify:**  
      `python tests/test_install.py`  
      Expected: credential precedence, TLS, payload preservation, model marker/graph, idempotency, built-in config preservation, keep-builtin, and uninstall tests pass.

12. `tests/test_install.py` → fake HTTP server and installer tests — adapt the sibling’s plain-Python installer suite. Assert exact payloads for Tool, global Filter, all four workspace models, explicit `toolIds`/`filterIds`, metadata marker and callable graph, configurable base/fallback models, complete config preservation, repeated installation, partial existing installation, uninstall of missing resources, `.env` precedence, JWT/API key behavior, CA bundle, and `--insecure`.
    - **Verify:**  
      `python tests/test_install.py`  
      Expected: all installer assertions pass without a live server.

13. `tests/test_integration.py` → `OpenWebUIClient`, `wait_for`, `test_real_subagent_round_trip`, and `main` — add an opt-in live test against `http://localhost:3111` and the real model:
    - Authenticate using the same environment/JWT/API-key rules as the installer.
    - Verify installed resource IDs and that built-in subagents are disabled unless `--keep-builtin` was requested.
    - Create a parent chat and send a deterministic prompt requiring the parent model to call `subagent(agent="researcher", ...)` and then end its turn rather than polling.
    - Poll only from the test harness: discover the child run from the parent index, assert its child chat is internal, owned by the same user, uses the configured agent preset, and received explicit Tool/Filter IDs.
    - Wait for the child to become terminal and for one internal subagent briefing to land in the parent; assert it names the run ID, includes the child result or salvage label, and triggers a parent assistant follow-up.
    - Fetch the child via the authenticated chat API, assert the final assistant text is visible and the open-session URL is `/c/<child_chat_id>`.
    - Exercise `subagent_tasks(action="view")` in a second parent turn and assert an `embeds` event or persisted embed payload contains the child link.
    - Use bounded timeouts, print parent/child IDs on failure, and never delete failed chats so they remain diagnostic evidence; optionally clean successful chats with `--cleanup`.
    - **Verify:**  
      `OPENWEBUI_URL=http://localhost:3111 OPENWEBUI_MODEL=qwen3.8-27b /home/joseph/.conda/envs/owui/bin/python tests/test_integration.py`  
      Expected: one real child is spawned, its briefing wakes the parent, and its internal chat is readable by the owner.

14. `run_tests.sh` → test runner — follow the sibling script’s plain-Python convention:
    - Run `py_compile` on `tool.py`, `filter.py`, `install.py`, and every test.
    - Run `test_tool_logic.py`, `test_tool_runtime.py`, `test_filter.py`, and `test_install.py` by default.
    - Run `compatibility_spike.py` and `test_integration.py` only when `RUN_LIVE_TESTS=1`, using the documented conda interpreter when present.
    - Exit on the first failure and print each command before running it.
    - **Verify:**  
      `bash run_tests.sh`  
      Expected: all offline suites pass; `RUN_LIVE_TESTS=1 bash run_tests.sh` additionally passes compatibility and real-model integration.

15. `README.md` → complete house-style documentation — mirror the sibling README’s centered project name/subtitle and emoji-tagged sections. Document architecture, installation, credentials/TLS, agent marker schema, starter agents and callable graph, valves, all Tool actions, child report behavior, nesting, fallback semantics, viewer behavior, ownership boundary, testing commands, uninstall, and troubleshooting.
    - Explicitly document known platform differences from `docs/DESIGN.md`: parent briefings cannot interrupt a mid-turn parent; live refresh needs iframe same-origin; snapshot/open-session still work without it; Open WebUI internals are pinned to 0.12.3; child requests pass preset Tool/Skill/Filter IDs explicitly.
    - State that internal child chats remain readable by their owner and are deleted by Open WebUI’s parent-chat cascade.
    - Include the local non-Docker development commands and llama-swap model facts from the sibling progress document without presenting them as universal deployment requirements.
    - **Verify:**  
      `grep -q "0.12.3" README.md && grep -q "callable_by" README.md && grep -q -- "--keep-builtin" README.md && grep -q "/c/<child_chat_id>" README.md`  
      Expected: all required compatibility, lineage, installer, and viewer topics are present.

16. `docs/PROGRESS.md` → **implementation status, compatibility evidence, test evidence, and upgrade checklist** — retain the step-1 measurements, then record installed resource IDs, local environment facts, deviations discovered during implementation, final offline/live command outputs, and an Open WebUI-upgrade revalidation checklist covering imports, filter execution, internal Tool visibility, completion result/finish reason, wake behavior, task control, model payloads, chat access, and iframe sandbox.
    - **Verify:**  
      `grep -q "Compatibility spikes" docs/PROGRESS.md && grep -q "CHAT_COMPLETION_HANDLER" docs/PROGRESS.md && grep -q "process_pending_internal_messages" docs/PROGRESS.md && grep -q "Upgrade checklist" docs/PROGRESS.md`  
      Expected: all internal dependencies have recorded evidence and a future recheck instruction.

17. Repository-wide verification — install idempotently into the live server, rerun all tests, inspect one child session in the UI, and verify uninstall in a final nonproduction pass:
    - **Verify:**  
      ```bash
      bash run_tests.sh
      /home/joseph/.conda/envs/owui/bin/python install.py \
        --base-url http://localhost:3111 \
        --base-model qwen3.8-27b
      /home/joseph/.conda/envs/owui/bin/python install.py \
        --base-url http://localhost:3111 \
        --base-model qwen3.8-27b
      RUN_LIVE_TESTS=1 OPENWEBUI_URL=http://localhost:3111 \
        OPENWEBUI_MODEL=qwen3.8-27b bash run_tests.sh
      ```
      Expected: first install reports created/updated resources, second reports all resources unchanged, offline and live suites pass, the inline panel opens the child session, and no built-in `delegate_task` is offered.
    - Independently verify uninstall against a disposable/local installation:
      `/home/joseph/.conda/envs/owui/bin/python install.py --base-url http://localhost:3111 --uninstall`
      Expected: installer-owned resources are absent, repeated uninstall succeeds, and unrelated models/tools/filters/config fields remain unchanged.

## New Files
- `tool.py` — single-file Open WebUI Tool containing separable pure domain logic, Open WebUI effects, lifecycle runtime, Tool methods, and viewer renderer.
- `filter.py` — global Tool-ID injection filter.
- `install.py` — idempotent authenticated installer/uninstaller for Tool, Filter, agent presets, and built-in configuration.
- `tests/compatibility_spike.py` — live Open WebUI 0.12.3 internal-seam probes.
- `tests/test_tool_logic.py` — pure lineage, answer, salvage, transition, ledger, rendering, and cap tests.
- `tests/test_tool_runtime.py` — dependency-injected persistence, completion, task-control, wake, health-check, and liveness tests.
- `tests/test_filter.py` — global Filter behavior tests.
- `tests/test_install.py` — installer/API payload and idempotency tests.
- `tests/test_integration.py` — live real-model end-to-end subagent test.
- `run_tests.sh` — offline and opt-in live test runner.
- `README.md` — user/admin/developer documentation.
- `docs/PROGRESS.md` — compatibility measurements, implementation evidence, and upgrade checklist.

## Verification
The primary offline gate is:

```bash
bash run_tests.sh
```

The pinned Open WebUI 0.12.3 real-server gate is:

```bash
RUN_LIVE_TESTS=1 \
OPENWEBUI_URL=http://localhost:3111 \
OPENWEBUI_MODEL=qwen3.8-27b \
bash run_tests.sh
```

The live gate must prove all of the following rather than merely receiving HTTP 200 responses:

1. The parent is offered this Tool and not built-in `delegate_task`.
2. The parent spawns a background `researcher` and receives an immediate `sub-xxxx` ID.
3. The child is an internal owner-readable chat and receives explicit preset Tool/Skill/Filter IDs.
4. The child can use the normal Tool for nested delegation despite its internal request.
5. Completion is observed with the recorded finish reason, passes or is honestly salvaged by the answer gate, and wakes the idle parent through one pending internal briefing.
6. The parent briefing contains the run/result and a follow-up assistant response is generated.
7. The rich panel lists the run and links to `/c/<child_chat_id>`.
8. Reinstallation is unchanged and uninstall removes only installer-owned resources.

### Recommended parallel execution
- Step 1 must run first; step 2 is its harness and should be owned by the same worker.
- After step 1, steps 3–4 (pure Tool logic) and steps 9–10 (Filter) can run in parallel.
- After the compatibility matrix is fixed, steps 5–8 must remain sequential because runtime effects, lifecycle, and Tool methods share interfaces and one `tool.py`.
- Steps 11–12 (installer) can run in parallel with steps 5–8 after step 1 has confirmed endpoint/payload shapes.
- Step 13 depends on steps 6–12 and cannot be parallelized earlier.
- Steps 14–16 can be split among documentation/test-runner workers only after the public interfaces and live behavior stabilize.
- Step 17 is the final serial acceptance gate.

## Risks
- Dynamically loaded Tool code may be sandboxed or loaded outside the backend import path. This is a release blocker unless step 1 identifies a supported adapter with equivalent access.
- Internal requests may skip global filters. Child correctness therefore depends on explicit `tool_ids`, `skill_ids`, and `filter_ids` in every internally generated `form_data`.
- `CHAT_COMPLETION_HANDLER` result and persisted finish-reason shapes are internal APIs and may differ by provider. The captured 0.12.3 fixtures must drive parsing; unknown shapes must fail conservatively and preserve evidence.
- A Tool background task calling `process_pending_internal_messages` may encounter request-lifetime or cancellation-scope constraints. Pending messages must remain durable so Open WebUI’s normal post-completion path or liveness tick can retry.
- Module-level registries are per backend process. Redis/Open WebUI task APIs and persisted child metadata must remain authoritative for cancellation and restart recovery; multi-worker behavior must be included in the compatibility evidence.
- Parent and child chat metadata updates are separate transactions, so a crash can leave a child without a parent index entry. The spawn path must index before launch and the liveness/reconciliation path must repair only records whose user and parent ownership both match.
- Same-origin iframe access may be disabled. The panel must remain a safe snapshot with functioning open-session links rather than treating live refresh as mandatory.
- A child Tool exposes all methods in one Open WebUI Tool definition, so “child-only” reporting is enforced at execution time rather than schema visibility time.
- Disabling the built-in changes global behavior for the installation. `--keep-builtin` is the explicit opt-out, and uninstall deliberately does not guess whether to re-enable it.
- Internal Open WebUI APIs have no compatibility guarantee. Any upgrade beyond 0.12.3 requires rerunning `tests/compatibility_spike.py` before installation.
