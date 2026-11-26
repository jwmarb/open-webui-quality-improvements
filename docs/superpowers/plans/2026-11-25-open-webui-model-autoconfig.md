# Open WebUI Model Autoconfig Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `open-webui-model-autoconfig/` — an agent skill that converges every Open WebUI workspace model record onto a humanized name, a one-line description, and the correct brand avatar from a checked-in library, failing closed when the avatar choice is ambiguous.

**Architecture:** Three stdlib CLIs share one deep module (`owui.py`, the Open WebUI HTTP contract) and one pure matcher (`resolve.py`): `harvest.py`/`build_library.py` curate the avatar library, `lookup.py` resolves brand-prefixed names from OpenRouter/Hugging Face into a cached `manifest.json`, `resolve.py` pairs each model with a name, description and avatar offline, and `apply.py` performs read-modify-write HTTP updates with mandatory read-back verification. `install.py` registers a Skill bundle plus one companion **Tool** whose Valves hold the credential, so the same matcher runs inside the instance.

**Tech Stack:** Python 3.10+ standard library only (shipped scripts); pytest (offline suites); JSON config tables; PNG/JPEG/GIF/WEBP image library. Authoring-only tools may use Pillow 12 and headless Edge.

**Spec:** `docs/superpowers/specs/2026-11-25-open-webui-model-autoconfig-design.md` — read it with this plan; constraints there are numbered and referenced below as "constraint N".

## Global Constraints

- Target **Open WebUI 0.12.3**; every claim in the spec is cited to that tarball. The live instance under test is `https://chat.jwmarb.com`, credential `OPEN_WEBUI_JWT` in the repo-root `.env`.
- **Shipped scripts import only the Python standard library** (`argparse`, `json`, `pathlib`, `base64`, `hashlib`, `urllib.request`, `re`, `fnmatch`, `dataclasses`). No `pip install`, on the operator's machine or the server. Authoring-only scripts under `tools/` are exempt and never imported by shipped code.
- Writes go through **`POST /api/v1/models/model/update`** only (there is no `/models/id/{id}/update` in 0.12.3), with a body **built from a fresh `GET /api/v1/models/model?id=`**. `meta` and `params` are replaced wholesale — never send a partial `meta`.
- **Never create a model record.** Records that do not exist are reported as `no_record`. `base_model_id != null` records (presets/agents) are skipped unless `--include-presets`.
- A rejected `profile_image_url` is **silently coerced to `null` with HTTP 200** (constraint 3). So: avatars are PNG/JPEG/GIF/WEBP only, **never SVG**, and every write is verified by read-back before it is called a success.
- Credentials precedence **CLI flags > environment > `.env`**, a token beating email+password, using the shared `.env` shape (`OPENWEBUI_URL`, `OPENWEBUI_TOKEN`, `OPENWEBUI_EMAIL`, `OPENWEBUI_PASSWORD`, `OPENWEBUI_CA_BUNDLE`). The JWT is never echoed to stdout or into a report.
- Library images are ≤250 px on a side (constraint 10); the audit test enforces it.
- `resolve.py` exits non-zero while any `conflict` or `unresolved` item remains.
- Commits are per-task, from the repo root, message prefix `feat(model-autoconfig):` / `test(model-autoconfig):` / `docs(model-autoconfig):`.

## Review Focus

The spec implies these failure modes that no single task's happy path exercises. Each line gets its test in the named task.

1. **A write that silently loses the avatar.** The server answers 200 and stores `null`; a reasonable person expects the run to report that model as failed. → tested in Task 7, proven live in Task 8.
2. **A partial `meta` wiping an admin's preset** (`capabilities`, `knowledge`, `voice`, `skillIds`, `tags`) that the skill never meant to touch. → Task 7.
3. **An id whose provider segment is not its vendor folder** (`meta-llama`→`meta`, `mistral`→`mistralai`) or an id with **no segment at all** (`qwen-qwen-38-27b-non-reasoning`) — expected: resolve to the right folder, or be reported as `skipped: no provider segment`, never guessed across vendors. → Task 5.
4. **A re-run that churns or clobbers**: a hand-written `manifest.json` description surviving a `--refresh`, and a second `apply.py` run reporting `unchanged` instead of rewriting 35 records. → Tasks 6 and 7, re-proved live in Task 8.
5. **A `:free` / `~alias` / `-next` suffix** deciding the pairing — `apodex/apodex-1.1-mini:free` must pair identically to `apodex/apodex-1.1-mini`, and `qwen/qwen3.8-flash-next` must still find `qwen/qwen3.8-flash` upstream. → Tasks 5 and 6.

---

### Task 1: Folder scaffold and shared credential/HTTP module (`owui.py`)

**Files:**
- Create: `open-webui-model-autoconfig/owui.py`
- Create: `open-webui-model-autoconfig/.env.example` (copy `open-webui-thinking-slider/.env.example` verbatim)
- Create: `open-webui-model-autoconfig/.gitignore` (copy sibling: `.env`, `__pycache__/`, `*.pyc`, `.pytest_cache/`; add `cache/`, `backup/`)
- Create: `open-webui-model-autoconfig/LICENSE` (copy a sibling MIT file, holder line matching it)
- Create: `open-webui-model-autoconfig/run_tests.sh` (copy `open-webui-thinking-slider/run_tests.sh` verbatim)
- Create: `open-webui-model-autoconfig/tests/conftest.py`
- Test: `open-webui-model-autoconfig/tests/test_owui.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `class ApiError(Exception)` with `.status: int`, `.method: str`, `.path: str`, `.detail: str`
  - `class Api` — `Api(base_url: str, token: str | None = None, ca_bundle: str | None = None, timeout: float = 45.0)`; methods `get(path) -> Any`, `get_or_none(path, absent=(401, 404)) -> Any | None`, `post(path, body: dict | None = None) -> Any`
  - `load_dotenv(*paths: pathlib.Path) -> dict[str, str]`, `setting(dotenv: dict[str, str], name: str, default=None) -> Any`, `choose_credential(cli: dict, env: dict, dotenv: dict) -> tuple[str | None, str | None, str | None, str | None]` — ported unchanged from `open-webui-thinking-slider/install.py:70-127` so all five subprojects keep one shape
  - `resolve_credentials(argv: list[str]) -> tuple[str, str, str | None]` → `(base_url, token, ca_bundle)`; reads `.env` from the script folder and the CWD; exits with a message naming the missing key, never printing its value
  - `served_ids(api: Api) -> list[str]` — `GET /api/models`, deduped and sorted
  - `record_ids_with_state(api: Api) -> dict[str, dict]` — paginated `GET /api/v1/models/list` (30/page), `{id: {"write_access": bool, "base_model_id": str | None}}`
  - `get_record(api: Api, model_id: str) -> dict | None` — `GET /api/v1/models/model?id=<quoted>`
  - `get_profile_image(api: Api, model_id: str) -> bytes | None` — `GET /api/v1/models/model/profile/image?id=`, the endpoint the picker actually loads (constraint 4)
  - `sniff_image(data: bytes) -> tuple[str, int] | None` — `(mime, byte_length)` from magic bytes only, for `image/png`, `image/jpeg`, `image/gif`, `image/webp`; `None` for anything else, **including SVG**. No dimension parsing here: a hand-written RIFF walk misread 13 of the 44 curated WebP files as `50945x50945`, so pixel dimensions are checked only in the authoring-time audit, where Pillow is allowed
  - `avatar_data_uri(data: bytes, max_bytes: int = 32_768) -> str` — `data:<mime>;base64,…`; raises `AvatarRejected` when `sniff_image` returns `None` or the payload exceeds `max_bytes`
  - `VERSION = "0.1.0"`; `ENV_KEYS` must keep every alias the siblings use, **including `OPEN_WEBUI_JWT`** — that is the variable name the operator's existing root `.env` already holds

- [ ] **Step 1: Write the failing tests** — `tests/test_owui.py`:

```python
def test_served_ids_dedupes_and_sorts(fake):        # fake = in-process HTTP server fixture
    assert served_ids(fake.api("/api/models", {"data": [{"id": "b/x"}, {"id": "a/y"}, {"id": "b/x"}]})) == ["a/y", "b/x"]

