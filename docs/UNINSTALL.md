# Uninstalling — `uninstall.py`

One script at the repository root removes any of the four extensions from a **remote**
Open WebUI instance. It probes the instance first, shows you what is actually installed,
lets you pick which extensions to remove, and asks whether the configuration they created
should stay behind. It identifies this collection's objects **by id** — the ids the four
installers create — and touches nothing else; an object of yours that happens to share one
of those ids is removed along with it, so read the plan before confirming.

```
open-webui-quality-improvements/
├── uninstall.py              ← this script
├── tests/test_uninstall.py   ← its offline suite
├── open-webui-{subagents,blackhole,thinking-slider}/
└── deprecated/open-webui-inline-visualizer/   ← deprecated, still detected and removable
```

## Requirements

- A **complete checkout** of this repository. The script reads each extension's resource
  ids and ownership rules from that extension's own `install.py`, so a folder cannot drift
  out of sync with the uninstaller without the run failing loudly (see
  [`adr/0003-collection-uninstaller-imports-the-canonical-plumbing.md`](adr/0003-collection-uninstaller-imports-the-canonical-plumbing.md)).
  `--extensions-root DIR` points it at a checkout somewhere else.
- An **admin** credential for the instance: email + password, a JWT, or an API key.
- Python 3 on the machine you run it from. Standard library only — nothing to install,
  here or on the server.

## Quick start

```sh
python uninstall.py --base-url https://chat.example.com --email admin@example.com
```

It prints what it found, asks which extensions to remove, then asks whether to keep the
configuration. Answer the two questions and it does the rest.

Non-interactive use (CI, a script, a container):

```sh
python uninstall.py --base-url https://chat.example.com --token 'sk-...' --list
python uninstall.py --base-url https://chat.example.com --token 'sk-...' --select 1,3 --yes
python uninstall.py --base-url https://chat.example.com --token 'sk-...' --all --remove-config --yes
```

