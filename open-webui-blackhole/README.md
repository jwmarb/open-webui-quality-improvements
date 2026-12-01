<h1 align="center">
  Open WebUI Blackhole 🕳️
</h1>
<p align="center">
  A <strong>context manager for Open WebUI</strong> that keeps <em>long conversations inside the model's context window</em> without losing what was said.
</p>

<br>

## What is Open WebUI Blackhole?

A port of [pi-blackhole](https://github.com/elpapi42/pi-blackhole) to Open WebUI, verified on 0.12.3 and 0.13.3: four plugins plus a small Python package they share. When a chat grows past a token threshold, the model is sent a **compacted view**. Your system prompt comes first, then a structured summary of the older turns, then the most recent messages, unchanged. Background workers keep **observational memory** for each chat (observations, then reflections distilled from them), and the model can search the full raw history with the `blackhole_recall` tool.

## Why use Open WebUI Blackhole? 🤔

Long chats overflow the model's context, and the usual fix, a model-written summary, costs a model call, can drop details, and can't be undone. Blackhole's compaction is **deterministic and free**: no model call, the same input always gives the same summary, and the stored chat is never rewritten. Only the copy sent to the model shrinks. Anything that fell out of view can still be found with `blackhole_recall`.

It does not replace Open WebUI's built-in **Memory**, which stores facts about *you* across chats. Blackhole works inside one conversation. The two can run together.

## Features 🚀

- 🗜️ **Deterministic compaction:** past the threshold, older turns become GOAL / FILES / DECISIONS / PREFERENCES / BRIEF TRANSCRIPT sections; the recent tail and your system prompt are kept verbatim.
- 🧠 **Observational memory:** after each answer, an Observer, Reflector and Dropper on models you choose keep a per-chat ledger; a token-bounded summary of it is added to the model's context.
- 🔎 **`blackhole_recall` tool:** BM25 plus regex search over the raw history, with `#N` / `#N:path` / `#N:text` drill-down, `touched` files mode, memory-id lookup, and search across every branch of the chat.
- 🔘 **Four message buttons:** *Compact now*, *Memory view*, *Export* (markdown with a download link) and *Settings*, shown as panels under the message that the model never sees.
- 🧹 **Cleanup:** deleting a chat, a folder of chats, all your chats, or a user removes their Blackhole data.
- 🛟 **Fails safe:** any Blackhole error leaves the chat exactly as Open WebUI would have sent it; worker failures cool down that model and retry later.

## Architecture 🏗️

```mermaid
%%{init: {"theme":"neutral"}}%%
flowchart LR
    U["Chat request"] -->|"messages"| F["Blackhole Filter (inlet)"]
    F -->|"compacted view + memory"| M["Model"]
    M -->|"answer"| O["Blackhole Filter (outlet)"]
    O -->|"background run_cycle"| W["Observer / Reflector / Dropper"]
    W -->|"observations, reflections"| L[("Blackhole ledger tables")]
    L -->|"memory summary"| F
    T["blackhole_recall Tool"] -->|"reads raw history + ledger"| L
    A["Action buttons"] -->|"compact flag, panels"| L
    E["Event plugin"] -->|"bootstrap, cleanup"| L
```

Everything goes through Open WebUI's own database: the stored conversation is read, never rewritten.

| Plugin file | Open WebUI type | Does |
|---|---|---|
| `filter.py` | Filter | Compacts on `inlet`, adds the memory summary, schedules memory workers on `outlet`; holds **all** the settings |
| `tool.py` | Tool | `blackhole_recall`, for the model |
| `action.py` | Action | The four message buttons |
| `event.py` | Event | Creates the tables; cleans up on deletions |

## How to Install ⚡

Works on the **stock Open WebUI image**: no custom Docker build, no `pip install` on the server.

```sh
python install.py --base-url https://chat.example.com --token <admin-jwt>
```

The installer uploads the four plugins via the Open WebUI HTTP API and sets the correct toggles. It embeds the core package (`open_webui_blackhole/`, compressed, about 130 KB) into each plugin, together with a small import hook (`bootstrap.py`). Whichever plugin loads first makes the package importable, and the others share that copy. Re-running after an upgrade replaces it in place, with no restart. See **[INSTALL.md](INSTALL.md)** for flags, the manual route, and the optional pip-installed setup (`--no-bundle`).

## Configuration 🔧

All settings live in the **Filter's** settings (Valves). The other plugins read the copy the Filter saves. Defaults match [`config.example.json`](config.example.json):

| Setting | Default | Meaning |
|---|---|---|
| `compaction_enabled` | `true` | Turn compaction on or off |
| `compact_after_tokens` | `24000` | Compact past this many tokens; `0` or negative = use the ratio |
| `compact_after_ratio` / `compact_reserve_tokens` | `0.75` / `4000` | Ratio threshold: `context window × ratio − reserve` |
| `keep_recent_messages` | `6` | Recent messages kept verbatim |
| `memory_enabled` | `true` | Turn the memory workers on or off |
| `observer_threshold_tokens` | `8000` | New conversation needed before the Observer runs |
| `observer_max_observations` | `40` | Most observations one Observer run may add |
| `reflector_trigger_observations` / `dropper_trigger_observations` | `12` / `25` | When the Reflector and the Dropper run |
| `preamble_token_budget` | `1500` | Size of the memory summary added to the context |
| `observer_models` / `reflector_models` / `dropper_models` | empty | Comma-separated model ids tried in order; empty = the chat's own model |
| `cooldown_seconds` | `60` | How long a failing worker model is skipped (minimum 30) |
| `worker_disable_reasoning` | `true` | Ask worker models not to reason (`reasoning_effort: "none"`; `think: false` for Ollama models), so a cheap reasoning model answers instead of spending its whole budget thinking. A model that refuses the option (400/422) is retried once without it, and then sent without it for an hour |

## Known Limitations ⚠️

- 💸 **Workers are billed model calls.** With empty model lists they use the chat's own model; point them at a cheap model.
- 🧠 **Reasoning worker models.** A worker answer that is cut off (`finish_reason: length`) or holds only reasoning counts as a failure: that model is cooled for `cooldown_seconds` and the next one in its list is tried, and the server log gets one warning per worker run naming the models and reasons (`blackhole <worker> produced no usable output` when nothing worked, `… candidate(s) failed … (recovered with …)` when a fallback did). Keep `worker_disable_reasoning` on unless a worker model breaks without reasoning. Models served through the Responses API, and pipe or function models, may not report a cut-off answer, so it cannot be detected there. An Ollama model whose own params set Think overrides `think: false`.
- 🔒 **Workers see the conversation.** They send chat text to whatever models you configure, so pick models you would trust with that chat.
- 🔁 **Turn off Open WebUI's built-in context compaction** (`chat.context_compaction.enable`) when Blackhole is on, so that only one compactor runs.
- 🧭 **`#N` numbering follows Open WebUI 0.12.3's message replay.** A future Open WebUI change to that replay could move references by a message or two.
- 🧮 **Token counts are estimates** (`characters / 4`), so CJK-heavy chats can run over budget.
- 🧵 **One server process per database:** memory runs are de-duplicated within a process (including across a core upgrade, which keeps the in-flight set), not across several servers sharing one database.
- ⚙️ **Settings show up for the Tool and the Action** only after the Filter has run once in some chat.
- 📦 **Each plugin is about 145 KB** because it carries the core. Edit the core in `open_webui_blackhole/` and re-run `install.py`, not inside the Admin Panel's code editor.

## Testing 🧪

```sh
cd open_webui_blackhole && pip install -e ".[dev]" && cd ..
python -m pytest
cd open_webui_blackhole && python -m mypy open_webui_blackhole
python -m mypy --config-file pyproject.toml ../filter.py ../tool.py ../action.py ../event.py
```

Or simply `./run_tests.sh`. `python tests/live_smoke.py --base-url URL --token JWT --model MODEL` checks a real instance end to end: compaction, memory, recall and the buttons.

The tests run without Open WebUI installed. The parts of Open WebUI they depend on are reproduced from the 0.12.3 source, and `tests/plugins/test_integration.py` runs the full Filter → memory → recall → button → deletion flow.

## License 📜
[MIT](LICENSE). pi-blackhole is also MIT-licensed.
