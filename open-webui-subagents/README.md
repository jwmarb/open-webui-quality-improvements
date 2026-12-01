<h1 align="center">
  Open WebUI Subagents 🧵
</h1>
<p align="center">
  A <strong>subagent system for Open WebUI</strong> that lets any model <em>delegate work to specialised agents in the background and be woken with their answers</em>.
</p>

<div align="center">
  <img src="assets/preview-parent.png" width="33%">
  <img src="assets/preview-panel.png" width="33%">
  <img src="assets/preview-session.png" width="33%">
</div>

<br>

## What is Open WebUI Subagents?

It replaces Open WebUI's built-in `delegate_task` with a port of pi's herdr-backed subagent system. The model you are
chatting with gets a `subagent` tool. Calling it starts a **specialised agent** (a workspace model with its own prompt,
base model and tools) in a background chat session. The model gets a run id back immediately, ends its turn, and is
**woken with a briefing** carrying the answer when the agent reports or finishes. Every run is a real chat you can
open, and a panel in the conversation lists the runs and links to each session.

## Why use Open WebUI Subagents?

The built-in subagents use the model you are already talking to with a generic prompt. A foreground call blocks the
whole turn. A background call can't be steered once it starts, and nothing checks whether the result is an actual
answer. This extension adds:
- **Roles:** agents defined as workspace models.
- **Steering:** message, interrupt or cancel a running agent.
- **Answer checking:** a gate on every answer, salvage of usable text, and health checks for runs that stall or end
  without an answer.
- **Delegation chains:** agents can delegate to other agents, under the same `callable_by` and no-cycle rules as pi.

## Architecture 🏗️

```mermaid
%%{init: {"theme":"neutral"}}%%
sequenceDiagram
    participant U as You
    participant P as Your model (parent chat)
    participant T as subagents tool (runtime)
    participant C as Agent (internal child chat)
    U->>P: "research X and review Y"
    P->>T: subagent(agent, task) ×2
    T-->>P: run ids + session links (no waiting)
    P-->>U: "delegated" (turn ends)
    T->>C: run turns (answer gate, nudge, continuation, fallback)
    C-->>T: final answers
    T->>P: ONE briefing (coalesced), wakes the chat
    P-->>U: answer built from the briefing
```

Notice that the parent never blocks: the wait is the parent's turn ending, exactly as in pi.

## Features 🚀

- 🧑‍🔬 **Specialised agents:** each agent is a workspace model marked `meta.subagent`, with its own prompt, base
  model, tools, skills and builtin-tool allowlist. It is editable in *Workspace → Models*.
- 🌙 **Background, non-blocking delegation:** `subagent` returns a run id at once. Several delegations in one turn run
  concurrently, and completions that land together arrive as **one briefing**.
- 👀 **Viewable sessions:** every run is an internal chat at `/c/<child_chat_id>`. You can open it, but it stays out
  of the sidebar and other users get a 401.
- 📋 **Inline run panel:** shown when an agent is spawned and on `subagent_tasks view`. With *iframe Sandbox Allow
  Same Origin* enabled it updates live and opens sessions in place. Without it, it shows a labelled snapshot and opens
  sessions in a new tab. Live mode costs **one request per tick for the parent chat**, whatever the fan-out: statuses
  come from the parent's own `meta.subagent_runs`, not from a fetch per run.
- 🎛️ **Steering:** `subagent_tasks` supports `status`, `result`, `list`, `message` (queued without aborting),
  `interrupt` (stop and replace the instructions, same session), `cancel`, and `view`.
- 📣 **Mid-run reports:** an agent can call `subagent_report` to send an interim finding or a question without
  stopping.
- ✅ **Answer gate + salvage:** reasoning never counts as an answer. Agents whose prompt uses `<result>` must close it.
  An agent that stops without an answer gets one nudge. A reply cut off by the token limit is continued up to 3
  times. Anything recovered from a failed answer is labelled (`earlier-message`, `done-arguments`, `truncated-answer`,
  `non-conforming`) so it is never mistaken for a clean answer.
- 🩺 **Health checks:** a run that ends without an answer, or goes idle for `stall_seconds`, is diagnosed by the
  `healthcheck` agent. The diagnosis and the target's result are delivered together.
