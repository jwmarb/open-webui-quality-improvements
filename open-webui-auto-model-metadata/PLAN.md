# Auto Model Metadata — implementation plan (working document)

Spec: `docs/superpowers/specs/2026-12-06-open-webui-auto-model-metadata-design.md`
Target: Open WebUI 0.12.3 · stdlib-only shipped scripts · repo conventions per `AGENTS.md`

## Status

- [x] Skeleton + this plan
- [x] `tool.py` — companion Tool (Valves: base_url, jwt, dry_run; AVATARS table appended by install.py) — **Superseded 2026-12-06: Valves now also include `avatar_base_url` + `probe_avatars`; install.py injects the keys-only `AVATAR_PATHS` list.**
- [x] `skill/SKILL.md` + `skill/models/<family>/metadata.json` + avatars (qwen, google, meta, anthropic seeds)
- [x] `install.py` — skill bundle + tool registration, --uninstall, idempotent
- [x] `tests/` + `run_tests.sh` — offline suites (66 tests, all passing)
- [x] README.md, AGENTS.md, .env.example, .gitignore, LICENSE
- [x] Verify: py_compile, offline tests green, install --dry-run against fake
## Verified API contract (0.12.3, from .firecrawl/src/owui-v0.12.3)

- Read record: `GET /api/v1/models/model?id=<id>` → {id, name, meta{description, profile_image_url, ...}, params, base_model_id, is_active, access_grants, version_id, ...}
- Write: `POST /api/v1/models/model/update` body = whole record minus server-internal keys (version_id never sent).
  `meta` is replaced wholesale → read-modify-write mandatory. Omitted profile_image_url/voice_avatar/background_image_url are preserved by the router when not in model_fields_set, but other meta keys (description, capabilities, tags...) are NOT — always resend the full meta.
- Missing record → 401 (not 404). No create here; only update existing records.
- Avatar validation (`utils/validate.py`): `data:image/{png,jpeg,gif,webp};base64,...` OK; SVG silently coerced to None with HTTP 200 → read-back verification mandatory.
- List: `GET /api/v1/models/list?page=N` (30/page, paginated; profile_image_url stripped from list items; single GET returns it).
- Tools: `POST /api/v1/tools/create` {id, name, content, meta:{description}, access_grants}; valves via `POST /api/v1/tools/id/{id}/valves/update` with the valve fields at the **top level** of the body — the server builds `Valves(**form_data)` and **REPLACES** the stored dict (a `{"valves": {...}}` wrapper is silently ignored; corrected 2026-12-06 after a live 0.13.5 deploy no-op'd with HTTP 200); update via `/update`; delete `/delete`. Tool id must be `isidentifier()` (lowercased server-side).
- Skills: `POST /api/v1/skills/create` {id, name, description, files:[{path, content, encoding?}]}; update needs `expected_version_id` (read via `GET /api/v1/skills/id/{id}`); delete `/id/{id}/delete`. Binary files allowed as `encoding: "base64"` (MAX_FILE_BYTES 10MB, MAX_SKILL_BYTES 50MB, MAX_FILES 1000).

## Contracts between modules

- `tool.py` defines `class Tools` with `class Valves(BaseModel)`: `base_url: str = "http://localhost:8080"`, `jwt: str = ""`, `dry_run: bool = True`. **Superseded 2026-12-06: also `avatar_base_url: str` (published-repo raw URL) and `probe_avatars: bool = True`.**
  Methods (sync, urllib): `list_models()`, `get_model(model_id)`, `update_model_metadata(model_id, name, description, avatar_path)`.
  Avatar table: module-level `AVATARS: dict[str, str]` mapping normalized relpath (e.g. `models/qwen/default.png`) → base64 string. Source file has an empty table + marker comment; install.py appends the real table. **Superseded 2026-12-06: `AVATAR_PATHS` keys-only list + `raw.githubusercontent.com` URLs.**
- `install.py` imports nothing from tool.py; it reads tool.py as text, appends the AVATARS table before `class Tools:` marker, uploads. **Superseded 2026-12-06: `AVATAR_PATHS` keys-only list + `raw.githubusercontent.com` URLs.**
- Metadata library: `skill/models/<family>/metadata.json` = {model_id_suffix: {name, description, avatar}}; avatar is repo-relative path under skill/ or null.
- Avatar resolution (shared logic, implemented in tool.py + mirrored in tests): entry avatar path → family `default.*` → skip (null avatar, keep existing). **Superseded 2026-12-06: the family default is passed unconditionally; the tool's keys-only `AVATAR_PATHS` lookup is the gate — unpublished paths fail closed, the run re-calls with `avatar_path: null` and reports `no avatar`.**

## Model id matching (left to builder — decided here)

- Normalize served/record id: strip leading `~`, strip trailing `:free`/`:batch`/`:extended` (repeated), lowercase.
- Split on FIRST `/`: provider segment (folder key: lowercase, `.`/`_` → `-`) + family part.
- Metadata key = family part as-is (lowercase). No cross-vendor guessing. No `/` → skip `no provider segment`.
- Family folder lookup: exact segment, else `.`/`_`→`-` fold. Miss → skip `no family folder`.
