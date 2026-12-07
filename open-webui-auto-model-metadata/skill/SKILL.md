---
name: auto-model-metadata
description: Apply humanized names, researched descriptions, and family avatars to every model in this Open WebUI instance. Read this before calling the model-metadata-tool — it defines the model-id matching rules, the avatar fallback order, and the report format that keeps a run auditable.
---

# Auto Model Metadata

Every model in the picker shows up as a raw route id — `qwen/qwen4-35b-a3b` — with a generic
name and no description. This skill gives every model a humanized name ("Brand: Model Name"),
a short two-sentence description, and a family avatar, using the curated library bundled with this
skill (`models/<family>/metadata.json`); the avatar images themselves live in the git repo
and reach the instance as URLs.

**You never create model records.** This skill only updates models that already have a
workspace record (Admin Panel → Workspace → Models). A served id with no record is reported
as skipped, never created.

## What you need

- The **model-metadata-tool** tool (installed alongside this skill by `install.py`).
  Its three methods: `list_models()`, `get_model(model_id)`, `update_model_metadata(model_id, name, description, avatar_path)`.
- The **metadata library** in this skill bundle — **text only**: `models/<family>/metadata.json`
  per family, read with the built-in `read_skill_file` tool (paths are virtual — e.g.
  `models/qwen/metadata.json`). The avatar **images** are not in the bundle: they live in
  the git repo and reach this instance as URLs, so you cannot — and must not — check
  whether an image file exists.
- The tool's `jwt` Valve must hold an admin credential, and `dry_run` decides whether you
  apply or only report (see the run modes below).

## Procedure

### 1. Check for library updates

The metadata library lives in git (`open-webui-auto-model-metadata/skill/models/` in the
open-webui-quality-improvements repo) and is shipped into this instance as part of the
skill bundle.

- **If you have shell access to the repo checkout** (you are running in a harness, not
  inside Open WebUI): `git -C <repo> pull` and check whether `skill/models/` changed.
  If it did, the operator must re-run `install.py` to push the new bundle into this
  instance before you apply anything — tell them, and stop if they have not.
- **If you are inside Open WebUI**: you have no shell and no git. Use the bundle as
  installed. To pick up library updates, the operator re-runs `install.py` on their
  machine; say so if the library looks stale (e.g. a model you know about has no entry).

### 2. Handle merge conflicts

If a `git pull` left conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`) in any
`metadata.json`:

1. List the conflicting model ids and the two versions of each entry.
2. Ask the operator: "Model `<id>` has conflicting metadata. Which version do you want to
   keep?" — show the current version and the incoming version.
3. Apply the operator's choice, remove the markers, and commit the resolution.
4. Never guess a winner; a wrong icon or description is exactly what this skill exists
   to prevent.

### 3. Sync the models

1. Call `list_models()`. For each record note `id`, `name`, `description`, `write_access`.
2. Read every `models/<family>/metadata.json` in the bundle (one `read_skill_file` call
   per family folder).
3. For each model record, resolve its metadata:
   - Normalize the id: strip a leading `~`, strip trailing `:free` / `:batch` / `:extended`
     suffixes, lowercase.
   - Split on the **first** `/`: the part before it is the provider, the part after is the
     model key. An id with no `/` has no provider — skip it (`no provider segment`).
   - The family folder is the provider, lowercased, with `.` and `_` folded to `-`
     (`z.ai` → `z-ai`, `LG AI` → `lg-ai`). No folder → skip (`no family folder`).
   - Look up the model key in that folder's `metadata.json`. Not found → skip
     (`no metadata`). Found → you have the `name`, `description`, and `avatar`.
4. Resolve the avatar for a matched entry:
   - The entry's `avatar` path (e.g. `./models/qwen/default.png`) if it is not `null`.
   - Otherwise the family default path `./models/<family>/default.png` — pass it
     unconditionally. Do NOT test whether the file exists: the images are not in the
     bundle, so you cannot see them.
   - The **tool** is the gate: it fails closed on any path that is not published. On a
     `failed` result whose error mentions the avatar, re-call
     `update_model_metadata(..., avatar_path: null)` so the name and description still
     apply, and list the model under Skipped with reason `no avatar`. Never invent a path.
5. Call `update_model_metadata(model_id, name, description, avatar_path)` for each matched
   model. The tool reads the record, changes only those three fields, writes, and verifies
   by reading back. A `failed` result means the write did not stick — report it, do not retry
   blindly.

### 4. Report results

Finish with three lists, in this order:

- **Updated** — model id, old name → new name, avatar: `<path>` (served by URL),
  `left untouched`, or `no avatar`.
- **Skipped** — model id and the reason: `no metadata`, `no family folder`,
  `no provider segment`, `no workspace record`, `no write access`, `no avatar`.
- **Errors** — model id and the tool's error message verbatim.

Then state the run mode: if the tool's `dry_run` Valve is `true`, say that nothing was
written and the operator should set `dry_run` to `false` and re-run to apply.

## Run modes

- **Dry run (default)** — `dry_run: true` in the tool's Valves. Every call returns what it
  would change; nothing is written. Use this first, always.
- **Apply** — `dry_run: false`. The same calls write and verify. Staged rollout is fine:
  apply to one model, let the operator check the picker, then apply the rest.

## Rules

- Never call any model-update endpoint other than through `update_model_metadata`; the
  read-modify-write and the read-back verification are the safety net.
- Never create a model record, touch `params`, `access_grants`, or capabilities, or enable
  a disabled model.
- A model whose record already matches the library exactly comes back `unchanged` — that is
  a success, not an error.
- If the tool reports an HTTP 401/403, the `jwt` Valve expired: tell the operator to refresh
  it (Admin Panel → Tools → model-metadata-tool) rather than reporting "no models to change".
- An avatar is written as a URL pointing into the published repo; if that repo is
  unreachable from the operator's browser, the picker shows the default image — report
  that as a deployment note, not a write failure.
