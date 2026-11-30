# Open WebUI Model Autoconfig — Design

Date: 2026-11-25 · Status: for approval · Size: project (new self-contained folder)

## Intent

Every model in an Open WebUI instance shows up in the picker as a raw route id —
`qwen/qwen3.8-flash-next`, `google/gemini-3.1-pro` — with the vendor's default icon or
none. This skill gives every model a **humanized name**, a **one-line description**, and
the **right brand avatar** (vendor logo where the model carries the vendor's name, family
icon where the family has its own branding: Gemini vs Gemma, GPT vs o, Phi vs MAI).

It runs in two places with the same brain:

- **A harness** (Claude Code, pi, any agent with a filesystem and a shell) — the agent runs
  the scripts, reads the decisions, and performs the API writes.
- **Inside Open WebUI** — the skill is installed as a Skill, and a companion **Tool**
  that holds the operator's JWT in a Valve performs the writes in the server process.

### Why

The user maintains a personal instance with ~40 models across ~25 providers and reads the
model picker constantly. Raw ids cost them attention every day, and mismatched icons make
"which Gemini is this" a puzzle. The avatar set is already curated by hand in
`~/Nextcloud/Model Providers`; this makes it an applied, versioned part of the repo instead
of a folder of files pasted in one model at a time.

## Goals

- One command produces, for every model in scope, a proposed `{name, description, avatar}`
  triple **and the reason it chose that avatar** (keyword / override / provider default).
- Avatar selection is **deterministic and fail-closed**: keyword match on the file stem,
  conflicts refuse to resolve until an explicit override exists.
- Names come from a live lookup (OpenRouter first, Hugging Face for open-weights) cached in
  a manifest the agent edits; offline runs use the cache.
- Writes are **non-destructive**: everything about a model except `name`,
  `meta.description`, `meta.profile_image_url` is sent back byte-for-byte as it was read.
- Every write is **verified by reading it back** — a rejected avatar in 0.12.3 is a silent
  `null` with an HTTP 200.
- Standard-library-only Python, per this repo's convention. Nothing to `pip install` on the
  operator's machine or on the server.
- Idempotent: re-running reports `created / updated / unchanged` and changes nothing.

## Non-goals