def test_record_state_paginates_until_a_short_page(fake):
    state = record_ids_with_state(fake.api("/api/v1/models/list", PAGES_OF_30))
    assert len(state) == 61 and state["m60"]["write_access"] is False

def test_get_record_sends_bearer_and_quotes_the_id(fake):
    get_record(fake.api("/api/v1/models/model", {"id": "google/gemini-4-argon"}), "google/gemini-4-argon")
    assert fake.requests[0]["path"] == "/api/v1/models/model?id=google%2Fgemini-4-argon"
    assert fake.requests[0]["headers"]["authorization"] == "Bearer tok"

def test_sniff_image_refuses_svg_and_names_the_four_allowed_types():
    assert sniff_image(SVG_BYTES) is None
    assert [sniff_image(b)[0] for b in (WEBP, PNG, JPEG, GIF)] == \
           ["image/webp", "image/png", "image/jpeg", "image/gif"]

def test_avatar_data_uri_refuses_a_payload_over_32_kib():
    with pytest.raises(AvatarRejected): avatar_data_uri(LARGE_WEBP)

def test_missing_record_is_none_not_an_error(fake):
    assert get_record(fake.api_404(), "no/such") is None

def test_token_never_appears_in_a_credential_error_message(capsys, tmp_env):
    with pytest.raises(SystemExit) as e: resolve_credentials(["--base-url", "https://x"])
    assert "tok" not in str(e.value) and "OPENWEBUI_TOKEN" in str(e.value)
```

- [ ] **Step 2: Write `tests/conftest.py`** with a `fake` fixture: an `http.server.ThreadingHTTPServer` on `127.0.0.1:0` that records every request (method, path, headers, parsed body) and replies from a route→payload map. Copy the shape from `open-webui-subagents/tests/test_install.py:1-40`; expose `fake.api(route, payload)` and `fake.requests`.
- [ ] **Step 3: Run the tests to verify they fail** — `cd open-webui-model-autoconfig && ./run_tests.sh` → expect `ModuleNotFoundError: owui` / collection errors.
- [ ] **Step 4: Implement `owui.py`** — port `load_dotenv`/`ENV_KEYS`/`setting`/`choose_credential`/`certificate_help` and the `Api`/`ApiError` pair from `open-webui-thinking-slider/install.py` (it already handles `Bearer`, `sk-` tokens, `--ca-bundle`, and 401-vs-404 quirks); add `served_ids`, `record_ids_with_state`, `get_record`, `resolve_credentials`. `record_ids_with_state` must pass `?page=N` until a page returns fewer than 30 items.
- [ ] **Step 5: Run the tests to verify they pass** — `./run_tests.sh` → expect all green.
- [ ] **Step 6: Live read-only smoke (no writes)** — `python -c "import owui; a=owui.Api(*owui.resolve_credentials(['x'])[:2]); print(len(owui.served_ids(a)))"` from the folder with the repo `.env` reachable → expect `35` or `44`. No POST is sent by this task; if any POST appears in the instance's audit log, the task failed.
- [ ] **Step 7: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): scaffold folder and shared Open WebUI HTTP module"`

### Task 2: Avatar library scaffold from the curated folder (`build_library.py`)

**Files:**
- Create: `open-webui-model-autoconfig/build_library.py`
- Create: `open-webui-model-autoconfig/providers/` (first ~18 folders, each `default.<ext>`)
- Create: `open-webui-model-autoconfig/brands.json`
- Create: `open-webui-model-autoconfig/provenance.json`
- Test: `open-webui-model-autoconfig/tests/test_library.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces:
  - `normalize_segment(segment: str) -> str` — lowercase; `.`, `_`, and whitespace → `-`; collapse runs of `-`; strip leading/trailing `-`
  - `load_library(root: pathlib.Path) -> dict[str, dict]` — `{"<folder>": {"default": "<folder>/default.webp" | None, "keywords": {"<stem>": "<folder>/<file>"}}}`, never listing an SVG and never listing `default` as a keyword
  - `load_brands() -> dict[str, dict]` and `load_overrides() -> list[tuple[str, str]]` from `brands.json` / `overrides.json` (empty-object defaults)
  - `brands.json` shape: `{"<normalized segment>": {"brand": "Z.ai", "aliases": ["z.ai", "zai"]}}`
  - `provenance.json` shape: `{"<folder>/<file>": {"source": "harvest|nextcloud|openrouter|lobehub|wikimedia|manual", "origin": "<model id, path or URL>", "sha256": "<hex>", "bytes": 1234, "reencoded": false, "superseded": "<path, when a curated logo lost to an installed one>"}}`
  - `GENERIC_STEMS = {"ai", "it", "io", "v1", "v2", "api", "new", "default", "copy", "backup", "test"}` — a file whose stem tokenizes entirely into these is **not** a keyword candidate. Without this, a curated `Z.ai.png` landing in `providers/z-ai/` as a keyword would let the bare token `ai` match unrelated models

- [ ] **Step 1: Write the failing tests** — `tests/test_library.py`:

```python
def test_normalize_segment_folds_punctuation_and_spaces():
    assert [normalize_segment(s) for s in ("Z.ai", "LG AI", "xhtoken", "meta-llama", "XHToken", "a__b", "-q-")] == \
           ["z-ai", "lg-ai", "xhtoken", "meta-llama", "xhtoken", "a-b", "q"]

def test_load_library_never_offers_svg_or_default_as_a_keyword(library):
    assert library["google"]["keywords"].keys() >= {"gemini", "gemma"} and "default" not in library["google"]["keywords"]
    assert not any(p.endswith(".svg") for f in library.values() for p in [f["default"] or "", *f["keywords"].values()])

