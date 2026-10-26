# Installing Open WebUI Blackhole

These steps install the blackhole plugins on **Open WebUI 0.12.3**, the version the host contracts were checked against. Other versions may work, but they are not verified.

Blackhole is four plugin files (`filter.py`, `tool.py`, `action.py`, `event.py`) plus a core package (`open_webui_blackhole/`) that they share. **You do not install the core on the server.** `install.py` embeds it, compressed, into every plugin it uploads, together with a small import hook (`bootstrap.py`). So the **stock `ghcr.io/open-webui/open-webui` image works as is**: no custom Docker build, no `pip install`, no restart.

How the hook works: when Open WebUI loads the first Blackhole plugin, the hook registers the embedded sources as the `open_webui_blackhole` package. The other plugins find it already loaded and share that copy, so there is one background-task set and one table registration. When you re-run the installer after an upgrade, the plugins carry a different bundle digest. The first one to load replaces the old package in memory (in-flight memory runs are kept), so the new core is live without a restart.

The core needs only the standard library plus `httpx`, which Open WebUI already ships. Open WebUI's `regex` package is used when present, to time-limit regex patterns the model sends to `blackhole_recall`.

## 1. Optional: a pip-installed core (`--no-bundle`)

Skip this unless you want the core outside the plugins, for example to share one copy with other code. Then install the package into the backend's Python and upload the plain files:

**Either** build the image (stock image + the package):

```sh
docker build -t open-webui-blackhole:0.12.3 .
```

**or** pip-install into a running container (lost when the container is recreated):

```sh
docker cp open_webui_blackhole open-webui:/tmp/open_webui_blackhole
docker exec open-webui pip install --no-cache-dir /tmp/open_webui_blackhole
docker restart open-webui   # plugins already loaded without the core only re-import on restart
```

Then upload the plain files: `python install.py --token <admin-jwt> --no-bundle`.

Without the package, plain (`--no-bundle`) plugins load but do nothing and log `core not available`. If both a pip copy and a bundled plugin are present, the bundled core replaces the pip copy in memory.

**Mixed versions.** Install all four plugins from the same checkout. If they carry different bundles (a `--tool-only` run from a newer checkout, or a stale file pasted by hand), the **newest core version** wins and older plugins log `keeping core bundle ...; re-run install.py`. Bundles with the same version but different contents replace each other in load order, so re-run the full installer to align them.

## 2. Add the four plugins

Two routes:

### 2a. `install.py` (API installer, recommended)

```sh
python install.py --token <admin-jwt>
```

This uploads all four plugins, each with the core embedded, via the Open WebUI HTTP API, sets the correct toggles (Filter and Action active + global, Event active-only), and grants public read access to the tool. Idempotent: re-running reports `unchanged` and makes no changes.

Useful flags:

| Flag | Effect |
|---|---|
| `--base-url URL` | Where the instance runs (default `http://localhost:8080`; or `OPENWEBUI_URL`) |
| `--email` / `--password` | Sign in as the admin (password prompted if omitted); or `--token <jwt-or-sk-...>` |
| `--print-api-key` | After a password sign-in, create an admin API key and print it for later runs |
| `--signup` | Create the account if sign-in fails (fresh instance) |
| `--functions-only` | Install only the three functions, skip the recall tool |
| `--tool-only` | Install only the recall tool, skip the functions |
| `--private` | Do not grant public read access (single-user instances) |
| `--id-prefix t_` | Prefix every resource id (side-by-side test install) |
| `--no-bundle` | Upload the plain plugin files, without the embedded core (needs §1) |
| `--uninstall` | Delete the three functions and the tool |
| `--source-dir DIR` | Read plugin sources from DIR instead of beside install.py |
| `--ca-bundle FILE` | Trust an extra CA bundle for TLS verification |
| `--insecure` | Skip TLS verification (self-signed instance on a trusted network) |

Credentials may also come from environment variables or a `.env` file (see `.env.example`). An admin account is required.

### 2b. Paste into the Admin Panel

The plain files in the repository do **not** carry the core. Pasting them works only with a pip-installed core (§1). To paste on a stock image, export the bundled versions first and paste those instead:

```sh
python install.py --export-dir bundled/      # writes bundled/filter.py, tool.py, action.py, event.py
```

Paste each file's whole content into a new function or tool, using the id shown. The id becomes part of the button and tool names.

| File | Where | Suggested id |
|---|---|---|
| `filter.py` | Admin Panel → **Functions** → **+** | `blackhole_filter` |
| `action.py` | Admin Panel → **Functions** → **+** | `blackhole_action` |
| `event.py` | Admin Panel → **Functions** → **+** | `blackhole_event` |
| `tool.py` | Workspace → **Tools** → **+** | `blackhole_recall` |