- 🔁 **Fallback models:** `meta.subagent.fallback_models` retries the same turn on the next model when a provider
  fails.
- 🪆 **Nesting with lineage rules:** the starter `worker` delegates review to `reviewer`, and its own turn loop waits
  for the review. Cycles are refused, and an agent with no `callable_by` can only be called by your model.
- 🧯 **Restart-safe:** runs that were in flight when the server died are marked failed/orphaned after the restart,
  diagnosed, and briefed to their parent chat, even if nobody opens that chat.

## How to Install ⚡

### Prerequisites 📦

- [Open WebUI](https://github.com/open-webui/open-webui) **>= 0.12.3** (verified on 0.12.3 and 0.13.3; the extension uses its internals; see
  [Known Limitations](#known-limitations-%EF%B8%8F)).
- An admin credential (password, JWT or API key). The installer uses only Python's standard library.
- A model with **native tool calling**.

### Install

```sh
python install.py --base-url https://chat.example.com --email admin@example.com
# or: OPENWEBUI_TOKEN=sk-... python install.py --base-url https://chat.example.com
```

This creates the tool `subagents`, the global filter `subagents_global`, and four agent models. It also sets
`ENABLE_SUBAGENTS=false` so the built-in `delegate_task` disappears, and turns off the `tools` (`create_tool`) built-in category added in 0.13.3 for the agent models, joining the other built-in categories — leaving every other built-in setting as it was.
Re-running is safe: each resource prints created / updated / unchanged, and changes an admin made in the UI are kept.
Credentials can also come from a `.env` file (see `.env.example`), and `--ca-bundle` / `--insecure` work as in the
sibling Inline Visualizer installer.

| Flag | Effect |
| --- | --- |
| `--base-model MODEL` | Base model for the four agents (default `qwen3.8-27b`) |
| `--fallback-model MODEL` | Append a fallback to every agent (repeatable) |
| `--keep-builtin` | Leave Open WebUI's built-in subagents as they are |
| `--private` | Do not share the tool and agents with all users |
| `--no-agents` / `--agents-only` | Install only part of it |
| `--uninstall` | Remove the tool, filter and agents (does not re-enable the built-in) |

Then, optionally, enable **Settings → Interface → iframe Sandbox Allow Same Origin** for a live panel.

### Starter agents

| Agent | Callable by | Builtin tools | Role |
| --- | --- | --- | --- |
| `researcher` | your model | web search, knowledge, files, chats, time | Read-only research brief |
| `worker` | your model | + code interpreter (jupyter engine only), notes | Does one task, has it reviewed |
| `reviewer` | `worker` | web search, knowledge, files, time | Independent review by severity |
| `healthcheck` | the runtime only | none | Diagnoses a stalled or answerless run |

Prompts live in `agents/<name>.md` (frontmatter: `callable_by`, `fallback_models`, `builtin_tools`). Edit them and
re-run the installer. Any other workspace model becomes an agent when you give it
`meta.subagent = {"enabled": true, "callable_by": [...], "fallback_models": [...]}`.

### Valves 🔧

Subagent runs inherit the parent chat's selected terminal at spawn time (the subagent gets its own session on that terminal server, not the parent's live shell). When the parent has no terminal — or its terminal is disabled, removed, or inaccessible to the run's owner — the configured `default_terminal` is used instead.
| Valve | Default | Description |
| --- | --- | --- |
| `max_concurrent` | 6 | Running agents per server process (-1 = unlimited). Budget it against the database pool, not CPU: Open WebUI runs one worker with `DATABASE_POOL_SIZE` (5) + overflow (10) and a 30 s checkout timeout, and every run does bursty DB work that shares it |
| `max_iterations` | 30 | Tool-call iterations within one agent turn |
| `max_turns` | 12 | Turns per run (messages, nudge, continuations, interrupts) |
| `max_output` | 30000 | Characters copied into briefings; the session keeps everything |
| `stall_seconds` | 600 | Idle time before a health check |
| `liveness_seconds` | 60 | Liveness tick (stalls, orphans, retrying failed briefings) |
| `interrupt_timeout_seconds` | 30 | How long `interrupt` waits for the agent to go idle |
| `panel_refresh_seconds` | 8 | Live panel refresh. One request per tick, for the parent chat only; the browser clamps it to at least 3 s and backs off to 60 s on HTTP errors |
| `health_checks` / `show_panel` | on | Toggle diagnosis and the inline panel |
| `default_terminal` | (empty) | `terminal_server` connection id (Admin Panel → Terminals) attached to subagent runs when the parent chat's terminal is absent or unusable; must be enabled, exposed for chat, and accessible to the run's owner — ids that do not resolve are skipped silently (no HTTP 503) |

## Why it stays responsive ⚡

Open WebUI stores a whole chat as one JSON document, and reading it costs that document's size: on a production DB
(1.18 GB of chat JSON, biggest child 7.6 MB) a full read cost **429 ms of synchronous CPU on the one event loop**.
Four background agents cost almost nothing by themselves (8-10% CPU, 7 ms local latency) — what froze the server was
**read amplification**: panel polls, briefings, saves and the restart sweep each loading whole chats. So:

- 🧭 **Nothing on a hot path loads a chat blob.** The panel query, the lineage walk and the restart sweep select
  `id, user_id, meta` (51 runs of one parent: 51 full reads 146 ms → one batched read 15 ms). A save reads and writes
  the `meta` column only, under a row lock (243 ms → 8 ms on a 7 MB chat).
- 📝 **Answers and health-check excerpts come from the `chat_message` side table**, limited to the last few assistant
  rows. The full-chat read stays only as a fallback for chats the side table does not know.
- 📡 **The panel asks once per tick, for the parent chat.** A 4-panel tab used to fetch four multi-MB children every
  3 s; a browser-side 4-way fan-out of child reads that took 23.6 s per request now takes 2.6 s.
- 🗂️ **The parent index is bounded.** `meta.subagent_runs` keeps the newest 200 entries of ~200 bytes each (status,
  agent, times, one clipped line — never the answer). A finished run keeps its entry, because the panel reads its status there.
- 🧠 **The agent roster is read once per 30 s** instead of `Models.get_all_models()` (179 ms) per tool call, and
  re-read immediately when an id misses, so a just-installed agent still resolves.
- 🧯 **The restart sweep is scheduled, not awaited**, so the first `subagent` call after a deploy doesn't pay for a
  scan of every internal chat — and **one wake runs per parent chat**, because Open WebUI's own idle poll is unbounded.
## Testing 🧪

```sh
./run_tests.sh                      # offline: logic, runtime (fakes), filter, installer — no server, no model
./run_tests.sh --live qwen3.8-27b   # + live suites against http://localhost:3112 (OPENWEBUI_URL to change)
./run_tests.sh --restart MODEL      # + kill -9 / restart test (restarts the dev server in docs/dev-server.sh)
```

The live suites check delegation, the viewable child session, a single briefing plus the parent's follow-up,
fan-out coalescing, nesting, message, interrupt, cancel and restart recovery, all with a real model. The offline
suites were mutation-tested: breaking any guarded rule fails at least one check.

## Known Limitations ⚠️

- **Requires Open WebUI >= 0.12.3 internals** (verified on 0.12.3 and 0.13.3). It uses `CHAT_COMPLETION_HANDLER`, `process_pending_internal_messages`,
  `Chats._chat_transaction`, the task registry and the filter outlet. Re-run the compatibility notes in
  `docs/PROGRESS.md` before upgrading.
- **Briefings land when the parent's turn ends.** Open WebUI cannot inject into a turn in progress, so this works
  like pi's follow-up, not its steering.
- **Coalescing has a 1.2 s window**, as in pi. Siblings that finish further apart produce separate briefings, and
  the earlier one names the rest as still running.
- **One server process is the supported setup.** A run is driven by the worker process that started it. With
  several uvicorn workers *and Redis*, other workers see it alive through Open WebUI's task registry and leave it
  alone, but `message`/`interrupt`/`cancel` reach the run only from its own worker. Without Redis each worker's
  task registry is local, so run a single worker.
- **The panel's live mode needs same-origin iframes**, which also gives embedded content access to your session.
  Enable it only if you trust the tools and models in use.
- **Tool calling quality matters.** The tool only helps if the model actually calls it. On one local backend the
  same weights called it 2/6 times under sglang and 6/6 under vLLM.

## License 📜

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