def test_every_library_file_is_legal_raster_within_budget(library, provenance):
    for folder, files in library.items():
        for p in filter(None, [files["default"], *files["keywords"].values()]):
            data = (ROOT / "providers" / p).read_bytes()
            mime, n = owui.sniff_image(data)
            assert mime in {"image/png", "image/jpeg", "image/gif", "image/webp"}, p     # never svg
            assert n <= 32_768 and provenance[p]["bytes"] == n and len(provenance[p]["sha256"]) == 64

def test_no_keyword_stem_is_a_generic_token(library):
    for folder, files in library.items():
        for stem in files["keywords"]:
            assert not set(stem.replace("-", " ").split()) <= GENERIC_STEMS, f"{folder}/{stem}"

def test_harvested_default_supersedes_the_curated_logo_of_the_same_brand(provenance):
    assert provenance["z-ai/default.webp"]["source"] == "harvest"
    assert any(v.get("superseded") for v in provenance.values())

def test_missing_default_is_none_not_a_crash(tmp_library): ...
```

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_library.py` → import/`FileNotFoundError`.
- [ ] **Step 3: Write `build_library.py`** — `python build_library.py --from "C:/Users/diept/Nextcloud/Model Providers" [--force]`, **authoring-time only** (it may import Pillow; nothing shipped imports it). (a) For each curated file, create `providers/<normalize_segment(stem)>/default.<ext>`, **skipping `OpenAI.svg`** (constraint 3 — `OpenAI.webp` sits beside it). (b) **Re-encode the six files that break the runtime budget** rather than copying them — measured: `DeepSeek.png` 33.6 KB, `NVIDIA.jpg` 700×394 / 41.9 KB, `ShisaAI.webp` 1024×1024 / 81.9 KB, and `NousResearch.png` / `StepFun.png` / `Z.ai.png` at 256×256. Target 250×250 WebP q≈0.8, matching Open WebUI's own editor (constraint 10), and set `reencoded: true`. (c) Fold the curated brand-display filenames into the **live instance's actual segments** — the 18 this instance serves are `amazon anthropic apodex deepseek google inclusionai meta nex-agi nvidia openai qwen reflection ricursiveai thinkingmachines xhtoken xiaomi z-ai`; curated logos with no matching segment (`ai21`, `ibm`, `mistral`, `microsoft`, `minimax`, `liquidai`, `jinaai`, `nousresearch`, `stepfun`, `shisaai`, …) still get their own folder, since they cost nothing and a future model may need them. (d) Seed `brands.json` from `cache/openrouter.json`'s measured prefixes (`z-ai`→`Z.ai`, `mistralai`→`Mistral`, `x-ai`→`xAI`, `meta-llama`→`Meta`, `inclusionai`→`inclusionAI`, `thinkingmachines`→`Thinking Machines`, `ricursiveai`→`Ricursive`) — **the brand name is never derived from the folder name** (constraint 7). (e) Write `provenance.json` with sha256, byte count, and Pillow-read dimensions.
- [ ] **Step 4: Seed the two config files** — `overrides.json` = `{"avatars": [], "providers": {}}` so Task 5 has a real file to read.
- [ ] **Step 5: Run to verify pass** — `./run_tests.sh tests/test_library.py` → green.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): seed avatar library, brand table, and provenance"`

### Task 3: Rasterize fetched family icons (`tools/fetch_icons.py`, authoring-only)

Your instance needs family marks that exist nowhere locally — `google/gemma` and `google/gemini` must differ (that is the whole Gemini-vs-Gemma point), and `amazon/nova-pro-v1` has no avatar and no curated Amazon logo. The only verified sources are SVG (`@lobehub/icons-static-svg`, `openrouter.ai/images/icons/brands/`), and Open WebUI rejects SVG avatars — so this task converts once, at authoring time.

**Files:**
- Create: `open-webui-model-autoconfig/tools/fetch_icons.py` (authoring-only; **not** imported by shipped code)
- Create: `open-webui-model-autoconfig/providers/google/gemini.webp`, `providers/google/gemma.webp`, `providers/amazon/default.webp`, and brand marks for segments the curated folder lacks (`nvidia` has one; `amazon` does not). **Anthropic-tier and Meta-family distinctions are NOT fetched here** — Task 4 harvests the distinct marks the instance already holds, which is the operator's chosen source of truth for those.
- Modify: `open-webui-model-autoconfig/provenance.json`
- Test: `open-webui-model-autoconfig/tests/test_library.py` (extend)

**Interfaces:**
- Consumes: `normalize_segment`, `load_library`, `provenance.json` shape from Task 2.
- Produces: nothing consumed by shipped code; the deliverable is files in `providers/` that satisfy Task 2's audit test.

- [ ] **Step 1: Add the failing assertion** to `tests/test_library.py`:

```python
def test_families_with_distinct_branding_get_distinct_files(library):
    g = library["google"]["keywords"]
    assert {"gemini", "gemma"} <= set(g) and g["gemini"] != g["gemma"]

def test_amazon_folder_exists_for_the_one_model_with_no_avatar(library):
    assert library["amazon"]["default"] and library["amazon"]["default"].endswith(".webp")
```

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_library.py -k "families or amazon"` → 2 FAIL.
- [ ] **Step 3: Write `tools/fetch_icons.py`** — `python tools/fetch_icons.py --want google/gemma google/gemini amazon/default --cache tools/cache/`. Per entry it tries, in order: `https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/<slug>.svg` (family marks), `https://openrouter.ai/images/icons/brands/<slug>.svg` (brand marks), then `https://huggingface.co/api/organizations/<org>/overview`'s `avatarUrl` (a raster). It **must verify the content-type** — the OpenRouter SPA answers a 404 with a 17 713-byte `text/html` page, so a body sniff for `<svg`/`<!DOCTYPE` is required, not just the status. SVG bodies are cached to `tools/cache/` and rasterized by calling headless Edge (proved on this machine: `gemma.svg` → 200×200 RGBA PNG) wrapped in a 200×200 transparent-background HTML document, then downsampled to ≤250 px and encoded WebP. If Pillow is importable, use it for resize/encode; otherwise refuse with a clear message — never ship a >250 px or non-raster file.
- [ ] **Step 4: Fetch, rasterize, place** — run it for each `--want`; write each file to `providers/<folder>/<stem>.<ext>`; append `provenance.json` entries with `source` set to the host actually used and the exact URL. **Eyeball every produced image** (open the folder): a rasterized mark with a `currentColor` fill on a transparent background can come out invisible, and an invisible avatar is exactly the silent failure this project is allergic to.
- [ ] **Step 5: Run to verify pass** — `./run_tests.sh tests/test_library.py` → green, including Task 2's audit test over the enlarged library.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): add rasterized family marks for gemini, gemma, amazon and meta"`

### Task 4: Instance harvest — installed avatars become library files (`harvest.py`)