Then **switch each function on** with its toggle in the Functions list. Make the Filter and Action **global** (Functions list → ⋯ → *Global*). The Event function only needs to be on. It creates the tables when it loads and again on every server start.

## 3. Turn Blackhole on

**Filter and Action.** In Open WebUI 0.12.3, an enabled Filter or Action runs for a model only when one of these is true:

- It is **global**: Functions list → ⋯ → *Global*.
- It is **attached to the model**: Workspace → Models → edit → *Filters* / *Actions*.

**The Filter is always on.** It defines no `toggle`, so a global Blackhole filter runs in every chat of every model, and there is no per-chat switch. To turn it off, set its `compaction_enabled` / `memory_enabled` valves to false, or make it non-global and attach it only to the models that should have it.

**The Tool.** To give every model `blackhole_recall`, add it to a global tool-injecting filter, for example the Subagents filter's `tool_ids` valve: `subagents,blackhole_recall`. Otherwise enable it per model under Workspace → Models → *Tools*, or per chat with the ➕ tools menu. It is model-facing: the model decides when to call it.

**Turn off Open WebUI's own context compaction** while Blackhole is on, so only one compactor runs:

- Admin Panel → Settings → Interface → *Context Compaction*.
- Or set the environment variable `ENABLE_CONTEXT_COMPACTION=false`, which is the default.

## 4. Configure

All settings are the **Filter's** Valves (Admin Panel → Functions → `blackhole_filter` → ⚙️). The defaults match [`config.example.json`](config.example.json). The README has a table of every setting.

**Worker models.** `observer_models`, `reflector_models` and `dropper_models` each take a comma-separated list of model ids, which are tried in order. An empty list means "use the chat's own model". Worker calls are billed like any other model call, so pointing the workers at a cheap model is the main cost lever.

**Reasoning worker models.** With `worker_disable_reasoning` on (the default), every worker call asks for `reasoning_effort: "none"` (Ollama models get `think: false`). A model that answers 400/422 is retried once without it, and is then sent the plain request for an hour. A cut-off or reasoning-only answer cools that model and moves to the next one in the list. If memory stays empty, look for `blackhole observer produced no usable output` in the server log: it names each model and why it failed. A worker that finds nothing to record logs `blackhole observer skipped` at INFO, right after a line giving the cause (`over budget`, or `answered without parseable JSON`). An Ollama model whose own params set Think overrides `think: false`.

**Where other plugins read settings.** The Tool and Action read the copy of the settings that the Filter saves, so they see your values only after the Filter has run once in some chat. Until then, the *Settings* button says so.

**Restart behaviour.** The ledger lives in Open WebUI's own database, in the `blackhole_ledger_entry`, `blackhole_state` and `blackhole_config` tables, so it survives restarts and image upgrades. Plugin settings are stored with the function, as for any Open WebUI function.

## 5. Acceptance checklist (run once, in a throwaway chat)

1. **Plugins loaded.** Admin Panel → Functions shows the three functions active, and Workspace → Tools shows `blackhole_recall`. The server log has no `core not available` or `core bundle failed to load` warning.
2. **No compaction below the threshold.** With the Filter on for a short chat, answers behave normally. *Settings* shows your values once the Filter has run.
3. **Compaction past the threshold.** Lower `compact_after_tokens` to about `3000`, or click **Compact now**, then send a message. The reply is still coherent. The stored chat in the UI is unchanged, and the full history is still shown.
4. **Memory.** After a few long answers, with at least `observer_threshold_tokens` of new text, click **Memory view**. A panel under the message lists observations with 12-character ids.
5. **Recall.** Ask the model to use `blackhole_recall` to find something from early in the chat. It cites `#N` entries. A 12-character id from Memory view resolves to its source entries.
6. **Export.** **Export** shows the markdown, and *Download .md* saves it.
7. **Malformed worker output is harmless.** Point `observer_models` at a model that cannot return JSON. The chat still answers normally, and no observation is added.
8. **Cleanup.** Delete the test chat. Then *Memory view* in any other chat still works, and the database has no `blackhole_ledger_entry` or `blackhole_state` rows for that chat id.

## Uninstall

1. `python install.py --token <admin-jwt> --uninstall` — deletes the three functions and the tool via the API. (Or delete them by hand: the three functions under Admin Panel → Functions, the tool under Workspace → Tools.)
2. The embedded core leaves memory at the next server restart. If you also pip-installed it (§1), run `pip uninstall open-webui-blackhole`.
3. The three `blackhole_*` tables can then be dropped.
