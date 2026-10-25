# open-webui-thinking-slider — Knowledge Base

## OVERVIEW
A Thinking slider in the Open WebUI 0.12.3 chat toolbar (the native "Model controls" knob, `display: slider`), plus a global inlet filter. The filter turns the slider's `thinking_level` (0–100) into the knob each model's **route** honours. Every mapping was measured on the target instance (Open WebUI → LiteLLM); see `docs/PROBE.md`.

## STRUCTURE
- `filter.py`: the plugin. `PROFILE_RULES` (deployed-id regex → profile) and `PROFILES` (per profile: `default` plus `steps` of `(key, label, thinking_level, provider_params)`) are the single source of truth, kept as plain literals.
- `install.py`: stdlib installer. It upserts the filter (active and global), then syncs the `thinking` model control onto matching served models. It reads both tables from `filter.py` with `ast.literal_eval` and never imports it.
- `docs/PROBE.md`: measured knobs, accepted values and exclusions for every served model.
- `tests/test_filter.py`: offline suite, including installer sync, uninstall and failure paths against a fake API.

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
  - It only writes records whose GET returned `write_access: true`. Without write access GET blanks `params`, and writing that back would wipe them.
  - A `thinking` control counts as "ours" only if every option's params are exactly `{thinking_level: int}`.
  - `/api/v1/models/all` is about 8 MB (inline images), so records are fetched one by one. Uninstall also walks `/api/v1/models/base` so inactive records lose their slider.
  - The update form omits `access_grants`, `is_active`, and the image and voice-avatar fields, so the server keeps them.
  - Order: the filter goes in before the sliders; on uninstall the sliders go before the filter, and the filter is kept if any slider fails. `--uninstall --filter-only` is refused.

## COMMANDS
- `python install.py [--dry-run] [--filter-only] [--uninstall]`. Credentials: flags > env > `.env` (this folder, then cwd). `OPEN_WEBUI_JWT` is accepted. The URL defaults to localhost:8080.
- `./run_tests.sh`