**Files:**
- Create: `open-webui-model-autoconfig/harvest.py`
- Create: `open-webui-model-autoconfig/tests/fixtures/records.json` (the 35 real records, already captured at `C:/Users/diept/AppData/Local/Temp/owui_records.json`; strip nothing — it is the round-trip fixture)
- Modify: `open-webui-model-autoconfig/provenance.json`
- Test: `open-webui-model-autoconfig/tests/test_harvest.py`

**Interfaces:**
- Consumes: `Api`, `served_ids`, `get_record`, `record_ids_with_state` (Task 1); `normalize_segment`, `provenance.json` shape (Task 2).
- Produces:
  - `dataclass InstalledAvatar(model_id: str, bytes: bytes, mime: str, sha256: str)`
  - `harvest_installed(api: Api, model_ids: list[str]) -> dict[str, InstalledAvatar | None]` — reads each record's `meta.profile_image_url`, decodes a `data:image/...;base64,` URI, `None` when absent
  - `reconcile(installed: dict[str, InstalledAvatar | None], library_dir: pathlib.Path, curated: dict[str, str]) -> dict` — `{"identical": [...], "instance_only": [...], "no_avatar": [...], "conflicting_sha": [...]}`
  - `place(installed, folder: pathlib.Path, brand_for: Callable[[str], str]) -> list[pathlib.Path]` — writes `<folder>/default.<ext>` for segments the curated folder lacks, deduped by sha256, each recorded in `provenance.json` with `source: "harvest"` and `origin: "<model id>"`

- [ ] **Step 1: Write the failing tests** — `tests/test_harvest.py`, driven by `tests/fixtures/records.json` (no network):

```python
def test_harvest_decodes_every_installed_avatar_and_hashes_it(records_fixture):
    got = harvest_installed(FakeRecordsApi(records_fixture), list(records_fixture))
    assert len(got) == 35 and sum(1 for v in got.values() if v) == 34        # amazon/nova-pro-v1 has none
    assert got["qwen/qwen3.8-flash-next"].sha256 == hashlib.sha256(QWEN_WEBP).hexdigest()

def test_reconcile_reports_the_three_lists_with_measured_counts(records_fixture):
    r = reconcile(harvest_installed(FakeRecordsApi(records_fixture), list(records_fixture)), LIB, CURATED)
    assert len(r["identical"]) == 19 and len(r["no_avatar"]) == 1
    assert "amazon/nova-pro-v1" in r["no_avatar"]
    assert {"anthropic/claude-haiku-4.5", "meta/muse-spark-1.3-contributor"} <= set(summer(r["instance_only"]))

def test_harvested_instance_only_avatar_is_written_never_dupes_a_shared_one(tmp_library):
    written = place({"anthropic/claude-opus-5": OPUS_AV, "anthropic/claude-opus-5.5": OPUS_AV}, tmp_library, brand_for)
    assert [p.name for p in written] == ["default.webp"]                     # one file for a shared sha256

def test_harvest_never_posts(fixture_api):
    harvest_installed(fixture_api, IDS); assert not fixture_api.posted
```

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_harvest.py`.
- [ ] **Step 3: Write `harvest.py`** — CLI `python harvest.py --report` / `--apply-library` / `--from-fixture tests/fixtures/records.json` (credentials via `resolve_credentials`). GET-only by construction: the module may call nothing but `Api.get`, `get_or_none` and `get_profile_image`, asserted by `test_harvest_never_posts`. It decodes every installed `data:` URI and groups by sha256 (measured: Anthropic's Opus and Sonnet share one 12 506-byte mark while Haiku has its own 11 938-byte one; Meta's Llama 8 444 B differs from Muse Spark 9 046 B). **Harvest runs first and wins the `default.*` slot** — where the instance already carries a mark for a segment the curated folder also supplies, the installed bytes become `default.*` and the curated file is recorded as `superseded` in `provenance.json` instead of being dropped in as a keyword. That is what keeps the 15 hand-chosen family distinctions alive, and it is why no `z-ai/Z.ai.png` keyword ever exists.
- [ ] **Step 4: Run to verify pass** — `./run_tests.sh tests/test_harvest.py` → green.
- [ ] **Step 5: Run it live, read-only, then apply the library** — `python harvest.py --report` against `chat.jwmarb.com` → expect the measured shape: **19 identical to curated, 15 instance-only, 1 model with no avatar** (`amazon/nova-pro-v1`). Then `python harvest.py --apply-library`.
- [ ] **Step 6: Re-run the library audit** — `./run_tests.sh tests/test_library.py` → green over the enlarged library.
- [ ] **Step 7: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): harvest installed avatars into the library with provenance"`

### Task 5: The pure resolver (`resolve.py`)

**Files:**
- Create: `open-webui-model-autoconfig/resolve.py`
- Test: `open-webui-model-autoconfig/tests/test_resolve.py`

**Interfaces:**
- Consumes: `load_library`, `load_brands`, `load_overrides`, `normalize_segment` (Task 2); `manifest.json` shape (Task 6 — read defensively: an absent entry yields `needs_lookup: true`).
- Produces:
  - `Normalize = namedtuple("Normalize", "segment family raw tokens")` where `raw` is the id with only the `:suffix` removed and `tokens` is the lowercased token list of `family`
  - `normalize_model_id(model_id: str) -> Normalize | None` — `None` for an id with no `/`
  - `tokenize(text: str) -> list[str]` — split on `-`, `_`, `.`, `/`, whitespace **and** letter↔digit boundaries
  - `find_provider(segment: str, library: dict, brands: dict) -> str | None` — `normalize_segment` then an alias probe via `brands[...]["aliases"]`
  - `choose_avatar(model_id: str, library: dict, brands: dict, overrides: list[tuple[str, str]]) -> Choice` — derives the provider folder itself via `find_provider`; `Choice = namedtuple("Choice", "avatar reason matched")` with `reason ∈ {"override", "keyword", "keyword-longest", "default", "conflict", "no-provider", "no-default"}` and `avatar=None` for `conflict`/`no-*`
  - `humanize_family(family: str, brands: dict, provider: str) -> str` and `proposed_name(model_id: str, brands: dict) -> str` — `"<Brand>: <Title-cased tokens>"` with version numbers kept (`3.8`), sizes upper-cased (`27b`→`27B`, `a3b`→`A3B`), route noise dropped (`it`, `instruct`, `gguf`, `contributor`, 4–6-digit dates) and marketing suffixes kept (`Preview`, `Next`, `Flash`)
  - `resolve(model_ids: list[str], library: dict, brands: dict, overrides: list, manifest: dict, inventory: dict | None = None) -> dict` — the whole document
  - `exit_code_for(document: dict) -> int` — `1` while `conflicts` or `unresolved` is non-empty, else `0`; `main()` returns it through `sys.exit`
- CLI: `python resolve.py [--from-instance | --ids a,b | --file ids.txt] [--inventory inventory.json] [--out resolve.json]`

- [ ] **Step 1: Write the failing tests** — `tests/test_resolve.py`, real ids from the fixture inventory. The block below uses two module-level tuples: `CARGS = (LIBRARY, BRANDS, OVERRIDES)` for `choose_avatar` and `RARGS = (*CARGS, MANIFEST)` for `resolve`, both built from the `providers/`, `brands.json` and `overrides.json` files Task 2 and Task 6 write.

