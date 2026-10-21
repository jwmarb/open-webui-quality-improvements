---
name: visualize
description: Draw interactive charts, diagrams, dashboards and mini-apps inline in the chat with the show_widget and show_chart tools. Read this before calling either tool - it defines the fragment format, the design tokens, the exact CDN library URLs and the browser rules that make a visualization render on the first try.
---

# Visualize

`show_widget` and `show_chart` draw a real, interactive web page inside the conversation. The user sees it
immediately, next to your words - not a code block, not an image, not a download.

This skill is the difference between a visualization that renders and one that shows an error card. Read the
sections you need; the references at the bottom go deeper on each topic.

**These tools do not replace prose.** A visualization sits between your sentences. Say what it shows and what
it means, before and after.

## When to use

Reach for a visual when the answer is a **shape, a comparison, a structure, a process, or something that changes**.

| Use it when the user says | Or when the answer is |
| --- | --- |
| "show me", "draw", "visualize", "chart", "graph", "map out", "diagram" | a process with steps or branches |
| "explain how X works" (and X has parts) | a system with components and connections |
| "compare A and B", "which is bigger" | numbers across categories or time |
| "what happens if I change..." | a relationship with a parameter the user should move |
| "walk me through the data" | a table whose patterns matter more than its cells |

Do **not** use it for: a sentence-long answer, a simple list, code, a definition, a summary, or anything where
the user asked a direct factual question with a short answer. A wrong-place visualization is worse than none.

## The contract

The two tools are attached to **every model** in this workspace by a global filter — if they are missing from
your tool list, the filter is off, and you should say so rather than write HTML into the message.

1. Call `show_widget(title=..., widget_code=...)` **before** writing about it. It returns `status: ok` and the
   visual appears in the chat.
2. `widget_code` is an **HTML fragment**, not a document. No `<!DOCTYPE>`, no `<html>`, no `<head>`, no `<body>`,
   no ```` ```html ```` fences. Everything else works: `<style>`, markup, inline `<script>`, `<script src="...">`.
3. Order it so something useful appears immediately: **`<style>` first, content next, `<script>` last.**
4. If the result is `status: error`, the error text tells you what broke. Fix it and call the tool again - at most
   twice per turn. Do not show the same broken code twice.
5. Never paste the HTML into your message. The user sees the render, not the source.

For standard charts and diagrams, prefer `show_chart` - it takes data plus a spec, so there is no
hand-written JavaScript to get wrong, and it handles sizing and theming. Use `show_widget` when you need a
bespoke layout, an interaction, or an SVG drawing.

## Design system

Use these tokens instead of hard-coded colors. They switch with the user's light/dark theme automatically.

| Token | Use |
| --- | --- |
| `var(--color-text-primary)` | body text, main labels |
| `var(--color-text-secondary)` | captions, axis labels, secondary text |
| `var(--color-text-tertiary)` | hints, disabled |
| `var(--color-bg-secondary / -tertiary)` | card surface, inset (the page itself is transparent) |
| `var(--color-border-tertiary / -secondary)` | hairlines, control borders |
| `var(--accent)` / `var(--accent-fg)` | one primary action, links, focus |
| `var(--tooltip-bg)` / `var(--tooltip-fg)` | a high-contrast pair for your own tooltips/overlays (library tooltips use it automatically) |
| `var(--ok)` `var(--warn)` `var(--danger)` `var(--info)` | status, with `-subtle` for backgrounds |
| `var(--radius-md / -lg)` | 8px / 12px corners |

Nine **color ramps** carry meaning, not decoration: `purple`, `teal`, `coral`, `pink`, `gray`, `blue`, `green`,
`amber`, `red`. Use two or three per visual at most. The first ramp you use should be the one that matters.

**HTML classes** (no CSS needed):
`.card` (bordered surface) · `.grid` (auto-fit columns, min 160px) · `.row` / `.row.between` · `.col` ·
`.metric` + `.metric-label` (big number + caption) · `.badge` (+ `.ok` `.warn` `.danger` `.info`) ·
`.muted` · `.faint` · `.num` (tabular right-aligned) · `.stack` · `.nowrap`

Bare `<button>`, `<input>`, `<select>`, `<textarea>`, `<table>`, `<details>`, `<kbd>`, `<mark>`, `<code>` are
already themed. `<button class="primary">` is the accent action - at most one per visual.

**SVG classes**: `.t` `.ts` `.th` (primary / secondary / heading text) · `.box` (neutral rectangle) ·
`.node` (clickable, hover feedback) · `.arr` (connector with an arrowhead that inherits the stroke color) ·
`.leader` (dashed guide) · `.c-{ramp}` on a `<g>` recolors its `.box`, `.t`, `.ts`, `.th` and `.arr` children.

**Style rules**
- Page background stays transparent. Cards provide the surface.
- The theme is the user's Open WebUI theme: the wrapper bakes it at render time, follows a live change when
  same-origin is on, and follows the OS when the user's app theme is "system". Never hard-code a light or dark
  palette; every color above already resolves per theme.
- Font weights 400 and 500 only. Sentence case in labels, never Title Case or CAPS for sentences.
- No gradients, drop shadows, blur or glow - they read as noise next to chat text.
- Width is fluid. Never set a fixed page width; `max-width` on a card is fine.
- Numbers: `$1.2M`, `-4.5%`, `182 ms`. Right-align numeric columns.
- Text on a colored fill uses the same ramp's heading color (`var(--c-th)`), never black.

## Libraries

Pinned URLs that are allowlisted. Use these exactly; other versions and hosts are blocked by the default
security level.

| Need | Load |
| --- | --- |
| Chart.js 4.5.1 | `https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.min.js` |
| ECharts 6.1.0 | `https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.min.js` |
| Plotly 4.1.2 | `https://cdn.jsdelivr.net/npm/plotly.js-dist-min@4.1.2/plotly.min.js` |
| D3 7.9.0 | `https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js` |
| Vega + Vega-Lite + embed | `vega@6.4.0/build/vega.min.js`, `vega-lite@6.5.0/build/vega-lite.min.js`, `vega-embed@7.3.0/build/vega-embed.min.js` |
| Mermaid 11.12 | `https://cdn.jsdelivr.net/npm/mermaid@11.12.0/dist/mermaid.min.js` |
| Three.js (ESM) | `import * as THREE from 'https://esm.sh/three@0.186.1'` |
| KaTeX 0.19 | `.../katex@0.19.0/dist/katex.min.js` + `katex.min.css` |
| topojson-client 3.1 | `https://cdn.jsdelivr.net/npm/topojson-client@3.1.0/dist/topojson-client.min.js` |
| Vis network 10.1 | `https://cdn.jsdelivr.net/npm/vis-network@10.1.2/standalone/umd/vis-network.min.js` |
| Tone.js 15.1 | `https://cdn.jsdelivr.net/npm/tone@15.1.22/build/Tone.js` |

