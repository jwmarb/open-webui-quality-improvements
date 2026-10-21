# Open WebUI Subagents — progress and durable facts

## Environment (verified 2026-10-19)

- Dev server: Open WebUI **0.12.3**, `docs/dev-server.sh` → `http://localhost:3112`,
  `DATA_DIR=./.owui-data` (gitignored), log `/tmp/owui_subagents.log`. Separate from the
  visualizer's server on :3111 so experiments don't touch its data.
- Accounts on :3112: `admin@example.com` / `sub-admin` (admin), `bob@example.com` / `sub-bob` (user).
- Backend: llama-swap at `eagle.lan:8080`, model `qwen3.8-27b` (native tool calling works).
- No Docker, so the `verifier` agent can't run here; runtime evidence comes from the live suites.

## Compatibility spikes (Open WebUI 0.12.3) — `tests/spike/`

Driven by `tests/spike/drive.py` + `/tmp/spike{2,3,4}.py` against :3112 with the real model.

| # | Assumption | Result | Evidence |
| --- | --- | --- | --- |
| 1 | DB-installed Tool can import `Chats`, `ChatForm`, `ChatMessages`, `create_task`, `stop_item_tasks`, `has_active_tasks`, `utils.subagents._build_request`, `process_pending_internal_messages` | **PASS** | `imports: ok` in both parent and internal child |
| 2 | Injected args `__request__ __user__ __metadata__ __chat_id__ __message_id__ __event_emitter__` | **PASS** | present in parent and child; `__metadata__.internal` is `True` in child, `request.state.internal` `None` in parent |
| 3 | A normal (non-builtin) Tool listed in `tool_ids` is offered to an internal child | **PASS** | child called `spike_env` (internal=true) → nesting is possible |
| 4 | Global filter `inlet` runs for internal child requests | **PASS** | filter log has `internal: true` entries for child chats; `tool_ids` survive |
| 5 | `CHAT_COMPLETION_HANDLER(internal req)` returns only after the child turn ends | **PASS** | returns `{"status":true,"task_ids":[],"chat_id":…,"results":[null]}` after the turn; the message is then `done:true` |
| 6 | `finish_reason` observable | **PARTIAL** | NOT persisted on the message (`finish_reason` absent in DB). Only visible to **filter `outlet`** (`messages[-1].finish_reason == "length"` measured). → the global filter's outlet must record it for subagent chats |
| 7 | Background child + pending notice + `process_pending_internal_messages` wakes an idle parent | **PASS** | parent got a follow-up assistant turn quoting the child result |
| 8 | Notice posted while the parent is still mid-turn (`status: pending`) is picked up by OWUI's post-completion wake | **PASS** | `wake-deferred` then follow-up generated |
| 9 | Sibling notices coalesce into one parent turn | **NO (as used)** | two siblings 5 ms apart → two separate wake turns. The first wake already ran before the second notice landed. → we must coalesce ourselves (debounce, like pi's 1.2 s ledger) before calling the wake |
| 10 | Owner can `GET /api/v1/chats/<child>`; other user cannot; child hidden from sidebar list | **PASS** | owner 200 with internal meta; bob 401; not in `/api/v1/chats/?page=1` |
| 11 | `create_task(redis, coro, id=child_chat_id)` is visible to `has_active_tasks` and stoppable by `stop_item_tasks` | **PASS** | before=true, after=false; the child coroutine receives `CancelledError`; partial content stays (`done:true`, 13 KB) |
| 12 | `Chats._chat_transaction` from Tool code under SQLite | **PASS, with a trap** | it only persists if `parent.chat` is assigned a **new deep-copied** object; a shallow `dict(parent.chat)` mutates the loaded JSON in place and SQLAlchemy writes nothing (the notice row lands in `chat_message` but not in history → invisible). Deepcopy, as the built-in does |
| 13 | Reasoning-only completion (`max_tokens` hit during thinking) | measured | `content: ""`, output `["reasoning"]` → the answer gate must treat this as no answer |
| 14 | Built-in config endpoint | **PASS** | `GET /api/v1/configs/subagents` returns all 7 keys; fresh instance has `ENABLE_SUBAGENTS:false` |

Not yet measured (do during implementation): `embeds` from a child-spawning tool rendering under native
tool calling (the visualizer already proved `embeds` events render), and iframe same-origin token access
for the live panel (`localStorage.token` from `parent` when same-origin is enabled).

## Decisions taken from the spikes

- Child completions run through `CHAT_COMPLETION_HANDLER` with `_build_request(..., internal=True)`, which awaits the turn.
- Pass `tool_ids` / `skill_ids` / `filter_ids` explicitly in the child `form_data` (the inlet also runs, so the global filter is a second layer of defense).
- The **global filter's outlet** records `finish_reason` for internal subagent chats into a process-local map keyed by `(chat_id, message_id)` (same process as the tool), which the tool reads after the handler returns. Missing → treated as unknown (no continuation unless an unterminated `<result>` shows truncation).
- Notices are coalesced by a per-parent debounce (1.2 s) and written as one pending message per batch.
- Every parent-history write deep-copies `chat.chat` before mutating it.

## Implementation status (2026-10-19)

| Part | State | Evidence |
| --- | --- | --- |
| `tool.py` (subagent, subagent_tasks ×7 actions, subagent_report, runtime, viewer) | done | `test_tool_logic` 99/99, `test_tool_runtime` 75/75 (mutation-checked) |
| `filter.py` (tool injection, finish_reason outlet) | done | `test_filter` 15/15 |
| `install.py` + `agents/*.md` | done (worker sub-9f76) | `test_install` 100/100; install → reinstall all unchanged on :3112 |
| Live: delegation, child session, one briefing + follow-up, fan-out, list | pass | `tests/live_smoke.py` 16/16 on `qwen3.8-27b-vllm` |
| Live: nesting (worker → reviewer), message, cancel, interrupt | pass | `tests/live_steering.py` 11/11 |
| Live: kill -9 mid-run → orphan briefed in an untouched parent | pass | `tests/live_restart.py` |
| Panel in Chromium, same-origin on/off | pass | live refresh + in-app open (on); "not live" snapshot + new-tab open (off) |

## Findings from building it (new since the spikes)

- **Open WebUI's wake rebuilds the briefing message meta.** Only `internal`, `type`, `delegation_id(s)` and
  `subagent_chat_id(s)` survive `process_pending_internal_messages`, so custom keys (`source`) vanish. Identify our
  briefings by the `[SUBAGENT BRIEFING]` header.
- **The embed sandbox has `allow-popups` but no `allow-top-navigation`**, so `target=_top` links do nothing. The panel
  opens sessions with an anchor click in the top document (same-origin on) or `target=_blank` (off).
- **Builtin tool categories default ON for a model** (`is_builtin_tool_enabled` default True). A "read-only"
  researcher created a stray note via `write_note`, so agents now declare `builtin_tools` and the installer writes
  an explicit `meta.builtinTools` map with every other category off (`subagents` always off).
- **A nested agent that delegates and ends its turn was being nudged and then finished** before its reviewer
  answered, and the reviewer's briefing went to an Open WebUI wake of the child chat that nobody read. Now the
  child's own turn loop waits for its sub-runs, and their briefing is delivered as its next turn.
- **Saving the tool re-execs the module.** A runtime object kept from older code was stale (`'Runtime' object has
  no attribute 'swept'`). The runtime is keyed by a hash of the source, and a new runtime takes over the old one's
  run/ledger/task state.
- **Restart orphans** were reconciled only when their own parent chat was queried. A once-per-process startup sweep
  (a SQL query on `meta.subagent_run.status`) now briefs them as soon as the tool is first used.
- **Backend quality varies.** The same Qwen 3.8 27B weights called the tool 2/6 (sglang) vs 6/6 (vLLM) for the same
  prompt. The sglang backend then failed to restart (`upstream command exited prematurely`), so the final live runs
  used `qwen3.8-27b-vllm`. Per the user, the target model is the **sglang `qwen3.8-27b`**: the agents on :3112
  are based on it again, and the live suites must be re-run on it once that backend is back up.

## Upgrade checklist (before installing on a newer Open WebUI)

Re-run `tests/spike/drive.py` and `./run_tests.sh --live` and confirm each row of the spike matrix still holds:
tool imports; internal requests still offer normal tools and run filter inlets; `CHAT_COMPLETION_HANDLER` still
awaits internal turns; finish_reason is still reachable in the outlet body; `process_pending_internal_messages`
still accepts the run snapshot and batches by `parentId`; `create_task`/`stop_item_tasks`/`has_active_tasks`
signatures; `Chats._chat_transaction` semantics (deepcopy rule); `meta.builtinTools` categories; the embed
sandbox attributes.

## Review round 1 (reviewer sub-f7a1) — all findings addressed

| Severity | Finding | Fix | Regression check |
| --- | --- | --- | --- |
| Critical | Stall health check finishing while its target runs marked the target briefed → its real answer was never delivered | Only *terminal* outcomes are marked briefed (`Ledger.mark_briefed`); a check re-enqueues its target only if the target is terminal | `stall: … real answer is briefed afterwards` |
| Critical | Failed wake re-posted the briefing every tick, forever | Durable post and wake are separate; only a failed post re-queues; a failed wake retries the wake alone, ≤ `MAX_WAKE_ATTEMPTS` | `wake failure: …`, `post failure: …` |
| Warning | Forked/imported chats could impersonate a run (cross-user `subagent_report`) | A run is its chat only if `child_chat_id == chat id` and owner matches; `subagent_report` re-checks the live record | `forged: …` (3) |
| Warning | Tick/orphan sweep could fail a run mid-launch or mid-interrupt | `launching` set skipped by tick and reconcile | `launch window`, `interrupt window` |
| Warning | Concurrent interrupts started two turn loops | Per-run lock around message/cancel/interrupt | `interrupts: two concurrent …` |
| Warning | Timed-out interrupt left a driverless run | Ends it as failed `interrupt-timeout`, says so, briefs it | `interrupt timeout: …` |
| Warning | Nested waiter could miss its sub-run briefing | Inbox append + event set synchronously before any await; finish re-checks the inbox | (covered by nesting + `delegate_then_wait`) |
| Warning | Health-check start failure skipped the target's briefing | Always enqueue after the attempt | `health check failure: …` |
| Warning | Hung health check held its target forever | Cancelled after `2 × stall_seconds` (cancel releases the target) | `hung check: …` |
| Warning | Other workers would fail live runs | Skip runs Open WebUI's task registry reports active; README corrected | `multi-worker: …` |
| Warning | Override/fallback models lost the agent's prompt | Prompt sent as a system message whenever the model is not the preset; assistant turns replayed as visible text only | `fallback: … given it` |
| Warning | Run-id collision with persisted runs; unbounded process state | Ids exclude the parent's index; finished+briefed runs drop tasks/effects/locks | `run ids: …`, `prune: …` |
| Warning | `--id-prefix` only half-wired | Documented: test-only installer option (not changed in tool.py) | — |
| Suggestion | Dead code, silent excepts, viewer polling forever/N+1, message not waking a waiter, doc drift | Removed `briefed`/`forget`/no-op branch; logging; viewer stops on no-token/401/404/all-terminal and caches terminal rows; `message` sets the waiter event; DESIGN.md fixed | `message: … takes a message at once` |

Proof the checks test the fixes: against the pre-fix `tool.py`, 14 of the new runtime checks fail (81/95).
After: `./run_tests.sh` all green (99/97/15/100), live smoke 15/15, steering 11/11, restart pass.

## Review round 2 (reviewer sub-f8f1)

Both round-1 Criticals and all claimed fixes verified; no deadlocks. New findings, fixed:
`wake_failures` reset on give-up (a later briefing got no retries); `_finish`'s bookkeeping after the terminal
transition runs shielded, so an interrupt/stop racing the end of a turn cannot skip the briefing; spawn holds
the run lock through its launch, so control actions wait for it (no second turn loop) and the `launching` guard
is not dropped by spawn's `finally`; interrupt re-checks status before stopping; the wake call is bounded
(`WAKE_HANDOFF_SECONDS`) so Open WebUI's idle-poll inside it never blocks the flush lock or the tick; a health
check is bounded by total runtime (2 × `stall_seconds`); cancelled runs become prunable. Four new checks fail
on the round-1 code and pass now.