```python
def test_normalize_splits_segment_and_family_and_token_boundaries():
    n = normalize_model_id("anthropic/claude-sonnet-4.6")
    assert (n.segment, n.family, n.tokens) == ("anthropic", "claude-sonnet-4.6", ["claude", "sonnet", "4", "6"])

def test_suffix_and_alias_shapes_pair_identically():
    assert choose_avatar("apodex/apodex-1.1-mini:free", *CARGS).avatar == choose_avatar("apodex/apodex-1.1-mini", *CARGS).avatar
    assert normalize_model_id("~z-ai/glm-latest").raw == "z-ai/glm-latest"
    assert normalize_model_id("google/gemma-4-31b-it:free").tokens[:3] == ["gemma", "4", "31b"]

def test_bare_id_is_skipped_not_guessed():
    assert normalize_model_id("qwen-qwen-38-27b-non-reasoning") is None
    assert resolve(["qwen-qwen-38-27b-non-reasoning"], *RARGS)["skipped"] == \
           [{"id": "qwen-qwen-38-27b-non-reasoning", "reason": "no provider segment"}]

def test_keyword_beats_default_and_longest_nested_run_wins():
    assert choose_avatar("google/gemini-4-argon", *CARGS) == Choice("google/gemini.webp", "keyword", ["gemini"])
    assert choose_avatar("openai/gpt-oss-120b", *CARGS).reason == "keyword-longest"     # gpt-oss over gpt

def test_two_independent_stems_conflict_with_no_avatar():
    c = choose_avatar("google/gemini-gemma-hybrid", *CARGS)
    assert (c.avatar, c.reason, sorted(c.matched)) == (None, "conflict", ["gemini", "gemma"])

def test_no_keyword_falls_back_to_the_provider_default():
    assert choose_avatar("qwen/qwen3.8-27b", *CARGS) == Choice("qwen/default.webp", "default", [])

def test_override_exact_then_glob_in_file_order_beats_everything():
    assert choose_avatar("xiaomi/mimo-v2.6-flash", *CARGS).reason == "override"
    assert choose_avatar("openai/gpt-5.6-sol", *CARGS).avatar == "openai/gpt.webp"
    with pytest.raises(OverrideTargetMissing):
        choose_avatar("meta/muse-ember", LIBRARY, BRANDS, [("meta/muse-ember", "providers/meta/gone.webp")])

def test_unknown_segment_is_unresolved_with_sibling_suggestions():
    assert choose_avatar("somedrift/thing-1", *CARGS) == Choice(None, "no-provider", [])

def test_meta_segment_is_not_confused_with_the_meta_field():
    assert normalize_model_id("meta/llama4-maverick-17b-instruct-v1").segment == "meta"

def test_proposed_name_humanizes_with_the_measured_brand():
    assert proposed_name("qwen/qwen3.8-flash-next", BRANDS) == "Qwen: Qwen 3.8 Flash Next"
    assert proposed_name("z-ai/glm-5.3-flash", BRANDS) == "Z.ai: GLM 5.3 Flash"
    assert proposed_name("qwen/qwen3.8-27b", BRANDS) == "Qwen: Qwen 3.8 27B"
    assert "Instruct" not in proposed_name("google/gemma-4-12b-it", BRANDS)

def test_resolve_document_shape_and_conflict_is_listed():
    doc = resolve(["google/gemini-4-argon", "google/gemini-gemma-hybrid"], *RARGS)
    assert doc["models"][0]["avatar"] == "google/gemini.webp" and doc["models"][0]["reason"] == "keyword"
    assert doc["conflicts"][0]["matched"] == ["gemini", "gemma"]
    assert doc["models"][0]["name"] and doc["models"][0]["needs_lookup"] is False

def test_cli_exit_is_nonzero_while_a_conflict_or_unresolved_remains(capsys):
    assert exit_code_for(resolve(["google/gemini-gemma-hybrid"], *RARGS)) == 1
    assert exit_code_for(resolve(["google/gemini-4-argon"], *RARGS)) == 0

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_resolve.py`.
- [ ] **Step 3: Write `resolve.py`** — pure functions only: no `urllib`, no `Api`, no env reads in the resolution path (`--from-instance` is a thin `main()` wrapper that calls `owui.served_ids`). Ordering exactly per spec §"Avatar resolution": override → keyword → keyword-longest (a matched token run that strictly contains another matched run) → default → conflict/no-*. `main()` prints one JSON document `{models: [...], conflicts: [...], unresolved: [...], skipped: [...], no_record: [...]}` and `sys.exit(1)` while any of `conflicts`/`unresolved` is non-empty. Name/description come from `manifest.json` when present, else the `proposed_name`/`proposed_description` with `needs_lookup: true`.
- [ ] **Step 4: Run to verify pass** — `./run_tests.sh tests/test_resolve.py` → green.
- [ ] **Step 5: Resolve the real inventory offline** — `python resolve.py --file tests/fixtures/model_ids.txt --out /tmp/resolve.json; echo $?`. Expect: 34 pairings resolved, 1 `skipped` (the bare id), and exit 1 only if a genuine conflict exists in the curated library. If everything pairs, `echo $?` → 0.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): add fail-closed offline avatar and name resolver"`

### Task 6: Name and description lookup (`lookup.py`, `manifest.json`)

**Files:**
- Create: `open-webui-model-autoconfig/lookup.py`
- Create: `open-webui-model-autoconfig/manifest.json` (seeded for the 35+ real models)
- Create: `open-webui-model-autoconfig/tests/fixtures/openrouter_sample.json` (≈20 real entries lifted from the live index, incl. a `~` alias, a `:free`, and `qwen/qwen3.8-flash`)
- Test: `open-webui-model-autoconfig/tests/test_lookup.py`

**Interfaces:**
- Consumes: `normalize_model_id`, `normalize_segment`, `proposed_name` (Task 5).
- Produces:
  - `load_index(force: bool = False) -> dict[str, dict]` — `cache/openrouter.json` (live `GET https://openrouter.ai/api/v1/models`, ~920 KB, no auth), keyed by `id` with lowercase secondary maps for `canonical_slug` and `hugging_face_id`
  - `match_index(model_id: str, index: dict) -> dict | None` — the spec's ladder: exact → `~`-stripped → `:suffix`-stripped → `canonical_slug` → case-insensitive `hugging_face_id` → family-normalized (unique hit, else highest `created`)
  - `hf_fallback(model_id: str) -> dict | None` — `api/models?search=`, rejecting quant re-uploads (`mradermacher`, `unsloth`, `bartowski`, `TheBloke`, `*GGUF*`) and requiring a first-result token-overlap ≥ 0.75
  - `one_line(description: str, limit: int = 140) -> str` — first sentence, trimmed at a word boundary, never mid-word
  - `refresh(model_ids, manifest: dict, *, keep_handwritten: bool = True) -> dict` — merged manifest; an entry whose `description_source == "agent"` is never overwritten
  - `write_manifest(manifest: dict, path: pathlib.Path) -> None` — sorted keys, 2-space indent, atomic replace
  - `manifest.json` entry: `{"name", "openrouter_name", "description", "description_source": "openrouter+trimmed|agent|derived", "source": "openrouter|huggingface|modelscope|derived", "brand", "checked": "YYYY-MM-DD"}`
  - `python lookup.py --ids-file f | --from-instance | --refresh [--offline] | --inventory out.json`