- **No new model records.** Only models that already have a workspace record (Admin Panel →
  Workspace → Models) are touched. Served ids with no record are listed as `skipped: no
  record`, never created. *(user's decision)*
- No changes to `params`, `access_grants`, `capabilities`, actions, filters, or knowledge.
- No shell access, no patched frontend, no DB access, no server-side file placement.
- No icon design work at run time: the library is curated in git, not fetched per run.

## Anti-goals

- A model silently ending up with the wrong icon because two keywords matched.
- A model silently losing its avatar because an SVG was rejected and nothing read it back.
- Megabytes of base64 avatar data flowing through an agent transcript.
- A run that needs the network for every retry.

## Constraints (verified, with sources)

All verified against Open WebUI **v0.12.3** (tarball `codeload.github.com/open-webui/open-webui/tar.gz/refs/tags/v0.12.3`) and the live OpenRouter API on 2026-11-25.

1. **Display name** is the record's `name`. **Avatar** is top-level `meta.profile_image_url`
   — not `info.meta.*`; `info` is synthetic, built at read time (`models/models.py:143-167`).
2. **`POST /api/v1/models/model/update` replaces `meta` and `params` wholesale.** Omitted
   `meta` keys become `None` (`ModelMeta` has `extra='allow'`, `model_dump()` emits every
   default). Read-modify-write is mandatory. There is **no** `/models/id/{id}/update` in
   0.12.3; the id travels in the body. Preserved-when-omitted: `base_model_id`, `is_active`,
   `access_grants`, and `profile_image_url`/`background_image_url`/`voice_avatar`
   (`routers/models.py:1190-1210`).
3. **A rejected `profile_image_url` is coerced to `None` and the request still returns 200.**
   Spike-proved: SVG data URI, `/api/v1/files/<uuid>/content`, and `javascript:` all yield
   `field=None` with no exception. Accepted: `data:image/{png,jpeg,gif,webp};base64,…`,
   absolute `http(s)://…`, `''`, `/static/…`-style exact paths,
   `/api/v1/users/{id}/profile/image`. **SVG is rejected** unless the operator adds
   `image/svg+xml` to `PROFILE_IMAGE_ALLOWED_MIME_TYPES` (`utils/validate.py:35-96`).
4. **The picker does not read `meta.profile_image_url` from JSON**; it GETs
   `/api/v1/models/model/profile/image?id=…` (`ModelItem.svelte:101`), which streams a data
   URI or 302s an `http` URL when `ENABLE_PROFILE_IMAGE_URL_FORWARDING` is on (default).
   There is **no** `/api/v1/images/{hash}` endpoint in 0.12.3.
5. **Update needs owner, a `write` grant, or admin** → else `400 ACCESS_PROHIBITED`. A
   missing record answers `401`, not 404. `version_id` is server-internal; the client never
   sends it (a stale read races into `409 version_conflict`).
6. **OpenRouter answers unauthenticated** (`GET /api/v1/models`, 474 models, ~920 KB):
   `name` is already `"<Brand>: <Model Name>"`, plus `canonical_slug`, `hugging_face_id`,
   `description`, `created`, `alias_target`. **No logo/icon field exists in any OpenRouter
   JSON API.** Id shapes to normalize: 19 `~`-prefixed aliases, 96 `:batch`, 11 `:free`,
   7 `openrouter/*` routers. Both ids in the user's example 404 verbatim
   (`qwen/qwen3.8-flash-next` → `qwen/qwen3.8-flash`, whose `hugging_face_id` is
   `Qwen/Qwen3.8-Flash-Next`).
7. **88 of 474 name prefixes differ from the id's provider segment** (`z-ai`→`Z.ai`,
   `mistralai`→`Mistral`, `x-ai`→`SpaceXSI`/`xAI`, `meta-llama`→`Meta`, `liquid`→`LiquidAI`,
   `ricursiveai`→`Ricursive`). Avatar folders are keyed by **provider segment**, brand names
   come from a separate measured map — the two must not be conflated.
8. **Logos**: brand marks at `openrouter.ai/images/icons/brands/{segment}.svg` (verified 200
   `image/svg+xml` for 48/60 segments); model-**family** marks only at
   `cdn.jsdelivr.net/npm/@lobehub/icons-static-svg` (both `gemini.svg` and `gemma.svg`
   verified, and they are different images). OpenRouter serves no PNGs;
   `logo.clearbit.com` no longer resolves.
9. **Inside Open WebUI, an agent cannot call Open WebUI's own API.** Skill bundles are DB
   JSON, never on disk — `utils/skill_files.py:1` says plainly *"Paths are virtual; packages
   are never extracted to disk."* Binary files *are* allowed in a bundle
   (`{"path","content","encoding":"base64"}`; `MAX_FILE_BYTES` 10 MB, `MAX_SKILL_BYTES` 50 MB,
   `MAX_FILES` 1000, `utils/skill_files.py:19-22`), but the only reader is the built-in
   `read_skill_file` tool (`tools/builtin.py:3561`), which hands text to the **model**
   `SKILL_CONTENT_MAX_CHARS = 20_000` characters at a time (`utils/skill_files.py:23`). So a
   bundled avatar library is readable by an in-instance agent and unusable for writing: bytes
   could only reach the API by transiting the transcript. The Code Interpreter sandbox sees
   neither the skill files nor the instance's credentials. Only a Function/Tool `exec()`s in
   the server process with host filesystem and network, and it may keep a secret in an
   admin-only Valve. Hence the companion Tool (Approach A), which owns its own copy of
   `providers/` rather than reading the skill bundle.
