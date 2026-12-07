# Auto Model Metadata

Apply humanized names, researched descriptions, and family avatars to every model in an Open WebUI instance.

## What it does

This extension gives every model in your Open WebUI instance:

- **Humanized names** following the pattern "Brand: Model Name" (e.g., "Qwen: Qwen 4 35B-A3B")
- **Useful descriptions** researched from OpenRouter, HuggingFace, or the model's own documentation
- **Family-specific avatars** (vendor logos or family icons like Gemini vs Gemma)

The metadata library is versioned in git and can be updated independently. When invoked, the skill checks for updates to this library, pulls changes from the repository, and applies the metadata to all models in the Open WebUI instance.

## Installation

### Prerequisites

- Open WebUI 0.12.3 or later
- Python 3.8+ (standard library only — nothing to `pip install`)
- Admin credentials for your Open WebUI instance

### Install the skill and tool

```bash
cd open-webui-auto-model-metadata
python install.py --base-url https://your-instance.com --email admin@example.com
```

Or with a token:

```bash
python install.py --base-url https://your-instance.com --token sk-your-admin-token
```

The installer will:
1. Register the skill `auto-model-metadata` via `/api/v1/skills/create`
2. Register the tool `model_metadata_tool` via `/api/v1/tools/create`
3. Set the tool's Valves: `base_url`, `jwt` (admin-only), `dry_run` (default: true), and `avatar_base_url` (defaults to the published repo's raw URL). `probe_avatars` is not installer-set — it stays at the tool's default (true)

### Configure credentials

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

The `.env` file should contain:

```
OPENWEBUI_URL=https://your-instance.com
OPENWEBUI_TOKEN=sk-your-admin-token
OPENWEBUI_EMAIL=admin@example.com
OPENWEBUI_PASSWORD=your-password
OPENWEBUI_CA_BUNDLE=/path/to/ca.crt
```

Credential precedence: CLI flags > environment variables > `.env`

## Usage

### Invoke the skill

Once installed, invoke the skill in a chat:

```
@auto-model-metadata
```

The skill will:
1. Check for library updates
2. List all models in the instance
3. Match each model to its metadata
4. Update the model's name, description, and avatar
5. Report results

### Dry run vs. apply

By default, the tool's `dry_run` Valve is set to `true`, which means the skill will report what it would change without actually writing anything.

To apply changes:
1. Go to Admin Panel → Tools → Model Metadata Tool
2. Set the `dry_run` Valve to `false`
3. Re-invoke the skill

### Update the metadata library

1. Edit `skill/models/<family>/metadata.json` to add/modify entries
2. Add avatar images to the family folder (PNG, JPEG, GIF, or WEBP — no SVG)
3. Commit and push to git — avatar images are served to the instance by URL from
   `raw.githubusercontent.com`, so they must be pushed to the **default branch**; an
   unpushed image 404s. `python install.py --verify-avatars` checks: it HEADs every
   avatar URL and fails, listing any not published on the default branch
4. Re-run `install.py` to update the skill bundle in Open WebUI
5. Re-invoke the skill to apply the updates

## Metadata structure

Each family folder contains a `metadata.json`:

```json
{
  "qwen4-35b-a3b": {
    "name": "Qwen: Qwen 4 35B-A3B",
    "description": "Alibaba's efficient MoE model with 3B active parameters. Suited for coding, agents, and long-running tasks. Reads images and video. Reasoning on by default.",
    "avatar": "./models/qwen/qwen4-35b-a3b.png"
  },
  "qwen3.8-flash-next": {
    "name": "Qwen: Qwen 3.8 Flash Next",
    "description": "Fast, efficient model for quick tasks. Optimized for low latency and high throughput.",
    "avatar": null
  }
}
```

- **Key**: The model id suffix after the provider (e.g., `qwen4-35b-a3b` for `qwen/qwen4-35b-a3b`)
- **name**: Humanized name in "Brand: Model Name" format
- **description**: One-line description (~100-140 chars), researched from OpenRouter/HuggingFace
- **avatar**: Relative path to avatar file, or `null` to use family default

## Avatar resolution

1. Check if the model has a specific entry in `metadata.json` with an `avatar` path
2. If `avatar` is `null` or the model isn't in metadata, use the family's `default.png`
3. The tool fails closed on a path that is not published — the run reports `no avatar`
   and applies name + description

## Limitations

- Only updates existing model records — never creates new ones
- Avatars must be PNG/JPEG/GIF/WEBP, never SVG (0.12.3 rejects SVG)
- Avatars are external URLs: the operator's browser must be able to reach GitHub
  (`raw.githubusercontent.com`), and the instance must run with
  `ENABLE_PROFILE_IMAGE_URL_FORWARDING=true` (the env default) — with it off, Open WebUI
  answers http avatar URLs with the default image, silently
- No automatic fetching of avatars from the web during execution
- No complex merge conflict resolution (agent asks user to choose)
- No changes to model parameters, access grants, or capabilities

## Troubleshooting

### "Avatar was rejected" error

Open WebUI 0.12.3 silently rejects invalid avatars (including SVG). Make sure your avatar files are PNG, JPEG, GIF, or WEBP format.

Note that a 404 avatar URL *is* accepted and stored by the server — the model then shows a
broken image rather than an error. That case is caught by `install.py --verify-avatars` or
by the tool's `probe_avatars` Valve (default on), which HEADs each URL before writing.

### "JWT expired" error

If the tool reports an HTTP 401/403 error, the `jwt` Valve has expired. Refresh it:
1. Go to Admin Panel → Tools → Model Metadata Tool
2. Update the `jwt` Valve with a fresh admin JWT or API key

### Models not updating

Check that:
1. The models have workspace records (Admin Panel → Workspace → Models)
2. The tool's `dry_run` Valve is set to `false`
3. The models are in a family folder that exists in `skill/models/`

## Uninstall

```bash
python install.py --uninstall --base-url https://your-instance.com --email admin@example.com
```

This removes the skill and tool. Model records are never touched by the installer; any names, descriptions, or avatars it applied stay as they are.

## License

MIT
