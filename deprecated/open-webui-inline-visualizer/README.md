<h1 align="center">Inline Visualizer for Open WebUI</h1>

<p align="center"><em>Charts, diagrams and interactive explainers drawn straight into the conversation — the way Anthropic and OpenAI do it.</em></p>

> ⚠️ **Deprecated.** Open WebUI now ships a native **Visualizations** built-in tool (since **v0.13.4**) that draws interactive charts, diagrams and explainers straight into the chat, so this extension is no longer developed. It remains here for existing installs; remove those with the collection uninstaller (`python uninstall.py` at the repository root). The native tool is off by default and is enabled per model (model editor → Builtin Tools → Visualizations).

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#what-the-model-gets">What the model gets</a> ·
  <a href="#libraries">Libraries</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#verification">Verification</a>
</p>

---

## What this is

Two Open WebUI tools, one skill, and one global filter — no model entry:

| File | Type | What it does |
| --- | --- | --- |
| `tool.py` | Tool | `show_widget` renders any HTML/SVG fragment inline; `show_chart` renders declarative charts and mermaid |
| `skills/visualize/` | Skill | The workflow and craft: fragment contract, design tokens, library recipes, failure modes |
| `filter.py` | Filter (global) | Adds the tool and skill ids to **every chat request**, so whichever model the user picked has them |
| `install.py` | Script | Creates all three; idempotent on re-run. Takes a password, JWT or API key from flags, environment or `.env`, and has `--ca-bundle`/`--insecure` for TLS |

The model calls a tool, the tool returns an embed, Open WebUI paints it in the chat. The result is a real web
page — interactive, theme-aware, exportable — not a code block or an image.

There is deliberately **no model preset**: a global filter is Open WebUI's mechanism for "applies to every
model", and the workflow lives in `SKILL.md` rather than in a bespoke model prompt.

## Why it is built this way

The product bar is "seamless like Claude/OpenAI", so the design was reverse-engineered from how those actually
work, not guessed:

