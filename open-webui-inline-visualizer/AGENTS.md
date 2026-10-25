# open-webui-inline-visualizer — Inline Visualizer for Open WebUI: interactive charts, diagrams, and explainers drawn into the chat as sandboxed embed pages.

## OVERVIEW
Pure-Python extension with no frontend build: two tools (`show_widget` / `show_chart` in tool.py), one global filter (filter.py) that injects the tool + the `visualize` skill into every chat request, one idempotent installer (install.py), and the model-facing workflow/design contract in `skills/visualize/`. Widgets are painted by Open WebUI itself: the tool returns an `HTMLResponse` with `Content-Disposition: inline`, which OWUI paints as a sandboxed iframe — no frontend patching.

## WHERE TO LOOK
- Renderer: tool.py — `build_csp` :669 (four-CDN allowlist), `build_document` :751, `build_library_document` :1111, `class Tools` :1186, the inline-embed return :1319; size caps `MAX_WIDGET_BYTES = 200_000` / `MAX_SPEC_BYTES = 1_000_000` at :25-26, enforced at :1357 / :1464
- Global filter: filter.py:16 (`class Filter`); `inlet` :78 merges `tool_ids` / `skill_ids` into each chat request
- Installer: install.py:375 (`main`); helpers `install_tool` :299, `install_skill` :316, `install_filter` :342, `remove_preset` :366
- Model workflow + design tokens + library recipes: skills/visualize/SKILL.md + references/{libraries,charts,diagrams,interaction,pitfalls}.md
- Tests: tests/ — `fixtures.py` (shared) + filter_test.py, install_test.py, render_test.py, dom_test.py, tool_flow_test.py, e2e.py (live), probe_chat.py (diagnostic)
- Local dev instance: docs/dev-server.sh (OWUI on :3111, conda env `owui`); environment facts in docs/PROGRESS.md

## CONVENTIONS
- Artifact-named modules: `tool.py` = the tool, `filter.py` = the filter, `install.py` = the installer; every `.py` opens with `from __future__ import annotations` and carries a `title:` / `author:` / `version:` / `required_open_webui_version:` / `description:` docstring header (tool.py:1-7).
- Model-facing workflow, design tokens, CSS classes, and library URLs live in the skill docs, not in code — code holds only the contract, the renderer, and the valves.
- Limits and CSP are code-owned (the caps above; `build_csp()` allowlists only four CDNs).
- Tests are plain scripts run directly (`python tests/<suite>.py`) with shared fixtures in tests/fixtures.py — no pytest/pyproject config in this subtree.

## COMMANDS
- `./run_tests.sh` — unit + render (light/dark) + tool-flow suites; requires `fastapi` + `playwright` in the chosen Python (run_tests.sh:15-16)
- `./run_tests.sh --e2e [theme]` — also drives a live Open WebUI + model
- Single suite: `python tests/filter_test.py` (same for install/dom/tool_flow); `python tests/render_test.py --theme light|dark`; `python tests/probe_chat.py "…"`
- Dev instance: `bash docs/dev-server.sh`
- Playwright note: `LD_LIBRARY_PATH=$CONDA_PREFIX/lib` is only needed when libnspr4/libnss3 are not system libraries (README.md:275)

## ANTI-PATTERNS
- Version pins disagree: the plugins declare `required_open_webui_version: 0.10.2` (tool.py:5, filter.py:5) while the verified reference instance is 0.12.3 — do not "fix" the pin without re-verifying against the host.
- No model entry/preset by design: the tool is delivered only through the admin-only global filter; use `--no-filter` for non-admin installs and `--remove-preset` on upgrade (README.md:150, 160).
- Do not copy the DOM-injection approach — the `HTMLResponse` + inline embed is the only paint path (README.md:43, 47-48); Iframe-Sandbox-Allow-Same-Origin is a user setting, not code (README.md:144-145).
- `e2e.py` needs the filter turned OFF as a negative control (same prompt → text with no embed) (README.md:286-288).
- `tests/artifacts/`, `__pycache__/`, `.owui-data/` are build/dev artifacts (gitignored) — do not edit or commit them.
