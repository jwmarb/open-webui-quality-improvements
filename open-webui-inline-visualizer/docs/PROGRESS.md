# Inline Visualizer for Open WebUI — design notes

Durable state for the agent loop. The product itself is documented in `README.md`; this file records the
environment facts and the decisions that are easy to lose.

## Environment facts (verified 2026-10-18)

- `eagle.lan:8080` is **llama-swap** (OpenAI-compatible `/v1`), not an Open WebUI. Model `qwen3.8-27b`
  (sglang, `qwen3` reasoning parser, `qwen3_coder` tool parser). **Tool-call arguments arrive in one chunk**
  (measured: 6 stream deltas, arguments in a single 2.4 KB chunk), so token-by-token widget painting is
  impossible with this backend.
- Local Open WebUI **0.12.3** in conda env `/home/joseph/.conda/envs/owui`, started by `/tmp/run_owui.sh`
  (same file as `docs/dev-server.sh`) on `http://localhost:3111`, `DATA_DIR=./.owui-data`.
- Playwright + chromium headless shell installed in that env. Chromium needs `libnspr4`/`libnss3`; installed
  via `conda install -c conda-forge nspr nss`, so run tests with
  `LD_LIBRARY_PATH=/home/joseph/.conda/envs/owui/lib`.
- Docker daemon is not running and sudo needs a password → container verification is unavailable. `verifier`
  cannot run here; runtime evidence comes from the Playwright suites instead.
- Reference sources cloned into `.ref/` (gitignored): Open WebUI v0.12.3 source, Classic298 plugins (BSD-3),
  pi-generative-ui.

## Open WebUI facts that shape the design (read from v0.12.3 source)

- Tool returning `HTMLResponse(headers={'Content-Disposition':'inline'})`, or `(HTMLResponse, context)`, becomes
  an embed on the `function_call_output` item and is painted inline at the tool call by `ToolCallDisplay` /
  `ConsecutiveDetailsGroup` through `FullHeightIframe` (`sandbox="allow-scripts allow-downloads allow-popups"`
  plus `allow-same-origin`/`allow-forms` when the user enables them).
- Under **native** tool calling the embeds attached to a per-call result item are not rendered; the
  message-level `{"type":"embeds"}` event is. `Tools._deliver` emits that event and only falls back to the
  `HTMLResponse` return when there is no emitter.
- Without same-origin the iframe must post `{type:'iframe:height', height}`; `input:prompt:submit` from a
  cross-origin embed shows a confirmation dialog, same-origin submits immediately.
- `__event_call__({'type':'execute','data':{'code':…}})` runs JS in the page and returns the value → used for
  theme detection and for the hidden-frame preflight (`new Function('return (async () => {code})()')`).
- Skills: model-attached `meta.skillIds` are injected as system messages in full (≤20k chars); larger ones are
  truncated and read with the builtin `view_skill`/`read_skill_file`. So `SKILL.md` stays lean and the five
  reference files are progressive disclosure.
- Skill update needs `expected_version_id` (optimistic concurrency); model list is `GET /api/v1/models/all`.
- Opaque-origin iframe: `localStorage`/`sessionStorage`/cookies throw, `alert`/`confirm`/`prompt` are no-ops →
  the runtime installs an in-memory storage shim and uses `postMessage` for prompts.

## Decisions

| Decision | Why |
| --- | --- |
| Claude-style `show_widget(title, widget_code)` fragment | verified against the reverse-engineering write-up; the fragment contract is what the model already knows |
| Second tool `show_chart(library, spec)` | declarative path cannot throw a JS error; covers chart.js/echarts/plotly/vega-lite/mermaid |
| CSS-only design system + `IV.colors()` | model writes classes, not CSS; libraries that cannot read CSS variables get resolved colors |
| Browser preflight with a 2-attempt budget | turns the most common failure into a same-turn retry, without letting a stubborn model loop |
| Embeds emitted as an event, HTMLResponse as fallback | the only channel that paints under native tool calling |
| Mermaid via `theme:'base'` + tokens | stock themes hard-code `#333`, unreadable on dark |
| `IV.onTheme` fires on change only | immediate invocation ran model callbacks before their chart existed → false preflight failure |
| A **global filter** supplies the tool/skill to every model; no model preset | the product requirement is "all models", and Open WebUI applies `is_global` filters to every request; a preset would fork the picker and need recreating per model |
| The workflow lives in `SKILL.md`, not in a tool docstring or model prompt | one place to change, injected by the filter, same for every model |
| The installer accepts a JWT or an API key, not just a password | deployments have one of those, and an API key is the only long-lived option; `/auths/` refuses keys by design, so admin-ness is proven on an admin-only route |
| `.env` is read (env wins), with short aliases (`JWT=`, `TOKEN=`) | that is where people put deployment credentials; the first report of "JWT env variable in .env" failed because nothing read the file |
| Chart palettes and tooltips come from tokens, never library defaults | Chart.js's default is `rgba(54,162,235,.2)` (1.21:1 on a card) and its tooltip text was hard-coded `#fff`, which is white on white once the background flips in dark mode |
| A "system" app theme follows the OS inside the isolated frame | same-origin is opt-in; `prefers-color-scheme` is the only live signal an opaque frame has, and it is correct exactly when the user picked "system" |
| `--ca-bundle` / `--insecure` for TLS | Python's CA store can be narrower than curl's: a valid Let's Encrypt chain failed from the reporter's interpreter while `curl` verified it |
| Wrapper in `<head>` with lazy root lookup | model fragments use `IV`/`sendPrompt` in their inline scripts, which run before `</body>` |
| Height = `body` rect, never `documentElement.scrollHeight` | the latter is clamped to the frame viewport, so the frame could only grow |

