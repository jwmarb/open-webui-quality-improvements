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
- **Fail-closed avatar resolution**: if an avatar path is not in the embedded library, the call fails
- **Idempotent**: if the record already matches the requested state, returns "unchanged"
- **Dry run support**: when `dry_run` Valve is true, reports what would change without writing

The tool embeds the avatar library as base64 in the tool body. `install.py` replaces the empty `AVATARS` table with the real one at install time.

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
2. Otherwise, use the family's `default.png` if it exists
3. Otherwise, pass `null` to leave the existing avatar untouched

The tool resolves avatar paths against its embedded `AVATARS` table. Paths are normalized (lowercase, no leading `./`, no `skill/` prefix).

## Installation

`install.py` performs:
1. Build the skill bundle from `skill/` (text files as text, images as base64)
2. Build the tool content by embedding the avatar library
3. Create or update the tool via `/api/v1/tools/create` or `/update`
4. Set the tool's Valves (base_url, jwt, dry_run) — only fill in missing values, never overwrite operator settings
5. Create or update the skill via `/api/v1/skills/create` or `/update`
6. Report created/updated/unchanged for each resource

The installer is idempotent and supports:
- `--dry-run` — show what would change without writing
- `--uninstall` — delete the tool and skill
- `--private` — don't grant read access to every user
- `--skip-jwt-valve` — don't copy the installer credential into the tool's jwt Valve

## Testing

Offline tests in `tests/`:
- `test_tool_logic.py` — tests pure functions in tool.py (ID normalization, avatar resolution, form building)
- `test_install.py` — tests install.py against an in-process FakeApi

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
- No automatic avatar fetching from the web — the library is curated in git
- No complex merge conflict resolution — the agent asks the user to choose
- No changes to model parameters, access grants, or capabilities
- Skill bundles are stored as DB JSON, never on disk

## Future Work

- Live integration tests against a running Open WebUI instance
- Automated avatar harvesting from a running instance (read-only)
- More family-specific avatars (currently seeded from ~/Nextcloud/Model Providers)
- (Done — do not re-plan) Open WebUI 0.13.3's collection-wide changes are already handled: `is_active` at install.py:451-452, sharing via `/access/update` at :472, and the `/toggle` re-enable at :478
