# Auto Model Metadata — Agent Knowledge Base

## Overview

Auto Model Metadata is an Open WebUI extension that applies humanized names, descriptions, and avatars to model records. It consists of:

1. **A skill** (`auto-model-metadata`) — the agent procedure that orchestrates the metadata application
2. **A tool** (`model_metadata_tool`) — the API access layer that performs read-modify-write operations on model records
3. **A metadata library** (`skill/models/`) — curated metadata organized by model family

## Architecture

### Skill (`skill/SKILL.md`)

The skill defines the agent's procedure:
1. Check for library updates (git pull if shell access available)
2. Handle merge conflicts (ask user to choose)
3. Sync models (match model IDs to metadata, call tool to update)
4. Report results (updated, skipped, errors)

The skill uses the built-in `read_skill_file` tool to read the metadata library from the bundle.

### Tool (`tool.py`)

The tool provides three methods:
- `list_models()` — list all workspace model records (paginated)
- `get_model(model_id)` — get a single model record
- `update_model_metadata(model_id, name, description, avatar_path)` — read-modify-write with verification

Key features:
- **Read-modify-write pattern**: reads the full record, changes only name/description/avatar, writes back
- **Read-back verification**: after writing, reads the record again to confirm the write stuck
- **Fail-closed avatar resolution**: if an avatar path is not published — not in the
  keys-only `AVATAR_PATHS` list, or a definitive 404/410 on its URL — the call fails
- **Idempotent**: if the record already matches the requested state, returns "unchanged"
- **Dry run support**: when `dry_run` Valve is true, reports what would change without writing

The tool injects the published avatar **paths** as a keys-only `AVATAR_PATHS` list in the
tool body — no image bytes. The images stay in the repo and are written to
`meta.profile_image_url` as `avatar_base_url`-rooted URLs. `install.py` replaces the empty
`AVATAR_PATHS` table with the real one at install time.

### Metadata Library (`skill/models/`)

Organized by model family (provider segment):
```
skill/models/
  qwen/
    metadata.json
    default.png
  google/
    metadata.json
    default.png
    gemini.png
  meta/
    metadata.json
    default.png
  anthropic/
    metadata.json
    default.png
```

Each `metadata.json` maps model id suffixes to metadata:
```json
{
  "qwen4-35b-a3b": {
    "name": "Qwen: Qwen 4 35B-A3B",
    "description": "...",
    "avatar": "./models/qwen/default.png"
  }
}
```

## Model ID Matching

Model IDs are normalized before matching:
1. Strip leading `~` (alias marker)
2. Strip trailing `:free`, `:batch`, `:extended` suffixes (repeated)
3. Lowercase
4. Split on the first `/` into provider and family
5. Provider is folded to folder key: lowercase, `.` and `_` → `-`, spaces → `-`

Examples:
- `~openai/gpt-oss:free` → provider `openai`, family `gpt-oss`
- `Google/Gemini-3.1-Pro` → provider `google`, family `gemini-3.1-pro`
- `z.ai/Model` → provider `z-ai`, family `Model`
- `LG AI/Model` → provider `lg-ai`, family `Model`

## Avatar Resolution

1. If the metadata entry has an `avatar` path (not null), use it
2. Otherwise, use the family's `default.png` — passed unconditionally; whether it exists
   is enforced by the tool's fail-closed lookup, not checked by the agent
3. On an avatar failure the call fails closed; re-call with `avatar_path: null` so name +
   description still land, and report the model under Skipped (`no avatar`)

The tool builds each avatar URL from the keys-only `AVATAR_PATHS` list:
`normalize_avatar_key()` lowercases the path and strips prefixes (`./`, `skill/`), then
`urllib.parse.quote(key, safe="/")` joins it onto the `avatar_base_url` Valve. Default base:
`https://raw.githubusercontent.com/jwmarb/open-webui-quality-improvements/main/open-webui-auto-model-metadata/skill`
(no trailing slash).

## Installation

`install.py` performs:
1. Build the skill bundle from `skill/` — **text only** (`SKILL.md` + `models/*/metadata.json` +
   `models/AVATAR_SOURCES.md`; images are skipped, not an error)
2. Build the tool content by injecting the keys-only `AVATAR_PATHS` table
3. Create or update the tool via `/api/v1/tools/create` or `/update`
4. Set the tool's Valves (base_url, jwt, dry_run, avatar_base_url) — only fill in missing values, never overwrite operator settings; `probe_avatars` is not installer-set and stays at the tool's default (true)
5. Create or update the skill via `/api/v1/skills/create` or `/update`
6. Report created/updated/unchanged for each resource

The installer is idempotent and supports:
- `--dry-run` — show what would change without writing
- `--uninstall` — delete the tool and skill
- `--private` — don't grant read access to every user
- `--skip-jwt-valve` — don't copy the installer credential into the tool's jwt Valve
- `--verify-avatars` — HEAD every avatar URL and fail, listing any not published on the
  default branch

## Testing

Offline tests in `tests/`:
- `test_tool_logic.py` — tests pure functions in tool.py (ID normalization, avatar URL
  building, form building) and the avatar probe gate (urlopen patched: fail-closed on 404,
  fail-open on transport errors, failure budget, and the no-Authorization JWT-leak guard)
- `test_install.py` — tests install.py against an in-process FakeApi

Avatar files are guarded by a web-safe magic-bytes check (PNG/JPEG/GIF/WEBP signatures).

Run tests:
```bash
PYTHON=~/.conda/envs/open-webui/bin/python ./run_tests.sh
```

## Conventions

- **Standard library only**: shipped scripts (tool.py, install.py) import only Python's standard library plus pydantic (for Valves, which Open WebUI provides)
- **Authoring-time tools may use Pillow**: `tools/seed_avatars.py` uses Pillow to convert WEBP → PNG, but this is not shipped
- **Vendored plumbing**: install.py's credential/HTTP/TLS block is a vendored copy from open-webui-subagents/install.py (ADR-0001)
- **Idempotent installs**: re-running install.py is safe and keeps operator changes
- **Never create model records**: the skill and tool only update existing workspace model records

## Limitations

- Open WebUI 0.12.3 silently rejects invalid avatars (including SVG) with HTTP 200 — read-back verification is mandatory
- The server does no content check on an http `profile_image_url`: a 404 URL is accepted and
  stored, so the model shows a broken image rather than an error — that is why `probe_avatars`
  exists (the tool HEADs each URL before writing; `install.py --verify-avatars` checks ahead)
- Avatar rendering has a runtime dependency on the public repo: the operator's browser must
  reach `raw.githubusercontent.com`
- `ENABLE_PROFILE_IMAGE_URL_FORWARDING` must be true (the env default) — with it false,
  Open WebUI answers http avatar URLs with the default image, silently
- No automatic avatar fetching from the web — the library is curated in git
- No complex merge conflict resolution — the agent asks the user to choose
- No changes to model parameters, access grants, or capabilities
- Skill bundles are stored as DB JSON, never on disk

## Future Work

- Live integration tests against a running Open WebUI instance
- Automated avatar harvesting from a running instance (read-only)
- More family-specific avatars (currently seeded from ~/Nextcloud/Model Providers)
- (Done — do not re-plan) Open WebUI 0.13.3's collection-wide changes are already handled: `is_active` at install.py:498-499, sharing via `/access/update` at :519, and the `/toggle` re-enable at :525
