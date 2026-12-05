# open-webui-inline-visualizer — Inline Visualizer for Open WebUI: interactive charts, diagrams, and explainers drawn into the chat as sandboxed embed pages.

This folder moved from the repository root to `deprecated/`: the extension is deprecated because Open WebUI now ships native inline visualizations (the Visualizations built-in tool, v0.13.4+). The rest of this file still describes this folder's contents.

## OVERVIEW
Pure-Python extension with no frontend build: two tools (`show_widget` raw HTML/SVG, `show_chart` declarative library specs, both in tool.py), one global filter (filter.py) that merges the tool + the `visualize` skill into every chat request, one idempotent installer (install.py), and the model-facing workflow/design contract in `skills/visualize/`. Widgets are painted by Open WebUI itself, with no frontend patching: every render path exits through `_deliver` (tool.py:1321), which emits a message-level `{"type":"embeds"}` event (:1330) and falls back to `HTMLResponse` + `Content-Disposition: inline` (:1332) only when no emitter exists.

## WHERE TO LOOK
- Renderer: tool.py — `build_csp` :682 (`CSP_LIBS` four code CDNs :675, `CSP_FONTS` two font hosts :677), `normalize_fragment` :723 (strips a full-document wrapper), `build_document` :764, `build_library_document` :1124, `class Tools` :1199 (Valves :1203-1226), `_preflight` :1280, `_deliver` :1321; size caps `MAX_WIDGET_BYTES = 200_000` / `MAX_SPEC_BYTES = 1_000_000` at :25-26, enforced at :1370 / :1477
- CSP levels (Valve `security_level`, default `strict`): `open` returns a wildcard policy early; `offline` drops libs and fonts; only `balanced` adds `https:` to img/media; `connect-src` is pinned to the CDN list, which is what the map/atlas recipes `fetch()` (tool.py:682-714)
- Per-message retry budget for failing visuals (`max_fix_attempts`): `_retry_key` / `_allow_retry` tool.py:1297-1318
- Global filter: filter.py:16 (`class Filter`); `inlet` :78 merges `tool_ids` / `skill_ids` additively; `skip_models` beats `only_models` (fnmatch globs, :84-89)
- Installer: install.py:434 (`main`); helpers `install_tool` :329 (looks the tool up by id, `GET /api/v1/tools/id/{id}` — 0.13.3's `GET /api/v1/tools/` lists only active tools), `install_skill` :361, `install_filter` :401 (also turns the function on and global), `remove_preset` :425; sharing goes to `/access/update`, a full replace, so `grants_to_send` :313 merges the existing rows first (stripped to three keys by `_plain_grants` :308) and a refused `/toggle` re-enable is reported, not fatal
- Model workflow + design tokens + library recipes: skills/visualize/SKILL.md + references/{libraries,charts,diagrams,interaction,pitfalls}.md
- Tests: tests/ — `fixtures.py` (shared) + filter_test.py, install_test.py (in-process `FakeApi` :41 plus a real self-signed HTTPS server for TLS), render_test.py, dom_test.py, tool_flow_test.py, e2e.py (live), probe_chat.py (diagnostic)
- Local dev instance: docs/dev-server.sh (OWUI on :3111); environment facts in docs/PROGRESS.md

## CONVENTIONS
- `tool.py` and `filter.py` carry the `title:` / `author:` / `version:` / `required_open_webui_version:` / `description:` docstring header (tool.py:1-7); `install.py` does not. Their `version:` values drift independently (tool 1.2.0, filter 1.0.0); `BUILD = "1.2.0"` (tool.py:20) is stamped into `<html data-iv-build>` and `IV.build`.
- Model-facing workflow, design tokens, CSS classes, and library URLs live in the skill docs, not in code — code holds only the contract, the renderer, and the valves.
- Limits and CSP are code-owned. Markup lives in module string constants (`THEME_CSS` :37, `RUNTIME_JS` :209, `CHART_MOUNT` :821); there are no asset files.
- Placeholders are filled with plain `.replace()`: `__BUILD__` (:778), `__MERMAID_SRC__` (:1143), `__SPEC__` (:1146), `%(cdn)s` + `__H__` (:1148), `__HTML__` for the preflight probe (:1288). `%(cdn)s` is not %-formatting. `build_document` is one f-string (:781), so braces in embedded JS/CSS must be doubled.
- Escaping: `title`/`message_id`/CSP use `html.escape`, and JS values go through `_js_json` (:816, escapes `</`); mermaid source goes in as a JSON string literal (:1141-1143). The model's `body` is inserted raw on purpose (:794).
- New chart library: add it to `LIBRARY_CDN` (:805) and `CHART_MOUNT`, extend the `show_chart` `Literal` (:1429), and document it in `skills/visualize/references/libraries.md`. Its CDN host must be in `CSP_LIBS`, or strict/offline CSP blocks it. vega-lite hard-codes its three script URLs (:999-1001) and skips CDN substitution (:1147).

## COMMANDS
- `./run_tests.sh` exits 2 up front unless the chosen Python imports `fastapi` and `playwright` (run_tests.sh:15-18)
- Single suite: `python tests/filter_test.py` (same for install/dom/tool_flow); `python tests/render_test.py --theme light|dark [--level strict|balanced|offline|open] [--only …] [--shots]`; `python tests/e2e.py --same-origin on|off`; `python tests/probe_chat.py "…"`
- Dev instance: `bash docs/dev-server.sh`
- Installer flags beyond the root list: `--remove-preset`; `--public` is a hidden no-op kept for old scripts (install.py:453-455)
- Playwright note: `LD_LIBRARY_PATH=$CONDA_PREFIX/lib` is only needed when libnspr4/libnss3 are not system libraries (README.md:275)

## ANTI-PATTERNS
- Version pins disagree: the plugins declare `required_open_webui_version: 0.10.2` (tool.py:5, filter.py:5) while the verified reference instance is now 0.13.3, with the pin staying 0.10.2 — do not "fix" the pin without re-verifying against the host.
- No model entry/preset by design: the tool is delivered only through the admin-only global filter; use `--no-filter` for non-admin installs and `--remove-preset` on upgrade (README.md:86, 108, 150).
- Do not copy the DOM-injection approach — the embeds event (with the `HTMLResponse` fallback) is the paint path (README.md:43, 47-48); Iframe-Sandbox-Allow-Same-Origin is a user setting, not code (README.md:144-145).
- Placeholder order hazard: the model's spec is spliced in (:1143/:1146) *before* `%(cdn)s`/`__H__` are replaced (:1148), so a spec containing a literal `__H__` is corrupted, and nothing asserts a token was consumed. The planned single "fill" discipline was dropped (docs/DEEPENING-PLAN.md card 9).
- Preflight is turned on by a string rewrite: `_preflight` injects `data-preflight="1"` before the first `data-iv-build=` (tool.py:1287; read by `RUNTIME_JS` :218). Reordering the `<html>` attributes silently disables the side-effect suppression.
- `exportCSS` (tool.py:521) collects theme-token names by regex over the document's `<style>` text as well as the indexed loop, because Chromium 131 (pinned Playwright) enumerates no custom properties; dropping the regex exports an empty `:root{}`.
- `install_skill` hard-exits if the skill exists without a `version_id` — it refuses to overwrite rather than skipping (install.py:374-376).
- Filter defaults `inline_visualizer` / `visualize` (filter.py:30, 34) must match `TOOL_ID`/`SKILL_ID` (install.py:44, 46).
- e2e/probe tests read `OWUI_URL`/`OWUI_EMAIL`/`OWUI_PASSWORD`/`OWUI_MODEL` (tests/e2e.py:243-246), not the installer's `OPENWEBUI_*`; `e2e.py` needs the filter turned OFF as a negative control (README.md:289-290).
- `tests/artifacts/`, `__pycache__/`, `.owui-data/` are build/dev artifacts (gitignored) — do not edit or commit them.
- `docs/dev-server.sh:2` still points `DATA_DIR` at the pre-move `/home/joseph/open-webui-inline-visualizer/` path and `:17` at the absent `owui` conda env. README.md:292 mentions `docs/dev-server.md`, which does not exist.