## Status

- [x] research (Claude/OpenAI/Open WebUI plugin landscape)
- [x] tool.py (show_widget + show_chart, valves, preflight, CSP, design system)
- [x] skill (SKILL.md + 5 references)
- [x] tests: render (18 fixtures × 2 themes), dom (34), tool-flow (23)
- [x] installer (idempotent; tool + skill + global filter — no model preset)
- [x] e2e in Open WebUI 0.12.3 with qwen3.8-27b, light and dark, live theme sync
- [x] e2e with same-origin OFF (the default setup): the parent sizes the frame from `iframe:height`
- [x] README
- [x] external review pass #2 (13/15 verified; export ordering, retry budget and two vacuous tests fixed)
- [x] external review pass #1 — 3 criticals fixed (height message type, ramp CSS override, overstated
      security claims), 12 warnings and 8 suggestions addressed; see "Review fixes" below

## Review fixes (round 1)

| Finding | Fix |
| --- | --- |
| height never reached Open WebUI | post `iframe:height` (the message `FullHeightIframe.svelte` listens for); e2e now asserts the parent sets `iframe.style.height`, including with same-origin off |
| every `.c-{ramp}` resolved gray | removed the later gray fallback rule; dom_test now asserts nine distinct fills |
| security claims overstated | README/docstring/valve text corrected; `img-src` no longer includes CDNs at strict; `connect-src` limited to the four library CDNs; `object-src`/`frame-src` none; navigation and popup leaks documented as limits |
| ResizeObserver noise raised the error card | filtered in the error listener; `Script error.` marked low-information and does not fail preflight |
| title could break out of `<script>` | `_js_json(title)`; test asserts the escaped form |
| `show_chart` raised on bad argument types | height coerced, non-string spec serialised, numeric spec rejected as a spec error |
| preflight accepted messages from other frames | `e.source === frame.contentWindow` check |
| preflight fired the widget's side effects | `data-preflight` flag; prompt/open/copy/toast bridges are no-ops there |
| retry budget unbounded / shared / never reset | keyed by message id or chat id, cleared on success, per-visual |
| `her` theme treated as dark | regex matches only `dark`/`oled-dark`; `her` is light |
| CSS font variables passed to canvas libraries | `IV.fontStack()` resolves the stack once |
| ECharts theme flip repainted old colors | option rebuilt from tokens on every theme change |
| PNG export lost all styling | export CSS = document stylesheet + resolved custom properties; foreignObject namespaced |
| up to 31 s stall with no browser | theme probe 3 s, returns `browser_attached`; preflight skipped when false |
| `normalize_fragment` missed some wrappers | handles unclosed `<head>`, bare `<body>`, stray tags |
| installer overwrote grants/params/meta | merges on update; grants public by default (`--private` opts out); version id required; signup only on 400/401/403; UTF-8 reads |
| skill said every URL was jsdelivr; "cannot throw" | corrected; `show_chart` softened to "no hand-written JS" |
| run_tests only ran light | both themes now |

## Review fixes (round 2)

| Finding | Fix |
| --- | --- |
| dark-mode PNG exported with light tokens (resolved block was overridden by `:root` in the stylesheet) | resolved tokens now come last; dom_test asserts the dark value wins |
| export dropped the widget's own `<style>` | every `<style>` in the document is included, then the token override |
| retry budget shared by every call without ids | no key, no budget (never a process-wide "anonymous" bucket) |
| budget reset even when the budget-spent render happened | cleared only when the preflight passed |
| side-effect test asserted nothing | records `postMessage` traffic and asserts no prompt was posted from the probe |
| reset test was really testing reset-after-failure | success on the same message id first, then a failure |
| `Script error.` still showed an unactionable card | recorded for the model, no card |
| lone `<!DOCTYPE>` survived | stripped unconditionally |
| size errors reported characters while measuring bytes | reports bytes |
| `height=True` became 180 px | bool is treated as "unset" (340) |
| skipped preflight was silent | context carries `preflight: "skipped"` |
| e2e printed PASS while recording a failure | parent-height check now sets `ok` after the main assertion |

## Verified against Open WebUI's own machinery

- Tool schema: `convert_function_to_pydantic_model(Tools.show_chart)` renders `spec` as
  `anyOf[string, object]`, `library` as an enum, `height` as `integer` with default 340 — so the
  `str | dict` union is a clean schema, and a dict spec is accepted at the boundary.
- Extra params: `get_async_tool_function_and_apply_extra_params` filters `extra_params` by the
  function signature, and the user-tool path passes `{**extra_params, '__id__', '__user__'}` — so
  `__metadata__`, `__message_id__` and `__chat_id__` reach the methods that declare them.
- `coerce_kwargs` converts a numeric string to `int` for `height` before the call; a genuinely
  non-numeric height fails there (a clear client error the model can retry), which is why the
  in-tool guard is defence in depth rather than the only guard.
- Height: e2e with `--same-origin off` asserts `iframe.style.height` is set by the parent, which is
  the exact contract `FullHeightIframe.svelte:161` implements. Reloading a saved chat shows the
  frame's height equal to its content height (76 px and 347 px in one session), i.e. no clipping and
  no resize loop from the second alias message.