Every prefix is `https://cdn.jsdelivr.net/npm/` **except Three.js**, which is on `https://esm.sh/`. Data files are reachable too:
`world-atlas@2.0.2/countries-110m.json`, `us-atlas@3.0.1/states-10m.json`. There is **no** general network:
`fetch()` to any other host, remote images, and form submissions are blocked by default (a tile-server map does
not work; a GeoJSON/TopoJSON map does).

Read [references/libraries.md](references/libraries.md) for a working snippet per library, and
[references/charts.md](references/charts.md) for choosing the right chart and building `show_chart` specs.

## Sizing

A `<canvas>` has no intrinsic size. Always give its wrapper an explicit height, or it renders 0 px tall:

```html
<div style="position:relative;width:100%;height:300px"><canvas id="c"></canvas></div>
<script>new Chart(document.getElementById('c'), {type:'bar', data:{...}, options:{maintainAspectRatio:false}});</script>
```

For SVG, use `viewBox` and let it scale: `<svg viewBox="0 0 680 260" style="width:100%;height:auto">`.
Keep the viewBox aspect ratio close to the rendered one; text does not reflow in SVG.

Heights that work: 260 small chart · 340 default · 420–520 dashboard. Widths: design for ~680 user units and
the whole chat width; nothing may require horizontal scrolling.

## Interaction

These globals are available to your scripts:

| Call | Effect |
| --- | --- |
| `sendPrompt(text)` | Sends `text` as the user's next message. Turns any node into "explain this". |
| `fillPrompt(text)` | Puts `text` in the input box without sending. |
| `openLink(url)` | Opens a URL in a new tab. |
| `copyText(text)` | Copies, with a confirmation toast. |
| `toast(msg, kind)` | Short banner: `success` (default), `info`, `warn`, `error`. |
| `saveState(key, value)` / `loadState(key, fallback)` | Per-message state. Survives reloads only with same-origin enabled; otherwise it is per-page-load. |
| `IV.theme()` / `IV.onTheme(fn)` | `'light' \| 'dark'`, and a callback that fires when the theme *changes* (not immediately - read `IV.theme()` at build time). |
| `IV.colors()` | Resolved token colors: `{text, textSecondary, grid, surface, accent, ramp:{blue, teal,…}}`. |
| `IV.reportError(err, where)` | Surfaces a failure in the card (and to the tool) after an async error. |
| `IV.refreshHeight()` | Re-measure after content changes size (fonts, images, layout). |

Interactive elements must be real controls: `<button>`, `<input type="range">`, `<select>`, `<details>`. Give
every control a label and keyboard focus stays visible automatically. Do not use `onmouseover` as the only way
to reach information.