Credentials resolve in the usual order — **flags > environment > `.env`** — across the
repository root, the working directory, and each extension folder. See
[`../README.md#2-get-an-admin-credential`](../README.md#2-get-an-admin-credential).

## What it detects

A handful of read-only probes, one per resource kind, plus a per-id check for every id the
four installers own:

| Probe | Why |
| --- | --- |
| `GET /api/v1/tools/export` | every tool, source included, inactive ones too |
| `GET /api/v1/functions/export?include_valves=true` | every function with its Valves and its active/global state |
| `GET /api/v1/skills/export` | every skill with its files |
| `GET /api/v1/models/base` | every workspace record without a base model, params included: every record that can carry a `thinking` slider (the `subagent-*` agent models are read one id at a time via `GET /api/v1/models/model?id=…`) |
| `GET /api/models` + `GET /api/v1/models/model?id=…` | served ids missing from that list, so a record that acquired a base model after a slider was attached is still found |
| `GET /api/v1/{tools,functions,skills}/id/{id}` | a direct per-id answer for each installer-owned id |

The per-id check matters: 0.13.3's tool list hides inactive tools, so a tool an admin
switched off would otherwise look uninstalled. If the credential may not use an export
route, the script says so and falls back to per-id lookups. And where it *cannot* see — a
workspace record the credential may not read, a skill owned by another user without
`BYPASS_ADMIN_ACCESS_CONTROL` — it says that too, instead of reporting the object absent.

Malformed access-grant rows (not an object, or missing `principal_type`, `principal_id` or `permission`) are dropped and reported as a gap rather than being POSTed to the `*/create` bodies as nulls.

Detection also prints **everything else on the instance** — other tools, functions and
skills — under "never touched by this script". Only the four extensions in this collection
are eligible for removal.

An extension whose objects are only partly present is marked **(partial)**, so a
half-finished install can be cleaned up rather than mistaken for a full one.

## "Preserve the configuration"

Each extension is split into two kinds of object:

| Kind | What it is | Removed? |
| --- | --- | --- |
| **Runtime** | the tool, the filter/action/event functions, and the Thinking Slider's per-model `thinking` control | always |
| **Configuration** | the Inline Visualizer's `visualize` skill and the Subagents' four `subagent-*` agent models | kept by default |

The runtime object is what makes an extension do anything. A kept skill or agent model is
inert without it — nothing executes, and a later reinstall updates them in place instead of
replacing your edits. Pass `--remove-config` to delete them too.

Settings that live *inside* a runtime object — its **Valves**, the admin panel's settings
fields — cannot survive a delete. So every object the plan covers is written to a **JSON
backup _before_ the first delete**, and `--restore` puts it back:

```sh
python uninstall.py ... --keep-config     # default: keep the skill + agent models
python uninstall.py ... --remove-config   # delete them too
python uninstall.py ... --restore owui-uninstall-backup-20261119-154321.json
```

The file is written owner-only (`0600`) because Valves can hold provider API keys. If it
cannot be written, **nothing is deleted**: the run stops and says why, and `--no-backup` is
the deliberate way past it. A Ctrl-C or a dead server therefore always leaves either the
objects or the file that can rebuild them.

The backup holds the plugin **source**, the Valves, the skill's files, the agent models'
prompts and params, and each `thinking` control's definition. `--restore` recreates only
what is absent: an object that already exists on the instance is reported `present` and
left alone, so restoring twice is safe. A shared skill stays shared: `/skills/export` carries
the files but not the sharing, so one extra per-id read captures the `access_grants` and the
restore sends them back. When that read is refused — a plain admin looking at another user's
skill with `BYPASS_ADMIN_ACCESS_CONTROL` off — the run says `sharing unknown: re-share it
under Workspace > Skills after a restore` instead of quietly restoring it private. A
`thinking` control whose model record no longer exists is reported as a **failure**, not
silently skipped.

`--restore` recreates exactly the ids recorded in the backup; `--id-prefix` does **not** rewrite them (a prefix mismatch in either direction — the backup taken with a prefix and restored without one, or the reverse — is reported as a note, not an error). A function or tool whose backed-up `content` is blank is skipped and reported as `skipped (the backup holds no source; restore would be partial)`, counted as a failure, rather than recreating an empty plugin and toggling it on. A skill file the host answers with a non-text payload (the shared client parses a JSON body) is recorded as a gap in the detection output rather than silently omitted; file content that is kept is whitespace-stripped by that client. The printed recovery command says credentials must be re-supplied and shell-quotes both the script path and the backup path — the backup does not carry them.

## Safe removal order

1. **`thinking` controls** — detached from their model records first.
2. **Functions** (filters, actions, events) — nothing runs a filter that is gone.
3. **Tools.**
4. **Skills** — only with `--remove-config`.
5. **Agent models** — only with `--remove-config`.

The order is deliberate: a slider left behind without its filter would send
`thinking_level` to the provider untranslated. If any slider cannot be detached — the
credential cannot **read** the record, may not **write** it, or the update is refused — the
script **keeps the Thinking Slider filter** and exits 1 rather than leave a broken pair,
the same rule the Thinking Slider installer applies on its own `--uninstall`. A record it
cannot read is never treated as "already gone".

## Flags

| Flag | Meaning |
| --- | --- |
| `--base-url URL` | the instance (`OPENWEBUI_URL`, else `http://localhost:8080`) |
| `--token TOKEN` | admin JWT or API key (`sk-...`); skips sign-in |
| `--email`, `--password` | admin sign-in (prompted if `--password` is omitted) |
| `--ca-bundle FILE`, `--insecure` | private CA, or skip TLS verification as a last resort |
| `--print-api-key` | after signing in, create/rotate an admin API key and print it |
| `--list` | detect and print, change nothing |
| `--select SEL` | pick by number (`1,3`), range (`2-4`) or name (`subagents,blackhole`) |
| `--all` | every detected extension |
| `--keep-config` / `--remove-config` | keep (default) or delete the configuration objects |
| `--restore FILE` | recreate what a backup holds; removes nothing |
| `--remove-preset` | also delete the `inline-visualizer` model preset older visualizer installs left behind |
| `--dry-run` | print the plan, delete nothing, write no backup; also predicts refusals — an unreadable configuration model is reported as `would refuse: configuration not readable (no write access); …` and the dry run exits 1, so its exit code matches the real run |
| `--yes`, `-y` | skip the confirmation prompt |
| `--backup-dir DIR` / `--no-backup` | where the backup goes (default: the working directory) / write none |
| `--id-prefix PREFIX` | the prefix an extension was installed with |
| `--extensions-root DIR` | the checkout holding the four extension folders |

Without a terminal, the script refuses to guess: it needs `--select`, `--all`, or `--list`.
It also refuses to delete anything without `--yes`. `--dry-run` needs no `--yes`, but it still needs a selection (`--select` or `--all`) when stdin is not a terminal — the selection guard runs before any dry-run handling, so a non-tty `--dry-run` with no selection exits with `No selection: stdin is not a terminal`.

An unexpected `ApiError` anywhere in a run ends as a single `failed: HTTP <status> …` line with exit 1, not a traceback.

## Extension notes

- **Blackhole** — the three `blackhole_*` ledger tables stay in the instance database. They
  are not reachable over the API, so the script cannot drop them; the run says so. Drop
  them by hand if you want the data gone.
- **Subagents** — the installer turned Open WebUI's built-in subagents (`delegate_task`)
  off, and cannot know whether they were on before. Uninstalling leaves them off. Re-enable
  them at *Admin Panel → Settings → Subagents*, or `GET /api/v1/configs/subagents` and POST
  it back with `ENABLE_SUBAGENTS: true`.
- **Thinking Slider** — see the failure rule above. A model record this credential cannot
  write keeps its slider and blocks the filter's removal, with the model id reported.
- **Inline Visualizer** — the `inline-visualizer` model preset is a leftover from an older
  installer, not part of a current install. It is listed but only removed with
  `--remove-preset`.

## Backup format

```json
{
  "format": "open-webui-quality-improvements/uninstall-backup",
  "version": 1,
  "created_at": "2026-11-19T15:43:21Z",
  "base_url": "https://chat.example.com",
  "id_prefix": "",
  "keep_config": true,
  "objects": {
    "functions": [{"id": "...", "name": "...", "type": "filter", "content": "...",
                   "meta": {}, "valves": {}, "is_active": true, "is_global": true,
                   "extension": "blackhole", "role": "runtime", "removed": true}],
    "tools":     [{"id": "...", "content": "...", "valves": {}, "access_grants": [], "..." : "..."}],
    "skills":    [{"id": "visualize", "files": [{"path": "SKILL.md", "content": "..."}]}],
    "models":    [{"id": "subagent-worker", "params": {}, "meta": {}}],
    "controls":  [{"model_id": "qwen3.8-27b", "key": "thinking", "control": {}}]
  },
  "extensions": {"blackhole": {"objects": 4}}
}
```

`removed` records whether an object was in the removal plan when the file was written — the
whole point of the file is that it exists *before* anything is deleted. `--restore` ignores
the flag and rebuilds whatever is absent.

The file contains plugin sources and prompts — review it before pasting it anywhere.
`--restore` refuses a file that is not this format, or one written by a newer version, and
warns when the backup came from a different instance.

## Troubleshooting

A refused delete is reported as `HTTP <status> <first 160 chars of the response body, whitespace-collapsed>` — for a 401/403 the line is `refused — HTTP <status> … (delete it in the admin panel instead)`. The line no longer crashes on a non-404 refusal, so the `refused — HTTP 401` row below is reachable again.

| Symptom | Fix |
| --- | --- |
| `does not exist` for an `install.py` | run from a complete checkout, or pass `--extensions-root` |
| `An installer's resource ids changed` | an installer renamed a resource; update `EXTENSIONS` in `uninstall.py` |
| `cannot read the export endpoint` | the credential needs the workspace export permission; detection falls back to per-id reads and still works, but the fallback is slower and may not see a resource the credential cannot read |
| `refused — HTTP 401` on a skill | a plain admin who neither owns the skill nor holds a write grant must delete it in *Workspace → Skills* |
| Nothing detected, but the extension runs | the extension may be installed under a prefixed id (`--id-prefix`) or the credential may not be an admin |
| `No selection: stdin is not a terminal` | pass `--select` or `--all` |
| `Refusing to delete without confirmation` | pass `--yes` (or use `--dry-run`) |

## Verified against a real instance

The offline suites were executed in a Docker sandbox (Debian 13, Python 3.11.16) and cross-checked on a host Python 3.11.11: `tests/test_uninstall.py` 197/197 (after the fixes), the Subagents `run_tests.sh` all suites passed, the Thinking Slider pytest 138 passed, the Inline Visualizer `install_test.py` 58/58, and Blackhole 601 passed with both strict mypy runs clean.

Live, against a throwaway `ghcr.io/open-webui/open-webui:v0.13.3` container (`/api/version` = 0.13.3, admin created by the first signup): all four installers installed successfully; `--list` detected 6 functions, 3 tools, 1 skill, 4 agent models and 1 `thinking` model control; `--dry-run` predicted exactly the set the real run then removed; `--all --remove-config` removed all 15 objects in the documented order — `control removed qwen/qwen3.8-27b` first, then functions → tools → skills → models — with the backup written before the first delete; `--list` then reported nothing installed; `--restore` recreated every object, the skill's 6 files, and re-attached the `thinking` control; a subsequent re-install reported everything `unchanged`.

Live again against `ghcr.io/open-webui/open-webui:v0.12.3` (`/api/version` = 0.12.3) with a fresh database and the same twelve-step cycle: same result. All four installers returned 0, `--list` found the same inventory including the `thinking` control, the control was again detached before `function deleted thinking_slider_filter`, `--all --remove-config` left nothing detected, and `--restore` recreated every object, the skill's six files and the control. So both versions the installers cite are exercised, and `>= 0.12.3` holds for the install/detect/remove/restore path on each.

Limits of both live passes, stated plainly: they drive the HTTP management API only. They prove install, detection, dry-run prediction, removal order, backup-before-delete, restore and re-install idempotency. They do **not** exercise the extensions at chat time — no model actually delegated to a subagent, Blackhole never compacted a live conversation, and no widget was rendered inside Open WebUI (the offline `render_test.py` does render every widget in a real browser, but not inside the app; `tests/e2e.py` and the `live_*` suites were not run). The real production instance was not used.

## Tests

```sh
python tests/test_uninstall.py
```

An offline suite: an in-process fake Open WebUI answers the same routes the real one does,
so detection, selection, ordering, the backup/restore round trip and every failure path run
with no server. Use the Open WebUI environment's interpreter if it has one:

```sh
~/.conda/envs/open-webui/bin/python tests/test_uninstall.py
```