- [ ] **Step 1: Write the failing tests** — `tests/test_lookup.py`, offline against the index sample:

```python
def test_match_ladder_resolves_an_id_that_404s_verbatim(index):
    assert match_index("qwen/qwen3.8-flash-next", index)["id"] == "qwen/qwen3.8-flash"      # hugging_face_id proves it
    assert match_index("google/gemini-3.1-pro", index)["id"] == "google/gemini-3.1-pro-preview"

def test_suffix_and_alias_ids_match_their_canonical_entry(index):
    assert match_index("google/gemma-4-31b-it:free", index)["id"] == "google/gemma-4-31b-it"
    assert match_index("~z-ai/glm-latest", index)["name"] == "Z.ai: GLM 5.3"

def test_one_line_trims_at_a_word_boundary_under_140():
    line = one_line(LONG_BLURB); assert len(line) <= 140 and not line.endswith((" ", ",", "-", "—"))
    assert one_line("").strip() == ""

def test_refresh_keeps_a_hand_written_description(manifest):
    out = refresh(["custom/model-x"], manifest, keep_handwritten=True)
    assert out["custom/model-x"]["description"] == manifest["custom/model-x"]["description"]
    assert out["custom/model-x"]["description_source"] == "agent"

def test_unknown_model_is_recorded_as_needs_lookup_not_guessed(empty_index, monkeypatch_no_net):
    out = refresh(["occamy-1.0"], {}, keep_handwritten=True)
    assert out["occamy-1.0"]["source"] == "derived" and out["occamy-1.0"]["needs_lookup"] is True

def test_manifest_round_trips_sorted_and_atomic(tmp_path):
    write_manifest(M, tmp_path / "manifest.json"); assert json.loads(... ) == M and keys_are_sorted(...)
```

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_lookup.py`.
- [ ] **Step 3: Write `lookup.py`** — stdlib `urllib` with an `Authorization`-free GET for OpenRouter (it is unauthenticated) and a `User-Agent` of `open-webui-model-autoconfig/<VERSION>`; cache with a `fetched_at` stamp and a `--max-age` default of 24 h so repeat runs stay offline (`--offline` refuses any network). `--inventory` writes `[{id, has_record, base_model_id, write_access}]` from `owui.record_ids_with_state` for Task 5.
- [ ] **Step 4: Run to verify pass** — `./run_tests.sh tests/test_lookup.py` → green.
- [ ] **Step 5: Seed the manifest for the real instance** — `python lookup.py --from-instance --refresh`, then **edit by hand**: every entry gets a one-line description in plain prose (the operator chose tight lines over verbatim blurbs — 74–1007 characters currently live on those records) and `description_source: "agent"`. Verify against the operator's own instance names, which are already good (`Qwen: Qwen3.8 Flash Next`, `Z.ai: GLM 5.3 Flash`): where `manifest["…"]["name"]` differs from the live `name`, the live one wins unless it is a raw id like `openai/gpt-oss-120b`.
- [ ] **Step 6: Cross-check the pairings with names attached** — `python resolve.py --file tests/fixtures/model_ids.txt` → 0 unresolved names, exit 0.
- [ ] **Step 7: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): resolve brand-prefixed names and one-line descriptions into a cached manifest"`

### Task 7: The write path (`apply.py`) — read-modify-write, verify, back up

**Files:**
- Create: `open-webui-model-autoconfig/apply.py`
- Test: `open-webui-model-autoconfig/tests/test_apply.py`

**Interfaces:**
- Consumes: `Api`, `ApiError`, `get_record`, `get_profile_image`, `sniff_image`, `avatar_data_uri`, `AvatarRejected`, `resolve_credentials`, `served_ids`, `record_ids_with_state` (Task 1).
- Produces:
  - `update_form(record: dict, values: dict) -> dict` — a full `ModelForm`: `id`, `base_model_id`, `name`, `meta` (every stored key, with only `description` / `profile_image_url` replaced), `params`, `commit_message: "model-autoconfig"`. It **drops `chat_variables_schema`** from `meta` and **omits `access_grants` and `is_active`** so the server preserves them (constraint 2). Never sends `version_id`.
  - `avatar_data_uri(path: pathlib.Path) -> str` — a thin wrapper over Task 1's `sniff_image` / `avatar_data_uri`; raises `AvatarRejected` for SVG, any non-PNG/JPEG/GIF/WEBP file, and payloads over 32 KiB. It does **not** parse pixel dimensions — that is the authoring-time audit's job (Task 1 explains why)
  - `apply_one(api, model_id: str, values: dict, *, want: tuple[str, ...] = ("avatar",), dry: bool = False) -> tuple[str, str]` — `values` carries the proposed payload, **`want` selects which fields may be written**; returns `("updated"|"unchanged"|"would-set"|"failed"|"skipped"|"no-record"|"no-write-access", detail)`
  - `verify(api, model_id: str, values: dict, source_bytes: bytes | None) -> tuple[bool, str]` — re-`get_record`, compare `name`/`meta.description`; when an avatar was set, compare the stored `profile_image_url` to the exact data URI **and** `GET /api/v1/models/model/profile/image?id=` comparing `sha256(served bytes)` to the source file. A stored `None`/`""` → `(False, "avatar rejected: stored value is null")`
  - `backup_dir(api, model_ids, out: pathlib.Path) -> list[pathlib.Path]`, `restore(api, backup: pathlib.Path) -> int`
  - `python apply.py (--from resolve.json | --id X) [--fields avatar,name,description | --fields all] [--dry-run] [--limit N] [--include-presets] [--backup-dir backup/] [--restore DIR]` — `--fields` parses into the `want` tuple and defaults to `avatar`

- [ ] **Step 1: Write the failing tests** — `tests/test_apply.py`, against the fixture records and the Task 1 fake server:

```python
def test_update_form_carries_every_meta_key_so_nothing_is_wiped(fixture_record):
    body = update_form(fixture_record, {"description": "short line"})
    assert set(body["meta"]) >= set(fixture_record["meta"]) - {"chat_variables_schema"}
    assert body["meta"]["capabilities"] == fixture_record["meta"]["capabilities"]
    assert body["meta"]["knowledge"] == fixture_record["meta"]["knowledge"]
    assert "access_grants" not in body and "is_active" not in body and "version_id" not in body  # server preserves all three
    assert body["params"] == fixture_record["params"]

def test_silent_null_avatar_is_reported_as_failed_not_success(fake):
    fake.coerce_profile_image_to_null = True                      # mimics validate.py rejecting the value
    state, detail = apply_one(fake.api, "openai/gpt-oss-120b", {"profile_image_url": GPT_URI})
    assert state == "failed" and "avatar rejected" in detail     # the HTTP call returned 200

def test_svg_and_oversized_payloads_are_refused_before_any_post():
    for bad in (SVG_BYTES, LARGE_WEBP):        # dimensions are not checked here — see Task 1
        with pytest.raises(AvatarRejected): apply.avatar_data_uri(write_temp(bad))

def test_verify_compares_served_profile_image_bytes_to_the_source_file(fake, webp_bytes):
    ok, why = verify(fake.api, "qwen/qwen3.8-27b", {"profile_image_url": uri(webp_bytes)}, webp_bytes)
    assert ok, why
    fake.profile_image_bytes = FAVICON                            # server fell back to /static/favicon.png
    assert verify(fake.api, "qwen/qwen3.8-27b", {}, webp_bytes)[0] is False

def test_second_run_is_unchanged_and_posts_nothing(fixture_api):
    a = apply_one(fixture_api, "qwen/qwen3.8-27b", FIELDS); b = apply_one(fixture_api, "qwen/qwen3.8-27b", FIELDS)
    assert (a[0], b[0]) == ("updated", "unchanged") and len(fixture_api.posted) == 1

def test_fields_default_is_avatar_only(fixture_api):
    apply_one(fixture_api, "qwen/qwen3.8-27b", {"profile_image_url": URI, "name": "N"})   # want defaults to ("avatar",)
    assert json.loads(fixture_api.posted[0]["body"])["name"] != "N"

def test_preset_and_no_record_and_read_only_are_skipped(fixture_api):
    assert apply_one(fixture_api, "qwen-qwen-38-27b-non-reasoning", FIELDS)[0] == "skipped"
    assert apply_one(fixture_api, "brand-new/model", FIELDS)[0] == "no-record"
    assert apply_one(preset_write_access_false_api, "google/gemma-4-31b", FIELDS)[0] == "no-write-access"

def test_backup_then_restore_round_trips_a_record_byte_for_byte(tmp_path, fixture_api):
    backup_dir(fixture_api, ["qwen/qwen3.8-27b"], tmp_path); apply_one(fixture_api, "qwen/qwen3.8-27b", FIELDS)
    assert restore(fixture_api, tmp_path) == 1
    assert get_record(fixture_api, "qwen/qwen3.8-27b")["meta"]["description"] == ORIGINAL_DESC

def test_400_access_prohibited_is_a_failure_with_the_server_detail(fake_400):
    assert apply_one(fake_400.api, "x/y", FIELDS)[0] == "failed"
```

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_apply.py`.
- [ ] **Step 3: Write `apply.py`** — order of operations per model: `get_record` → skip-gates → `backup_dir` write → `update_form` → `post` → `verify` (which re-reads **and** fetches `/api/v1/models/model/profile/image?id=`) → tally line `f"{state:16s} {model_id}  {detail}"`. Continue past a single failure and `exit(1)` if `failed > 0`, mirroring `open-webui-thinking-slider/install.py`. `--limit N` applies to the first N in id order. Print a final `avatar bytes stored ≈ X KB total` line so the data-URI budget stays visible.
- [ ] **Step 4: Run to verify pass** — `./run_tests.sh tests/test_apply.py` → green.
- [ ] **Step 5: Full offline suite** — `./run_tests.sh` → all tasks green.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): add verified read-modify-write apply path with backup and restore"`

### Task 8: Staged live apply against the operator's instance

The operator authorized writes to `chat.jwmarb.com`, **staged**: one model, they look at it, then the rest. This task is the only one that mutates the live instance, and it is a *verification* task — no new code except what a live run proves wrong.

**Files:**
- Modify: `open-webui-model-autoconfig/apply.py` (only fixes a live run exposes)
- Create: `open-webui-model-autoconfig/docs/LIVE-RUN.md` (the dated transcript: counts, failures, the one-model checkpoint the operator approved)

- [ ] **Step 1: Dry run over everything** — `python resolve.py --from-instance --out /tmp/resolve.json` (exit 0 expected) then `python apply.py --from /tmp/resolve.json --fields all --dry-run`. Expect ~35 `would-set` lines, 1 `skipped` (the preset), 0 `no-record`. **Read every proposed name before continuing** — these are the strings the operator will see daily.
- [ ] **Step 2: Confirm the resolver's conflicts are empty** — if exit 1, stop, ask the operator about each conflict, write the answers into `overrides.json`, re-run. Do not apply a conflicted pairing.
- [ ] **Step 3: Back up, then apply exactly one model** — `python apply.py --id amazon/nova-pro-v1 --fields all`. Chosen because it is the one record with no avatar to lose. Then `GET /api/v1/models/model?id=…` and `GET /api/v1/models/model/profile/image?id=…` and check both the bytes and the human-visible result.
- [ ] **Step 4: Show the operator and wait** — tell them which model changed and what name/description/icon it now has; they check the Admin Panel **and** the chat picker (the picker reads the profile-image endpoint, not the JSON — constraint 4). Do not proceed until they say it looks right.
- [ ] **Step 5: Apply the rest** — `python apply.py --from /tmp/resolve.json --fields all`, then re-run the same command and expect every line `unchanged` with zero POSTs (Review Focus 4).
- [ ] **Step 6: Prove the failure path is live, not just mocked** — on one throwaway record (or the same model with `--id` and a deliberately bad avatar path via a temporary override), confirm a rejected avatar is reported `failed` and never `updated`.
- [ ] **Step 7: Write `docs/LIVE-RUN.md`** — date, instance, counts (`updated/unchanged/failed/skipped`), total avatar bytes now stored in the DB, anything the operator declined. Commit: `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): converge the live instance and record the staged run"`

### Task 9: Companion Tool + installer (`tool.py`, `install.py`)

**Files:**
- Create: `open-webui-model-autoconfig/tool.py`
- Create: `open-webui-model-autoconfig/install.py`
- Test: `open-webui-model-autoconfig/tests/test_install.py`