```html
<button class="primary" onclick="sendPrompt('Break the gateway latency down by route')">Drill into gateway</button>
<svg ...><g class="c-teal node" onclick="sendPrompt('Why does the queue back up at peak?')"> ... </g></svg>
```

## Workflow

Follow this order every time. It is what makes a visualization render first try.

1. **Decide the form.** Process → flowchart or numbered steps. Composition → structural diagram. Comparison →
   small multiples, a table, or a bar chart. Change over time → line or area. Distribution → histogram or
   scatter. Relationship → force graph, sankey, or a matrix. Explain-by-manipulating → a slider plus a live
   result. If two forms fit, pick the one with fewer moving parts.
2. **Pick the path.** A standard chart or mermaid diagram → `show_chart`. Anything custom → `show_widget`.
3. **Open the reference you need, and only that one.** Libraries and versions → `references/libraries.md`;
   chart choice and dashboards → `references/charts.md`; geometry and SVG → `references/diagrams.md`;
   sliders, tabs, drill-down → `references/interaction.md`; something failed → `references/pitfalls.md`.
   Do not re-read this skill's core: it is already in front of you.
4. **Write the fragment** in the order `<style>` (short), visible markup, `<script>` last. Put real content in
   first; the script activates it.
5. **Wire interaction** only where it earns its place; a chart with no interaction is fine, a dead button is not.
6. **Self-check before calling** - see below.
7. **Call the tool.** Then write two or three sentences that interpret the visual: what to notice, what it means.
   Another follow-up detail can live in `<details>` inside the visual if it is genuinely secondary.
8. **If the result is an error**, the message names the stage (`spec` or `preflight`) and the browser error.
   Fix exactly that, and call again. Two failures is the budget per message — after that, answer in text and
   offer to retry.

## Self-check

Before every `show_widget` call, verify:

- [ ] Fragment only: no doctype/html/head/body, no code fence.
- [ ] Every library `<script src>` is from the pinned list and appears **before** the script that uses it.
- [ ] Every `<canvas>` is inside a wrapper with an explicit height and `maintainAspectRatio:false`.
- [ ] Every SVG has a `viewBox`; text has `text-anchor` where centered; no label is wider than its box.
- [ ] Colors are tokens or ramps, and the visual is legible in both themes.
- [ ] One primary action at most; every button does something real.
- [ ] No `fetch()` to an arbitrary host, no `localStorage` directly, no `alert`/`confirm`/`prompt` (they are
      no-ops in the sandbox - use `toast`).
- [ ] No `<img src="https://…">` under the default security level (use an inline SVG or a data URI).
- [ ] It fits ~360 px wide without horizontal scrolling, and it is not 900 px tall for two numbers.

## Pitfalls

| Symptom | Cause | Fix |
| --- | --- | --- |
| Empty box, "cannot read properties of undefined" | library used before its `<script>` loaded | put the `<script src>` tag first, poll `if (!window.X) return setTimeout(mount, 60)` |
| Chart invisible / 0 px tall | canvas without a sized wrapper | wrapper `position:relative;height:300px`, `maintainAspectRatio:false` |
| Chart.js legend text unreadable in dark mode | default colors | pass `IV.colors().textSecondary` or let the wrapper defaults apply |
| Text spills outside an SVG box | fixed box width, long label | size boxes from the label (≈ 7.2 px per character at 13 px), or wrap into two lines |
| Arrows land inside boxes | path end inside the shape | stop the line 6–8 px before the box edge |
| Blank in one theme | hard-coded `#fff` text on a white card | use tokens |
| "Could not load https://…" | not an allowlisted host | use the pinned CDN URL, inline the data, or ask for an SVG |
| Mermaid shows an error | source passed as JSON/HTML-escaped text | with `show_chart`, pass raw mermaid source as the `spec` string |
| Animations stutter | large per-frame DOM writes | animate transforms/opacity, or `IV.refreshHeight()` after layout changes |

More, with fixes: [references/pitfalls.md](references/pitfalls.md).

## Verification

You are done when **all** of these hold:

1. The tool returned `status: ok` (or you fixed the error it returned).
2. The prose around the visual names what the reader should see in it - not what the HTML contains.
3. The visual would still make sense to someone who cannot see color: labels carry the meaning.

## References

- [references/libraries.md](references/libraries.md) - a working snippet for every supported library.
- [references/charts.md](references/charts.md) - chart choice, `show_chart` specs, dashboard layout.
- [references/diagrams.md](references/diagrams.md) - SVG diagram engineering: layout, boxes, arrows, labels.
- [references/interaction.md](references/interaction.md) - controls, state, drill-down, mini-apps.
- [references/pitfalls.md](references/pitfalls.md) - failure modes with the exact fix.
- `read_skill_file(id="visualize", path="references/…")` to load any of them.