- **Anthropic** exposes a `show_widget` tool whose `widget_code` is an HTML fragment, streams the argument, and
  injects the parsed fragment into the page as it arrives. A companion `read_me(modules=[…])` tool lazily loads
  the design guidelines so the base prompt stays small. Their CSP allowlists four public CDNs and nothing else.
  ([write-up](https://michaellivs.com/blog/reverse-engineering-claude-generative-ui/), [help centre](https://support.claude.com/en/articles/13979539-custom-visuals-in-chat-and-cowork))
- **OpenAI** ships "Intelligent UI": the answer chooses layout (cards, tables, controls) and charts, and
  components can keep state across a refresh. ([docs](https://learn.chatgpt.com/docs/visualizations))
- **Open WebUI** already supports this natively: a tool returning `HTMLResponse` with
  `Content-Disposition: inline` becomes a sandboxed iframe embed, and its iframe protocol provides height
  reporting and `input:prompt:submit` for follow-up questions. ([rich UI docs](https://docs.openwebui.com/features/extensibility/plugin/development/rich-ui/))

What was deliberately **not** copied: DOM injection into the parent page (Claude's approach works because
claude.ai controls its own CSP; in Open WebUI it would mean patching the frontend). This stays inside the
sandbox Open WebUI already gives embeds, so it is installable as two files and survives upgrades.

### The three things that make it feel native

1. **Browser preflight.** Before the visual is shown, the tool renders it once in a hidden sandboxed iframe *in
   the user's own browser* (`__event_call__` → `execute`), collects script errors, and reports them back to the
   model as a tool result. A broken visualization becomes a retry in the same turn instead of an empty box.
   Two failed attempts per message, then it renders anyway with an error card.
2. **A real design system.** Light/dark tokens, nine semantic color ramps, pre-styled HTML elements, SVG
   utility classes with an arrow marker that inherits stroke color, and a hover toolbar (fullscreen / PNG /
   standalone HTML). The model writes `class="card"` and `class="c-teal"`, not CSS.
3. **Theme + height + bridges.** The wrapper reads the user's theme at render time, follows live changes when
   same-origin is enabled, and follows the OS when the app theme is *system* (so an isolated frame still
   adapts). Chart palettes, grids, text and tooltips are all derived from the theme tokens — a spec that names
   no colours gets ramp colours at ≥3:1 and a tooltip pair at ≥4.5:1 in both themes. It also reports its height
   on the message `FullHeightIframe` listens for (`iframe:height`) and exposes `sendPrompt`, `fillPrompt`,
   `openLink`, `copyText`, `toast`, `saveState`/`loadState`.

## Install

```bash
python install.py --base-url http://localhost:8080 --email admin@example.com
# password: prompted (or OPENWEBUI_PASSWORD), never has to be pasted into argv
```

Every option can also come from a **`.env`** in the working directory or next to `install.py` (real environment
variables win). See `.env.example`:

```ini
OPENWEBUI_URL=https://chat.example.com
OPENWEBUI_TOKEN=…        # JWT or sk-… API key; `JWT=` is accepted too
# OPENWEBUI_EMAIL / OPENWEBUI_PASSWORD if you prefer signing in
# OPENWEBUI_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
```

It installs the tool, the skill and the global filter, and grants every user read access (add `--private` on a
single-user instance). First run on a fresh instance: add `--signup`. It must run as an **admin** — a global
filter is admin-only (`--no-filter` skips it if you intend to attach things by hand).

### Credentials: password, JWT, or API key

The installer only needs an admin identity over HTTPS — no shell on the server. Any of these works:

| Credential | How | Notes |
| --- | --- | --- |
| Email + password | `--email … --password …`, or prompted | Simplest. Use `--print-api-key` once to mint an API key for later runs. |
| JWT | `--token "$JWT"` (or `OPENWEBUI_TOKEN`) | Browser: `localStorage.token`; or `POST /api/v1/auths/signin`. Expires after 4 weeks by default (`JWT_EXPIRES_IN`). |
| API key | `--token sk-…` (or `OPENWEBUI_TOKEN`) | Long-lived, revocable, inherits the owner's role. Requires `ENABLE_API_KEYS=true` (Settings → General, or the env var — it is persisted in the DB on first boot) and must not be blocked by *API key endpoint restrictions*. |

```bash
# CI: one long-lived credential, no password in the pipeline
OPENWEBUI_TOKEN=sk-… python install.py --base-url https://chat.example.com
```

`--token` is checked before doing anything: a JWT is read from `/auths/`, an API key from an admin-only route
(`/auths/` is a human-session endpoint and refuses keys by design). A non-admin credential stops with a clear
message instead of installing half of it.

**Without an admin**: the tool and skill only need `workspace.tools` / `workspace.skills` permission, so
`--no-filter` installs those (then an admin attaches them per model, or adds `filter.py` once). The global
filter itself is admin-only in Open WebUI — there is no non-admin path to it.

### TLS: "certificate verify failed"

Python verifies with its *own* CA store, which can be narrower than your browser's or curl's — a valid
Let's Encrypt chain can still fail inside a virtualenv, a slim container, or a Python built against a stale
bundle. The installer says which certificate detail failed and offers the fixes:

```bash
# 1. trust a complete bundle (adds to Python's store; public CAs keep working)
python install.py --ca-bundle /etc/ssl/certs/ca-certificates.crt   # Debian/Ubuntu
python install.py --ca-bundle /etc/pki/tls/certs/ca-bundle.crt     # Fedora/RHEL
python install.py --ca-bundle "$(python -c 'import certifi;print(certifi.where())')"   # if certifi is installed

# 2. or the same via the environment / .env
SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt python install.py ...
# OPENWEBUI_CA_BUNDLE=/path/to/ca.pem  in .env

# 3. last resort for a self-signed instance on a trusted network
python install.py --insecure
```

Check the server first — if `curl -sSI https://host/api/version` succeeds but the installer does not, the
server is fine and it is the client's store:

```bash
openssl s_client -connect host:443 -servername host </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates
```

`--insecure` only disables verification for that run; the credential is still sent, so do not use it on a
network you do not trust.

Then, in Open WebUI:

1. **Settings → Interface → iframe Sandbox Allow Same Origin** — optional but recommended. Enables one-click
   prompt submission (no confirmation dialog), persisted control state, and live theme sync. Everything
   renders without it.
2. Use **any model** and ask for a chart, a diagram, or an explainer. Nothing to select; there is no new model
   in the picker.

Upgrading from an older revision of this repo: pass `--remove-preset` once to delete the `inline-visualizer`
model entry it used to create.

Manual install (no script): paste `tool.py` into **Workspace → Tools → +**, import `skills/visualize/` into
**Workspace → Skills**, then add `filter.py` in **Admin Panel → Functions → +**, enable it and mark it
**Global**. `install.py` is just those steps, with the update paths handled.

### How every model gets it

Open WebUI runs an *inlet* filter on every chat request before it resolves tools, and a filter marked global
applies to every model (`utils/filter.py: get_model_filter_ids`). The filter merges `tool_ids` and
`skill_ids` into the request:

```json
{"model": "qwen3.8-27b"}  →  {"model": "qwen3.8-27b",
                             "tool_ids": ["inline_visualizer"],
                             "skill_ids": ["visualize"]}
```

It is additive: tools or skills already selected by the user or a model preset are kept, and nothing is
duplicated. When neither an id nor the tool exists for a user, Open WebUI skips it — which is why the installer
grants read access to everyone by default.

Because the skill text is injected on every request, it costs tokens on every turn. The filter has valves for
that: `inject_skill` off (tools only), `only_models` / `skip_models` globs, or `enabled` off entirely.

### Configuration

**Tool valves** — Workspace → Tools → Inline Visualizer → gear:

| Valve | Default | Meaning |
| --- | --- | --- |
| `security_level` | `strict` | `strict`: inline JS, library downloads from four CDNs, `fetch` limited to those same CDNs, no remote images. `balanced`: also remote images (flags, logos). `offline`: no CDN and no remote images — libraries must be inlined into the fragment. `open`: no restrictions. |
| `preflight` | `true` | Render once in the user's browser before showing. Costs ~1–4 s. |
| `max_fix_attempts` | `2` | How many times the model may be asked to retry a broken visual per message (per message, or per chat when there is no message id). |
| `auto_theme` | `true` | Detect light/dark at render time and follow changes. |
| `show_toolbar` | `true` | Hover toolbar with fullscreen, PNG and standalone-HTML export. |

Fragments are capped at 200 kB and chart specs at 1 MB, so a runaway generation cannot ship megabytes into the chat.

**Filter valves** — Admin Panel → Functions → Inline Visualizer (every model) → gear:

| Valve | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Stop injecting without deleting or disabling the filter. |
| `tool_ids` | `inline_visualizer` | Tool ids to add to every request. |
| `skill_ids` | `visualize` | Skill ids to add. Set `inject_skill` off to stop the per-request token cost. |
| `inject_skill` | `true` | Inject the skill (the workflow) as well as the tools. |
| `only_models` | *(empty)* | Comma-separated ids/globs to limit this to, e.g. `qwen*, gpt-6`. |
| `skip_models` | *(empty)* | Ids/globs that must not get it (wins over `only_models`), e.g. `*embed*`. |

## What the model gets

Two tools, with docstrings written as instructions (they go into the request as the function schema):

**`show_widget(title, widget_code)`** — any HTML/SVG fragment. `<style>` first, content next, `<script>` last.
Returns `{status: ok}` or `{status: error, stage: preflight|spec, errors: [...], hint}`.

**`show_chart(title, library, spec, height)`** — declarative. `library` is one of `chartjs`, `echarts`,
`plotly`, `vega-lite`, `mermaid`; `spec` is a JSON string (or mermaid source). There is no hand-written
JavaScript to get wrong, so it is the reliable path for standard charts; a bad spec still fails at render time
and is reported like any other error.

The **skill** is injected into every request by the filter: the workflow, the contract, tokens, classes, pinned
library URLs, sizing rules, the interaction bridges, a self-check list, and five reference files (`libraries`,
`charts`, `diagrams`, `interaction`, `pitfalls`) the model can pull on demand with `read_skill_file`. The
workflow is the skill's job — the tool docstrings only state the interface.

## Libraries

Every URL is pinned and allowlisted by the default CSP.

| Library | Version | Use it for | Why |
| --- | --- | --- | --- |
| Chart.js | 4.5.1 | bar, line, pie, doughnut, radar, scatter | Smallest API that still animates; the default for two-series charts |
| ECharts | 6.1.0 | heatmap, sankey, treemap, gauge, candlestick, graph | Best coverage of "unusual" chart types in one bundle |
| Plotly | 4.1.2 | 3D surfaces, scientific/statistical plots | Real 3D and statistical traces |
| Vega-Lite (+ Vega + embed) | 6.5.0 | table → chart with no design decisions | Declarative grammar; robust when the model only has rows |
| Mermaid | 11.12 | flowcharts, sequence, class, state, ER | Text → diagram, re-themed with our tokens |
| D3 | 7.9.0 | bespoke SVG, force graphs, maps | Full control when nothing above fits |
| Three.js (ESM) | 0.186 | spatial concepts | WebGL, loaded from `esm.sh` |
| KaTeX | 0.19 | formulas | Native math rendering inside a visual |
| topojson-client + world-atlas/us-atlas | 3.1 / 2.0 | maps without tiles | Tile servers are remote images and are blocked at `strict` |
| vis-network | 10.1 | interactive node/edge graphs | Physics layout out of the box |
| Tone.js | 15.1 | sound (rare) | Only when the visual *is* audio |

Fixed choices, from the failure modes that reproduce most often: `maintainAspectRatio:false` with a sized
wrapper for every canvas; `displayModeBar:false` for Plotly; mermaid initialised with `theme:'base'` and our
tokens (its stock themes hard-code `#333`, unreadable on a dark card); Vega-Lite given `config.range.category`
from the ramps.

## How it works

```
model ──show_widget(code)──▶ tool.py
                                │ 1. detect theme (__event_call__ execute, page context)
                                │ 2. wrap: tokens + base CSS + runtime + CSP
                                │ 3. preflight: hidden sandboxed iframe, collect iv:error
                                │ 4. ok? → emit {"type":"embeds"} → inline iframe
                                │    no? → return status:error → model fixes → retry (≤2)
                                ▼
                        Open WebUI renders the embed (sandbox="allow-scripts …")
                                │
                        runtime: height, theme, bridges, toolbar, error card
```

Security model, in one paragraph: the widget runs in a sandboxed iframe with an opaque origin (unless the user
opts into same-origin). A CSP allows inline script — that is the feature — and loads code only from
`cdn.jsdelivr.net`, `cdnjs.cloudflare.com`, `unpkg.com` and `esm.sh`; fonts only from Google's two hosts;
`img-src` is `data:`/`blob:` only at `strict`; forms, nested frames and objects are blocked; `fetch()` is
limited to those four CDNs. `localStorage`/`sessionStorage` throw in an opaque origin, so the runtime installs
an in-memory shim and offers `saveState`/`loadState` (persisted through the parent when same-origin is on).

**What that does not stop.** A CSP cannot control navigation, so a widget can still set
`location.href = 'https://…?data'` or call `window.open` (Open WebUI's embed sandbox grants `allow-popups`), and
a CDN request carries data in its URL. And `script-src` allows any package on those four CDNs, not just the
pinned ones. Treat a generated widget as **code written by the model**: the security level limits passive
requests, it is not a sandbox against a malicious model or a prompt injection. The preflight frame runs every
widget's scripts too, with side effects (prompt, tab, clipboard) suppressed.

## Verification

The suite runs against real Chromium through the same sandbox Open WebUI uses.

```bash
export LD_LIBRARY_PATH=$CONDA_PREFIX/lib     # only if libnspr4/libnss3 are not system libraries
python tests/filter_test.py                   # 18 filter-injection assertions, no server needed
python tests/install_test.py                  # 31 installer assertions: credentials, .env, TLS (real self-signed server)
python tests/render_test.py --theme light   # 18 fixtures, pixels + errors (run_tests.sh does both themes)
python tests/dom_test.py                     # 60 token / ramp / tooltip / theme / CSP / export assertions
python tests/tool_flow_test.py               # 35 tool-logic assertions with a browser-backed event_call
python tests/e2e.py --theme dark             # live Open WebUI + model, end to end
python tests/e2e.py --same-origin off        # the default sandbox: height comes only from iframe:height
python tests/probe_chat.py "…"               # one-prompt diagnostic (tool calls, iframe state)
```

`e2e.py` proves the things unit tests cannot: a **base model** — no model entry, nothing attached — receives the
tool from the filter, calls it, and the embed is painted inline; the preflight round-trip works and live theme
sync follows the app. The reference instance for this repo is Open WebUI **0.13.3** with **qwen3.8-27b** served
from `http://eagle.lan:8080/v1`. Turning the filter off is the negative control: the same prompt then produces
text with no embed.

`docs/dev-server.md` starts a disposable local instance on port 3111.

## Limitations

- **No token-by-token painting.** Open WebUI assembles tool-call arguments server-side, and the reference
  backend (sglang + `qwen3_coder` parser) delivers them in a single chunk, so there is nothing to stream. The
  visual appears when the call completes (typically 1–4 s including preflight). The text answer still streams.
  A backend that streams partial arguments would only need the tool to render on the final argument value.
- **Same-origin is opt-in.** Without it: prompt buttons show a confirmation dialog, state does not survive a
  reload, and the theme is read at render time (no live follow). Rendering, height and export all work —
  height comes from the `iframe:height` message either way.
- **Tile maps.** Remote tile servers are blocked at `strict`; draw GeoJSON/TopoJSON with D3, or switch to
  `balanced`/`open`.
- **Model dependence.** The skill is written for a capable instruction-follower. Weaker models may pick
  `show_widget` over `show_chart` and write more fragile code; the preflight retry absorbs most of that.
- **Skill cost.** The skill is injected on every request (that is how Open WebUI skills work), roughly 3.5k
  tokens. Use `skip_models`/`inject_skill` if that matters for a given model.
- **Tool-less models.** The filter attaches the tools to every model, including models that cannot call them;
  they ignore the `tools` field. Narrow it with `only_models` if a provider rejects tools outright.
- **Embed support.** Requires a client that renders Open WebUI embeds (web/desktop). Native mobile apps and
  API-only consumers see the text around the tool call.

## Layout

```
tool.py                     the tool (single file, paste-able into Workspace → Tools)
filter.py                   the global filter that gives the tool to every model
skills/visualize/           SKILL.md + references/{libraries,charts,diagrams,interaction,pitfalls}.md
install.py                  idempotent installer (tool, skill, filter)
tests/render_test.py        fixtures through the real sandbox, both themes
tests/dom_test.py           design tokens, bridges, CSP, preflight
tests/tool_flow_test.py     tool decisions: render / retry / give up
tests/e2e.py                live Open WebUI + model
tests/probe_chat.py         one-prompt diagnostic
docs/PROGRESS.md            design notes and the environment facts behind them
```

## License

MIT for this repository. The color ramps and the pre-styled element vocabulary follow the pattern established
by [Classic298/open-webui-plugins](https://github.com/Classic298/open-webui-plugins) (BSD-3-Clause); no code
from that project is copied — the wrapper, runtime and tool here are an independent implementation.