10. **Frontend sizing precedent:** Open WebUI's own model editor downscales uploads to
    250×250 WebP q≈0.8 and leaves GIF/WEBP untouched (`ModelEditor.svelte:919-963`). Library
    images follow that budget; `PROFILE_IMAGE_MAX_DATA_URI_SIZE` defaults to no cap, so
    restraint here is voluntary and protects the operator's Postgres/Redis.
11. **The operator's live instance (`chat.jwmarb.com`, measured 2026-11-25, read-only GETs
    only) is already ~90 % branded.** 44 served ids across 18 provider segments, **all 44
    already have a workspace record** and a `Brand: Model Name` name
    (`Qwen: Qwen3.8 Flash Next`, `Z.ai: GLM 5.3 Flash`); descriptions exist and run **74 to
    1007 characters**. Of the 35 avatars then readable, **19 are byte-identical to files in
    `~/Nextcloud/Model Providers`** (so that folder is the hand-paste source), **15 are not
    in it** — and are already family-distinct (Anthropic Haiku 11938 B ≠ Opus 12506 B; Meta
    Muse Spark 9046 B ≠ Llama 8444 B; none match HuggingFace org avatars). One model
    (`amazon/nova-pro-v1`) has **no avatar**, and there is no Amazon mark in the curated
    folder. One record (`qwen-qwen-38-27b-non-reasoning`, a bare id) has a `base_model_id`, so
    it is a preset.
    *Consequence:* this is a **converge-to-a-curated-library** tool, not a brand-a-blank-
    instance tool. The library must be seeded by harvesting what is installed, or the skill
    would overwrite 15 hand-chosen family distinctions with generic vendor marks. Live
    verification is authorized, **staged: one model, operator inspects, then the rest**.

## Approaches considered

