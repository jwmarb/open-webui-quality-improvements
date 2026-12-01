# open-webui-thinking-slider — Thinking Slider for Open WebUI: a 0-100 chat-toolbar knob translated into the reasoning parameter each model's route actually honours.

## OVERVIEW
One global inlet filter plus a native "Model controls" slider (`display: slider`). The filter turns the slider's `thinking_level` (0-100) into the knob each model's **route** honours (`reasoning_effort`, a `reasoning` object with `effort`, or `chat_template_kwargs.enable_thinking`, depending on the profile). Nothing is guessed: every mapping was measured on the target instance (Open WebUI → LiteLLM) and recorded in `docs/PROBE.md`. Host contract requires >= 0.12.3, verified on 0.12.3 and 0.13.3 (`filter.py:5` declares 0.12.3).

## WHERE TO LOOK
- `filter.py` (270 lines): `PROFILE_RULES` :35 (deployed-id regex → profile) and `PROFILES` :58 (per profile: `default` + `steps` of `(key, label, thinking_level, provider_params)`) are the single source of truth, kept as plain literals; `translate` :161 picks the nearest step; `class Filter` :214 (`Valves` :217: `enabled`, `excluded_models`, `debug`), `inlet` :235
- `install.py` (719 lines): stdlib installer — upserts the filter (active + global), then syncs the `thinking` model control onto matching served models. `main` :612, `sync_controls` :508, `uninstall` :581. It reads both tables out of `filter.py` with `ast.literal_eval` (:357) and never imports it, so `filter.py` stays dependency-free.
- `docs/PROBE.md`: measured knobs, accepted values and exclusions for every served model — the evidence behind each profile entry
- `tests/test_filter.py` (573 lines): offline pytest suite (filter + installer sync, uninstall and failure paths against a fake API); `SERVED` :36, `REJECTED` :109

## ADDING / CHANGING A MODEL
1. Probe it through LiteLLM directly (keys in `~/.pi/agent/.env`: `LITELLM_BASE_URL`, `LITELLM_API_KEY`). Read `/v1/model/info` for its `litellm_params`: `additional_drop_params` means LiteLLM strips the knob, and `allowed_openai_params` is required for llama.cpp routes. Measure `reasoning_tokens` and `reasoning_content` per value on a hard prompt; one run is noisy, so repeat.
2. Add the rule and the profile. Only include values the route accepted and that changed reasoning.
3. Add the id to `SERVED` in the tests, and any rejected values to `REJECTED`.
4. Re-run `install.py` with `--dry-run` first.

## GOTCHAS
- Every profile `default` is `None`. A default is applied to every request until the user moves the slider, which overrides client- and preset-sent reasoning params.
- `translate` picks the nearest step, and ties go to the lower step. Ollama-owned models carry custom params in `body.options`, and the filter strips them there too.
- A raw Anthropic `thinking` block is ignored on every Claude route. Use `reasoning_effort`, never `thinking`.
- Installer:
  - It only writes records whose GET returned `write_access: true` (:489). Without write access GET blanks `params`, and writing that back would wipe them.
  - A `thinking` control counts as "ours" only if every option's params are exactly `{thinking_level: int}`.
  - `/api/v1/models/all` is about 8 MB (inline images), so records are fetched one by one. Uninstall also walks `/api/v1/models/base` so inactive records lose their slider.
  - The update form omits `access_grants`, `is_active`, and the image and voice-avatar fields, so the server keeps them.
  - Order: the filter goes in before the sliders; on uninstall the sliders go before the filter, and the filter is kept if any slider fails. `--uninstall --filter-only` is refused.

## COMMANDS
- `python install.py [--dry-run] [--filter-only] [--uninstall]`. Credentials: flags > env > `.env` (this folder, then cwd; `ENV_KEYS` :64 accepts `OPENWEBUI_TOKEN`/`OPEN_WEBUI_JWT`/`JWT`/`TOKEN`/`API_KEY` aliases). The URL defaults to `http://localhost:8080` (:636).
- `./run_tests.sh` — runs `pytest tests/ -v`; extra args pass straight through to pytest.