**Interfaces:**
- Consumes: `Api`, `ApiError`, `resolve_credentials` (Task 1); `load_library`/`load_brands`/`load_overrides` (Task 2); `choose_avatar`/`proposed_name` (Task 5).
- Produces:
  - `tool.py` — an Open WebUI Tool: `class Valves` (`base_url: str = "http://localhost:8080"`, `jwt: str = ""` with `form_type = "password"`, `dry_run: bool = True`, `avatar_mode: str = "inline"`), `class Tools` with `def autoconfig_plan(model_ids: list[str]) -> str` and `def autoconfig_apply(plan: dict, fields: list[str]) -> str` (both `__doc__`-described for the schema), the inlined matcher, and a generated `_AVATARS: dict[str, str]` base64 table in `inline` mode. **The matcher, not the caller, decides the avatar**: `autoconfig_apply` recomputes `choose_avatar` and refuses any request whose avatar differs from the computed one unless `overrides.json` says so — the fail-closed rule travels with the code (Approach A).
  - `install.py` — `TOOL_ID = "open_webui_model_autoconfig"`, `SKILL_ID = "open_webui_model_autoconfig"`; `build_tool_source(avatar_mode: str) -> str`; `skill_files() -> list[dict]` (text files as `content`, `providers/**` images as `{"content": <b64>, "encoding": "base64"}`); `install(api: Api, *, avatar_mode: str = "inline", dry_run: bool = False) -> dict[str, str]` reporting `tool`/`skill` as `created|updated|unchanged`; `install_tool(api, source)`, `install_skill(api)`, `remove(api)`; CLI `--base-url --token|--email --password [--dry-run] [--avatar-mode inline|disk] [--uninstall]`. Reuses the `expected_version_id` update dance from `open-webui-inline-visualizer/install.py:328-338` and the `PUBLIC_GRANT` read grant from `:292`.
- [ ] **Step 1: Write the failing tests** — `tests/test_install.py`:

```python
def test_generated_tool_source_compiles_and_is_stdlib_only(tmp_library):
    src = build_tool_source("inline"); compile(src, "tool.py", "exec")
    assert not {"requests", "httpx", "pandas"} & imports_of(src)

def test_skill_bundle_ships_text_tables_and_base64_images(tmp_library):
    files = skill_files(); by = {f["path"] for f in files}
    assert {"SKILL.md", "manifest.json", "overrides.json", "brands.json"} <= by
    img = next(f for f in files if f["path"].startswith("providers/"))
    assert img["encoding"] == "base64" and base64.b64decode(img["content"])[:4] == b"RIFF"

def test_tool_recomputes_the_avatar_and_refuses_a_conflict(fake_valve_ctx):
    out = json.loads(Tools(v).autoconfig_apply({"openai/gpt-5.6-sol": "openai/gpt.webp"}, ["avatar"]))
    assert out["openai/gpt-5.6-sol"]["state"] == "refused"          # gpt-oss is the computed pairing for that id

def test_tool_applies_the_pairing_the_matcher_computed(fake_valve_ctx):
    out = json.loads(Tools(v).autoconfig_apply({"google/gemini-4-argon": "google/gemini.webp"}, ["avatar"]))
    assert out["google/gemini-4-argon"]["state"] == "dry-run"       # valves default dry_run=True

def test_install_is_idempotent_and_reports_created_updated_unchanged(fake):
    a = install(fake.api); b = install(fake.api)
    assert a["tool"] == "created" and b["tool"] == "unchanged"
def test_reinstall_sends_expected_version_id_for_the_skill(fake_with_skill_version): ...
def test_uninstall_removes_tool_and_skill(fake): ...
def test_valve_holding_no_jwt_is_an_explicit_error_not_a_silent_zero(fake_empty_valve):
    assert "valve" in plan_error(Tools(Valves(jwt=""))).lower()      # never a silent "0 models to change"

- [ ] **Step 2: Run to verify failure** — `./run_tests.sh tests/test_install.py`.
- [ ] **Step 3: Write `tool.py` then `install.py`** — `install.py` generates the Tool body by concatenating `tool.py`'s source with a `_AVATARS = {...}` literal (base64 of every library file) in `inline` mode, or a `providers_dir` read in `disk` mode, and **prints the resulting body size and total avatar bytes** before posting. Both registrations are create-or-update; nothing in this task writes to a model record.
- [ ] **Step 4: Run to verify pass** — `./run_tests.sh tests/test_install.py` and `./run_tests.sh` → green.
- [ ] **Step 5: Install into the live instance, dry-run first** — `python install.py --dry-run` then `python install.py`. Confirm in Admin → Tools that the Tool exists, its Valves show `base_url`/`jwt`/`dry_run`/`avatar_mode`, and `dry_run` is **on**. Attach it to one model, ask that model in chat to list what it *would* change for three models, and confirm it read the tables rather than inventing them. Then `python install.py --uninstall` and confirm both workspace items are gone; reinstall.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig && git commit -m "feat(model-autoconfig): add companion Tool with valve-held credential and the installer"`

### Task 10: SKILL.md and the house docs

**Files:**
- Create: `open-webui-model-autoconfig/SKILL.md`
- Create: `open-webui-model-autoconfig/README.md`, `open-webui-model-autoconfig/AGENTS.md`
- Modify: `README.md` (collection table + `## Commands` + `## Notes`), `AGENTS.md` (root: `## STRUCTURE`, `## WHERE TO LOOK`, `## COMMANDS`, nested-knowledge-base list)

**Interfaces:**
- Consumes: every command surface from Tasks 1–9, verbatim.
- Produces: the agent procedure. Front matter `name: open-webui-model-autoconfig` and a `description:` that states when to use it and that it writes to the instance.

- [ ] **Step 1: Write `SKILL.md`'s procedure** — numbered, exact commands, with the decision points named so an agent cannot skip them: enumerate ids → `resolve.py` → **research every `needs_lookup`** (`lookup.py --refresh`, then HuggingFace, then ask) → **ask the user with a questionnaire about every `conflict` and write the answer into `overrides.json` before applying** → apply in stages (`--limit 1`) → verify → report the tally and every skipped/unbranded id. Include the hard rules: never create a record; never send SVG; never trust a 200 as success without read-back; never overwrite a hand-written description; never echo the JWT. **Close the spec's one optimistic line here**: `resolve.py` is offline, so it prints a per-model *proposal* `{id, name, description, avatar}` and never a ready-to-POST `ModelForm` — the agent's own name/description write is therefore `GET /api/v1/models/model?id=` → change those two fields in the returned document → `POST /api/v1/models/model/update` with the whole thing back, and SKILL.md shows that snippet so no agent hand-writes a partial body.
- [ ] **Step 2: Write `README.md`** in the sibling house style (what it adds, where it appears, supported/unsupported tables, Install, Valves, Tests, Requirements — model it on `open-webui-thinking-slider/README.md`), stating out loud that an `sk-` key needs `ENABLE_API_KEYS` (**default False** on 0.12.3) and that a browser JWT expires, so the Tool Valve wants a long-lived key where allowed.
- [ ] **Step 3: Write the folder `AGENTS.md`** and update the two root files, including the note that `provenance.json` is the only place an avatar's origin is recorded and that `cache/`, `backup/` are regenerable.
- [ ] **Step 4: Verify every command in the docs actually runs** — copy-paste each documented command with `--help` or `--dry-run`; a documented flag that doesn't exist is a doc bug. Expect zero `unrecognized argument`.
- [ ] **Step 5: Full suite one last time** — `./run_tests.sh` → green.
- [ ] **Step 6: Commit** — `git add open-webui-model-autoconfig README.md AGENTS.md && git commit -m "docs(model-autoconfig): add SKILL.md, folder README and knowledge-base entries"`
