# open-webui-inline-visualizer — Inline Visualizer for Open WebUI: interactive charts, diagrams, and explainers drawn into the chat as sandboxed embed pages.

## OVERVIEW
Pure-Python extension with no frontend build: two tools (`show_widget` / `show_chart` in tool.py), one global filter (filter.py) that injects the tool + the `visualize` skill into every chat request, one idempotent installer (install.py), and the model-facing workflow/design contract in `skills/visualize/`. Widgets are painted by Open WebUI itself, with no frontend patching: `_deliver` (tool.py:1308) emits a message-level `{"type":"embeds"}` event (:1317) and falls back to `HTMLResponse` + `Content-Disposition: inline` (:1319) only when no emitter exists.

## WHERE TO LOOK
- Renderer: tool.py — `build_csp` :669 (`CSP_LIBS` four code CDNs :662 + `CSP_FONTS` two font hosts :664), `build_document` :751, `build_library_document` :1111, `class Tools` :1186, `_deliver` :1308; size caps `MAX_WIDGET_BYTES = 200_000` / `MAX_SPEC_BYTES = 1_000_000` at :25-26, enforced at :1357 / :1464
- Global filter: filter.py:16 (`class Filter`); `inlet` :78 merges `tool_ids` / `skill_ids` into each chat request
- Installer: install.py:375 (`main`); helpers `install_tool` :299, `install_skill` :316, `install_filter` :342, `remove_preset` :366
- Model workflow + design tokens + library recipes: skills/visualize/SKILL.md + references/{libraries,charts,diagrams,interaction,pitfalls}.md
- Tests: tests/ — `fixtures.py` (shared) + filter_test.py, install_test.py, render_test.py, dom_test.py, tool_flow_test.py, e2e.py (live), probe_chat.py (diagnostic)
- Local dev instance: docs/dev-server.sh (OWUI on :3111, conda env `owui`); environment facts in docs/PROGRESS.md

## CONVENTIONS
- Artifact-named modules: `tool.py` = the tool, `filter.py` = the filter, `install.py` = the installer; `tool.py` and `filter.py` carry the `title:` / `author:` / `version:` / `required_open_webui_version:` / `description:` docstring header (tool.py:1-7); `install.py` does not.
- Model-facing workflow, design tokens, CSS classes, and library URLs live in the skill docs, not in code — code holds only the contract, the renderer, and the valves.
- Limits and CSP are code-owned. Markup lives in module string constants (`THEME_CSS` :37, `RUNTIME_JS` :209, `CHART_MOUNT` :808); there are no asset files.
- Placeholders (`__BUILD__`, `__SPEC__`, `__H__`, `%(cdn)s`) are filled with plain `.replace()` (:766, :1129-1135). `%(cdn)s` is not %-formatting. `build_document` is one f-string (:768), so braces in embedded JS/CSS must be doubled.
- Escaping: `title`/`message_id`/CSP use `html.escape`, and JS values go through `_js_json` (:805, escapes `</`). The model's `body` is inserted raw on purpose (:781).
- New chart library: add it to `LIBRARY_CDN` (:792) and `CHART_MOUNT`, extend the `show_chart` `Literal` (:1416), and document it in `skills/visualize/references/libraries.md`. Its CDN host must be in `CSP_LIBS`, or strict/offline CSP blocks it. vega-lite hard-codes its script URLs (:985-988) and skips CDN substitution (:1134).
- Tests are plain scripts run directly (`python tests/<suite>.py`) with shared fixtures in tests/fixtures.py — no pytest/pyproject config in this subtree.

## COMMANDS
- `./run_tests.sh` — unit + render (light/dark) + tool-flow suites; requires `fastapi` + `playwright` in the chosen Python (run_tests.sh:15-16)
- `./run_tests.sh --e2e [theme]` — also drives a live Open WebUI + model
- Single suite: `python tests/filter_test.py` (same for install/dom/tool_flow); `python tests/render_test.py --theme light|dark`; `python tests/probe_chat.py "…"`
- Dev instance: `bash docs/dev-server.sh`
- Playwright note: `LD_LIBRARY_PATH=$CONDA_PREFIX/lib` is only needed when libnspr4/libnss3 are not system libraries (README.md:275)

## ANTI-PATTERNS
- Version pins disagree: the plugins declare `required_open_webui_version: 0.10.2` (tool.py:5, filter.py:5) while the verified reference instance is 0.12.3 — do not "fix" the pin without re-verifying against the host.
- No model entry/preset by design: the tool is delivered only through the admin-only global filter; use `--no-filter` for non-admin installs and `--remove-preset` on upgrade (README.md:86, 108, 150).
- Do not copy the DOM-injection approach — the embeds event (with the `HTMLResponse` fallback) is the paint path (README.md:43, 47-48); Iframe-Sandbox-Allow-Same-Origin is a user setting, not code (README.md:144-145).
- `e2e.py` needs the filter turned OFF as a negative control (same prompt → text with no embed) (README.md:289-290).
- `tests/artifacts/`, `__pycache__/`, `.owui-data/` are build/dev artifacts (gitignored) — do not edit or commit them.
- Preflight is turned on by a string rewrite: `_preflight` injects `data-preflight="1"` before `data-iv-build=` (tool.py:1274-1275). Reordering the `<html>` attributes silently disables the side-effect suppression.
- Filter defaults `inline_visualizer` / `visualize` (filter.py:30,33) must match `TOOL_ID`/`SKILL_ID` (install.py:40,42).
- e2e/probe tests read `OWUI_URL`/`OWUI_EMAIL`/`OWUI_PASSWORD`/`OWUI_MODEL` (tests/e2e.py:243-246), not the installer's `OPENWEBUI_*`.
- `docs/dev-server.sh:2` still points `DATA_DIR` at the pre-move `/home/joseph/open-webui-inline-visualizer/` path. README.md:292 mentions `docs/dev-server.md`, which does not exist.
