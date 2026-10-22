# Installing Open WebUI Blackhole

These steps install the blackhole plugins on **Open WebUI 0.12.3**, the version the host contracts were checked against. Other versions may work, but they are not verified.

Blackhole has two parts, and both are required:

1. **The core package**, `open_webui_blackhole/`, installed into the **same Python that runs the Open WebUI backend**.
2. **Four plugin files**, `filter.py`, `tool.py`, `action.py`, `event.py` at the repository root, uploaded to the Open WebUI instance. Each one imports the core package. Without the package, each plugin loads but does nothing, and logs `core not available` at warning level.

The plugin files' frontmatter cannot install the core, because it is not on PyPI. Use one of the routes below.

## 1. Install the core package

### Option A: custom image (recommended, survives container rebuilds)

From the repository root:

```sh
docker build -t open-webui-blackhole:0.12.3 .
docker run -d -p 3000:8080 -v open-webui:/app/backend/data --name open-webui open-webui-blackhole:0.12.3
```

The `Dockerfile` starts `FROM ghcr.io/open-webui/open-webui:v0.12.3`, runs `pip install` on the package, and checks that it imports. Keep your existing `-v` data volume and environment flags. Only the image name changes.

### Option B: pip into a running container (lost when the container is recreated)

```sh
docker cp open_webui_blackhole open-webui:/tmp/open_webui_blackhole
docker exec open-webui pip install --no-cache-dir /tmp/open_webui_blackhole
docker restart open-webui
```

For a non-Docker install, activate the Open WebUI backend's virtualenv and run `pip install ./open_webui_blackhole`.

**Check it.** This command should print `0.1.0`:

```sh
docker exec open-webui python -c "import open_webui_blackhole as b; print(b.__version__)"
```

The core needs only the standard library plus `httpx`, which Open WebUI already ships. Open WebUI's `regex` package is used when present, to time-limit regex patterns the model sends to `blackhole_recall`.

## 2. Add the four plugins

Two routes:

### 2a. `install.py` (API installer, recommended)

```sh
python install.py --token <admin-jwt>
```

This uploads all four plugins via the Open WebUI HTTP API, sets the correct toggles (Filter and Action active + global, Event active-only), and grants public read access to the tool. Idempotent: re-running reports `unchanged` and makes no changes.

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
| `--uninstall` | Delete the three functions and the tool (core package stays) |
| `--source-dir DIR` | Read plugin sources from DIR instead of beside install.py |
| `--ca-bundle FILE` | Trust an extra CA bundle for TLS verification |
| `--insecure` | Skip TLS verification (self-signed instance on a trusted network) |

Credentials may also come from environment variables or a `.env` file (see `.env.example`). An admin account is required.

### 2b. Paste into the Admin Panel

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

**The Filter is a per-chat switch.** It sets `toggle`, so even when attached it runs only in chats where the user turns it on. Use the switch in the chat input area. To have it **on by default** for a model, also tick it under that model's **Default Filters**.

**The Tool.** Enable `blackhole_recall` for the model under Workspace → Models → *Tools*, or per chat with the ➕ tools menu. It is model-facing: the model decides when to call it.

**Turn off Open WebUI's own context compaction** while Blackhole is on, so only one compactor runs:

- Admin Panel → Settings → Interface → *Context Compaction*.
- Or set the environment variable `ENABLE_CONTEXT_COMPACTION=false`, which is the default.

## 4. Configure

All settings are the **Filter's** Valves (Admin Panel → Functions → `blackhole_filter` → ⚙️). The defaults match [`config.example.json`](config.example.json). The README has a table of every setting.

**Worker models.** `observer_models`, `reflector_models` and `dropper_models` each take a comma-separated list of model ids, which are tried in order. An empty list means "use the chat's own model". Worker calls are billed like any other model call, so pointing the workers at a cheap model is the main cost lever.

**Where other plugins read settings.** The Tool and Action read the copy of the settings that the Filter saves, so they see your values only after the Filter has run once in some chat. Until then, the *Settings* button says so.

**Restart behaviour.** The ledger lives in Open WebUI's own database, in the `blackhole_ledger_entry`, `blackhole_state` and `blackhole_config` tables, so it survives restarts and image upgrades. Plugin settings are stored with the function, as for any Open WebUI function.

## 5. Acceptance checklist (run once, in a throwaway chat)

1. **Plugins loaded.** Admin Panel → Functions shows the three functions active, and Workspace → Tools shows `blackhole_recall`. The server log has no `core not available` warning.
2. **No compaction below the threshold.** With the Filter on for a short chat, answers behave normally. *Settings* shows your values once the Filter has run.
3. **Compaction past the threshold.** Lower `compact_after_tokens` to about `3000`, or click **Compact now**, then send a message. The reply is still coherent. The stored chat in the UI is unchanged, and the full history is still shown.
4. **Memory.** After a few long answers, with at least `observer_threshold_tokens` of new text, click **Memory view**. A panel under the message lists observations with 12-character ids.
5. **Recall.** Ask the model to use `blackhole_recall` to find something from early in the chat. It cites `#N` entries. A 12-character id from Memory view resolves to its source entries.
6. **Export.** **Export** shows the markdown, and *Download .md* saves it.
7. **Malformed worker output is harmless.** Point `observer_models` at a model that cannot return JSON. The chat still answers normally, and no observation is added.
8. **Cleanup.** Delete the test chat. Then *Memory view* in any other chat still works, and the database has no `blackhole_ledger_entry` or `blackhole_state` rows for that chat id.

## Uninstall

1. `python install.py --token <admin-jwt> --uninstall` — deletes the three functions and the tool via the API. (Or delete them by hand: the three functions under Admin Panel → Functions, the tool under Workspace → Tools.)
2. Run `pip uninstall open-webui-blackhole`, or go back to the stock image.
3. The three `blackhole_*` tables can then be dropped.