**A — Local skill + companion Tool. (chosen)** `resolve.py` decides
`model → {name, description, avatar, reason}` from the checked-in library plus overrides;
`lookup.py` maintains the cached name manifest from live sources; the agent performs the
name/description writes over HTTP with the operator's JWT and shells out to `apply.py` for
image bytes; `install.py` registers a Skill bundle and one **Tool** whose Valve holds the JWT,
so the same brain works from inside the instance. A Tool — not a Function — is the artifact
an in-instance agent can actually call (`/api/v1/tools/create`, Valves at
`routers/tools.py:758-800`), and the Tool ships the **same fail-closed rules as code** (it
carries `resolve.py`'s matcher and refuses a conflicting avatar), so determinism does not
depend on the model's judgment. *Trades:* one extra generated artifact (the Tool) and a
duplicated write path to keep honest. *Buys:* the only mechanism that can actually write from
inside Open WebUI (constraint 9).

**B — Pure skill, no server code.** `SKILL.md` + the two scripts, nothing installed.
*Trades:* fails the "invoked in Open WebUI" requirement outright — an in-instance agent has
no credentials and no filesystem (constraint 9). Rejected.

**C — Everything server-side.** One Tool embeds the library and does match-and-write in
a single call; `SKILL.md` is a thin front door. *Trades:* the matcher stops being a script a
harness can run, and every library edit becomes a reinstall. Rejected: the deterministic
local matcher is the part the user specified most precisely.

### Sub-decisions taken with the user

- **Family icons** are sourced from the web by me and checked in alongside the user's
  provider logos — not provider-level-only, not fetched per run.
- **Names** are looked up live *and* cached in a manifest that the agent creates and edits.
- **Scope** is limited to records that already exist in the Admin Panel.
- **Description** is one tight line, ~100–140 characters, derived from the provider blurb.
- **Who writes**: the agent posts `name` + `description` itself (a few hundred bytes, and
  the place judgment lives); a helper script posts **image bytes**, so multi-kilobyte base64
  never transits a transcript.
- **Conflicts**: the resolver fails closed and lists them; the agent must ask the operator
  and record the answer in `overrides.json` before applying.
- **Library is harvested, not assumed.** The instance's currently-installed avatars are
  dumped (read-only) into `providers/` as the seed library, sha256'd, and reconciled with the
  curated Nextcloud folder; the curated folder fills only the genuine gaps. Every file records
  its origin in `provenance.json`.
- **Descriptions are shortened to one tight line, everywhere** — the operator accepted that
  up to 1007 characters of existing prose gets replaced on ~35 models, so `apply.py` backs
  every record up first and `--restore` is the undo.
- **Bare ids stay unbranded.** A served id with no `/` gets `skipped: no provider segment`
  and is listed; no cross-vendor token guessing.
- **Live verification is authorized on `chat.jwmarb.com`, staged one-model-then-rest.**

## Design

### Folder layout

```
open-webui-model-autoconfig/
├── SKILL.md              # front matter + the agent's operating procedure
├── README.md             # human docs, house style
├── AGENTS.md             # nested knowledge base, per repo convention
├── LICENSE               # MIT, per repo convention
├── .env.example          # OPENWEBUI_URL / OPENWEBUI_TOKEN / … (shared shape)
├── .gitignore            # .env, __pycache__, cache/
├── owui.py               # the Open WebUI HTTP contract: Api, credentials, image sniffing
├── resolve.py            # model -> {name, description, avatar, reason}; pure, fail-closed
├── lookup.py             # live name/brand resolution -> manifest.json, cache/
├── harvest.py            # GET-only dump of installed avatars -> providers/ + provenance
├── build_library.py      # authoring-time: curated folder -> providers/ (may use Pillow)
├── apply.py              # read-modify-write one or many records + verify; backup/restore
├── install.py            # register Skill bundle + companion Tool; --uninstall
├── tool.py               # the companion Open WebUI Tool (Valve-held JWT, same matcher)
├── run_tests.sh          # offline pytest, conda owui python, PYTHON= override
├── overrides.json        # model id or glob -> exact image path   (conflict answers)
├── brands.json           # provider segment -> brand display name + aliases (measured)
├── provenance.json       # every library file: source, origin, sha256, bytes, superseded
├── manifest.json         # cached {name, description, source, checked} per model id
├── tools/                # authoring-only helpers (fetch_icons.py) — never imported at run time
├── cache/                # openrouter.json etc. — gitignored, regenerable
├── providers/
│   ├── google/
│   │   ├── default.webp
│   │   ├── gemini.webp
│   │   └── gemma.png
│   └── qwen/
│       └── default.webp
└── tests/
```

`providers/` is keyed by the **provider segment** of the model id, lowercased, with `.` and
`_` folded to `-` (`lg-ai`, `z-ai`, `xiaomi-mimo`). `default.*` is the provider fallback and
is never a keyword candidate. Every other file's **stem is a keyword**: `gemini.webp` matches
a model whose id contains the token `gemini`. No SVGs are checked in as avatars
(constraint 3); rasterization happens once, at authoring time.

### Avatar resolution (`resolve.py`)

Pure, offline, no network, no credentials. Given one or more model ids:

1. **Normalize** the id: strip a leading `~` (follow `alias_target` when known), drop a
   `:free`/`:batch`/`:extended` suffix, split on the **first** `/` into `segment` and
   `family-part`. Tokenize the family-part on `-`, `_`, `.`, `/`, and digit/letter
   boundaries, lowercased.
2. **Locate the provider folder** by segment. Missing folder → `unresolved: no provider`,
   with the segments that *do* exist offered as suggestions. Never guess across vendors.
   An id with **no `/` at all** (the operator has one: `qwen-qwen-38-27b-non-reasoning`) is
   `skipped: no provider segment` — reported, never token-matched against every folder.
3. **Match keywords**: the folder's non-`default` stems that appear as tokens (multi-token
   stems like `mistral-large` match as a token run). One hit → `reason: keyword`. Zero hits
   → the folder's `default.*` → `reason: default`; if there is no `default`, `unresolved: no
   default` rather than a wrong icon.
4. **Conflicts**: two or more independent stems → `conflict: [...]` and **no avatar chosen**.
   Nested hits are not a conflict: when one matched stem is a token-run prefix of another
   (`gpt` inside `gpt-oss`), the longest wins, `reason: keyword-longest`. This keeps
   `claude` vs `haiku` a question for the operator while `gpt` vs `gpt-oss` is arithmetic.
5. **Overrides beat everything.** `overrides.json` maps a model id **or a glob**
   (`openai/gpt-oss*`) to an exact path under `providers/`. First exact match, then first
   glob in file order; `reason: override`. The target must exist on disk — a stale override
   is a hard error, not a fallback.
6. Output is one JSON document on stdout: per model `id`, `segment`, `folder`, `name`,
   `description`, `avatar` (repo-relative path), `reason`, `matched`, plus top-level
   `conflicts`, `unresolved`, `no_record` sections. Exit code is non-zero while any conflict
   or unresolved item remains, so an agent cannot mistake a partial answer for a clean run.
   Instance-derived sections (`no_record`, presets, `write_access`) come from an **optional
   `--inventory inventory.json`** produced by `lookup.py --inventory`; with no inventory file
   the resolver stays pure-offline and simply omits those sections.

The resolver reports a **proposed** name and description from the manifest; it never
invents either. An empty manifest entry surfaces as `needs_lookup: true`, which is the
agent's cue to run `lookup.py` or research the model and edit `manifest.json`.

### Name and description (`lookup.py`, `manifest.json`)

`lookup.py` fetches the OpenRouter index once into `cache/openrouter.json`, then for a model
id resolves in this order: exact id → `~`-stripped → suffix-stripped → `canonical_slug` →
case-insensitive `hugging_face_id` → family-normalized match requiring a unique hit, else
the newest by `created`. It records `name` (from `alias_target.name` or `name`), the brand
prefix, the raw blurb, and `source`. Nothing found → it tries Hugging Face search
(`api/models?search=`), rejecting quant re-uploads (`mradermacher`, `unsloth`, `bartowski`,
`TheBloke`, `*GGUF*`), then ModelScope by detail endpoint. Still nothing → the entry stays
empty and `resolve.py` reports `needs_lookup`, so a local id like `occamy-1.0` is *reported*,
not guessed.

**The committed name is id-derived, not OpenRouter-verbatim** — the user's own example
(`qwen/qwen3.8-flash-next` → `Qwen: Qwen 3.8 Flash Next`) keeps the `Next` that OpenRouter's
`name` drops and splits the `Qwen3.8` hump OpenRouter glues. So `manifest.json` stores both
`openrouter_name` (as fetched, for provenance) and `name` (the humanized form the skill
applies). Humanize = brand from `brands.json` + title-cased tokens of the family-part, with
version numbers kept intact (`3.8`, `v1`, `31b`→`31B`, `a3b`→`A3B`) and marketing suffixes
kept (`Preview`, `Next`, `Thinking`) but route noise dropped (`it`, `instruct`, `gguf`,
`contributor`, dated slugs like `2507`). Where a plain id-derived name reads wrong, the
agent edits `manifest.json` by hand — the manifest is the authority, and the file is the
audit trail: `source`, `checked` date, and `openrouter_name` per entry.

**Description**: OpenRouter's blurb is the raw material; the **first sentence, trimmed to
≤140 characters**, is the default proposal, and the agent is expected to rewrite it into one
plain line rather than ship marketing prose verbatim. `lookup.py` never truncates mid-word
and records `description_source: "openrouter+trimmed"` so a hand-written line reads as
hand-written (`description_source: "agent"`).

### Writing (agent-driven, `apply.py` for image bytes)

`resolve.py`'s output is a work list, not a diff to apply blindly. The agent is expected to
read it, research the `needs_lookup` entries, ask about every `conflict`, and then apply.

- **Names and descriptions** are posted by the agent itself, as specified:
  `GET /api/v1/models/model?id=` → change `name` and `meta.description` in the returned
  record → `POST /api/v1/models/model/update` with the whole record back. The exact JSON is
  printed by `resolve.py` so the agent edits a handful of fields, not a document.
- **Image bytes** go through `apply.py --avatar` because base64 must not transit a
  transcript (constraint 10; anti-goal 3). It does the same read-modify-write, with one
  `meta` key changed, using `Authorization: Bearer <jwt>`.
- **Field ownership is explicit**, because the rule above (agent posts the text, script posts
  the bytes) would otherwise be contradicted by a bulk mode. `apply.py` touches **avatars
  only** unless told otherwise: `--fields` defaults to `avatar`; `--fields
  name,description,avatar` is the headless, no-agent-in-the-loop path. The tally and the
  backup entries cover exactly the fields named. `--dry-run` prints `would set` lines and
  changes nothing; `--limit N` supports the staged rollout the operator asked for.
- **Backup before write**: every touched record's full pre-state is appended to
  `backup/model-<id>-<utc>.json` before it is modified, and `apply.py --restore <dir>` puts a
  record back verbatim. (Open WebUI also keeps its own `ModelHistory` rows; this is the
  belt.)
- **Verify after write**: re-read the record and compare `name`, `meta.description`, and the
  presence of `meta.profile_image_url`; then GET
  `/api/v1/models/model/profile/image?id=` and compare the served bytes' sha256 with the
  source file. A mismatch is reported as `failed: avatar rejected`, never as success — this
  is the check constraint 3 exists to force.
- **Scope filter**: records with a non-null `base_model_id` (presets, agent models) are out
  of scope by default (`--include-presets` opts in); records with no workspace record are
  listed and skipped, never created; `write_access: false` records are reported and skipped.
  Served ids come from `GET /api/models` (the only endpoint that lists every served model,
  `profile_image_url` popped from its payload), and workspace records from
  `/api/v1/models/list` (paginated, 30/page, carries `write_access`).

### Inside Open WebUI

`install.py --base-url … --email …|--token …` registers:

1. **The Skill** via `/api/v1/skills/create` (update path needs `expected_version_id`, the
   pattern already in `open-webui-inline-visualizer/install.py:328-338`). Bundle files:
   `SKILL.md`, `manifest.json`, `overrides.json`, `brands.json` as text, and the
   `providers/**` images as `encoding: "base64"` files, so an in-instance agent can read the
   pairing table and cite it back to the operator.
2. **One Tool** built from `tool.py`, registered via `/api/v1/tools/create` with the
   `PUBLIC_GRANT` read grant the sibling installers already use — a Tool is what an
   in-instance agent can call; a Function is not. Its Valves are `base_url` (default
   `http://localhost:8080`), `jwt` (admin-only, secret), `dry_run` (default `true`), and
   `avatar_mode` (`inline` | `disk`). The Tool carries `resolve.py`'s matcher and the
   `overrides.json` / `brands.json` tables, so a conflicting or unresolved pairing is refused
   by code, not by judgment. With `inline`, `install.py` appends the avatar map as a base64
   table to the Tool body — self-contained, no server file access, at the cost of a large body
   (~200 images at the 250 px WebP budget ≈ 250 KB). With `disk`, the Valve points at a
   `providers/` directory readable by the container and the body stays small. `install.py`
   prints which mode and the resulting body size. Because a browser JWT expires, the Tool
   distinguishes an auth failure (`401`/`403`) in its answer so the agent tells the operator
   to refresh the Valve rather than reporting "no models to change"; a long-lived `sk-` key is
   the recommended Valve value where `ENABLE_API_KEYS` is on.

`--uninstall` removes the Tool and the Skill, and `apply.py --restore` undoes model edits.
Installing never writes to any model record; the writes are a separate, explicit step.

### Credentials

`.env` in the folder, matching the repo's shared shape (`OPENWEBUI_URL`, `OPENWEBUI_TOKEN`,
`OPENWEBUI_EMAIL`, `OPENWEBUI_PASSWORD`, `OPENWEBUI_CA_BUNDLE`), precedence
**CLI flags > environment > `.env`**, token beating email+password. A JWT from
`localStorage.token` is the default credential; an `sk-` API key works but needs
`ENABLE_API_KEYS` (default **False** on 0.12.3, and it answers `403 API_KEY_NOT_ALLOWED`),
which the README says out loud rather than discovering at run time. `--ca-bundle` for
private-CA instances. `.env` is gitignored and the JWT is never echoed.

## Left to the builder

- Exact token-boundary rules for tokenizer-hostile ids (`deepseek-v4-pro-0423`,
  `llama4-maverick-17b-instruct-v1`) and the `brands.json` seed values.
- The **authoring-time** image toolchain, which is deliberately outside the stdlib rule for
  shipped scripts: the 41 raster files in the curated folder are already ≤256 px and are
  copied as-is; `OpenAI.svg` is **dropped** (constraint 3 — `OpenAI.webp` is in the same
  folder); fetched family marks are SVG-only, so they are rasterized with **headless Edge**
  (proved: `gemma.svg` → 200×200 RGBA PNG on this machine) and resized with Pillow, both of
  which are available here and neither of which is a run-time dependency. A `build_library.py`
  may wrap that for reproducibility, and the resolver/apply scripts must still import nothing
  outside the standard library.
- **I own the file → folder mapping** (`LG AI.webp` → `lg-ai`, `Z.ai.png` → `z-ai`,
  `RicursiveAI.webp` → `ricursiveai`, `ThinkingMachines.webp` → `thinkingmachines`,
  `xhtoken.webp` → `xhtoken`) and the sourcing of the missing family marks (Gemma, GPT, o,
  Phi, Claude tiers, Grok, R1, Nova) — derived from `cache/openrouter.json` and the live
  inventory, checked into `brands.json` as measured data.
- Whether a library image needs a light/dark-safe variant; the 0.12.3 picker has no
  theme-switching hook for model avatars, so single-image-for-both is the default.
- `run_tests.sh` layout and pytest fixtures, following the sibling folders.
- Test doubles for the HTTP layer — the precedent to copy is
  `open-webui-subagents/tests/test_install.py:1-40` (an in-process fake Open WebUI that
  answers like 0.12.3 where it matters and records every payload) and
  `open-webui-inline-visualizer/tests/install_test.py:39` (`class FakeApi(iv.Api)`). The
  sibling suites are not uniformly named — three use `test_*.py`, the visualizer uses
  `*_test.py`; this folder follows `test_*.py`.

## Verification

- `./run_tests.sh` offline: normalization table (including the 404-verbatim example ids from
  constraint 6), keyword/longest-nested/conflict/default/override cases, the exact
  read-modify-write body a real record round-trips through, and a "silent null" regression
  test that fails when a write path stops verifying.
- Library **harvest** first, read-only: dump every installed `profile_image_url`, decode,
  sha256, write to `providers/<segment>/`, and print the three lists that decide the rest of
  the work — files identical to the curated folder, files that exist only on the instance, and
  models with no avatar. Fixtures for the offline tests come from this dump
  (`C:/Users/diept/AppData/Local/Temp/owui_records.json` holds all 35 records already).
- Manual acceptance on `chat.jwmarb.com`, **staged**: `--dry-run` across all models → apply to
  **one** model (chosen with the operator, with `amazon/nova-pro-v1` the natural candidate
  since it has no avatar to lose) → operator confirms in the Admin Panel *and* the chat picker
  → apply the rest.
- Library audit script check baked into tests: every `providers/**` file is referenced or
  `default`, is a PNG/JPEG/GIF/WEBP, is ≤250 px on a side, and every provider folder named in
  `brands.json` exists.
